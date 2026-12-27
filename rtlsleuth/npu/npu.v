// npu.v - a small matrix engine for quantised neural networks.
//
// One job computes, for an 8 x K matrix A and a K x 8 matrix B of int8 values (K = 1 to 16),
//
//     out[r][c] = clamp( round( (sum over k of A[r][k] * B[k][c]  +  bias[c]) * mult / 2^shift ) + zp )
//
// The array is output-stationary: every processing element (PE) owns one element of the result and keeps its sum, while the values of A move to the
// right and the values of B move down. A[r][k] and B[k][c] have to arrive at PE (r, c) in the same cycle, so row r of A and column c of B enter the
// array r and c cycles late (the skew lanes).
//
//                 b_lane[0]  b_lane[1] ...
//                     |          |
//     a_lane[0] --> PE 0,0 --> PE 0,1 --> ...        After the last product, the sums move up one row per cycle and leave the array
//                     |          |                   at row 0, where eight requantisation lanes (one per column) turn them into int8.
//     a_lane[1] --> PE 1,0 --> PE 1,1 --> ...
//
// How to use it:
//   1. While busy = 0, write the buffers. wr_sel = 0: A, word k holds column k of A (byte r = row r).
//                                         wr_sel = 1: B, word k holds row k of B (byte c = column c).
//                                         wr_sel = 2: bias, int16, word 0 holds columns 0 to 3, word 1 holds columns 4 to 7.
//   2. Set start = 1 for one cycle together with the cfg_ inputs. They are only valid in this cycle.
//   3. The result leaves as eight rows, row 0 first: out_valid = 1, out_row, out_data (byte c = column c). There is no back pressure.
//   4. When busy is 0 again, the next job can be loaded.
// There is one clock; reset is synchronous. The buffers have no reset, words that a job does not use may contain anything.


// ---------------------------------------------------------------------------------------------------------------------------------------------------
// One processing element: multiply, add, pass the operands on.
// valid_in and first_in travel together with the value of A. first_in marks element k = 0, which starts a new sum.
// ---------------------------------------------------------------------------------------------------------------------------------------------------
module pe #(
    parameter ACC = 20
) (
    input                       clk,
    input                       reset,
    input      signed [7:0]     a_in,           // from the left
    input      signed [7:0]     b_in,           // from above
    input                       valid_in,
    input                       first_in,
    input                       drain,          // move the sums up one row
    input             [ACC-1:0] acc_below,
    output reg signed [7:0]     a_out,          // to the right
    output reg signed [7:0]     b_out,          // to the PE below
    output reg                  valid_out,
    output reg                  first_out,
    output reg        [ACC-1:0] acc
);
    wire signed [15:0] product  = a_in * b_in;
    wire     [ACC-1:0] addend   = {{(ACC-16){product[15]}}, product};
    wire     [ACC-1:0] previous = first_in ? {ACC{1'b0}} : acc;

    always @(posedge clk) begin
        if (reset) begin
            a_out     <= 0;
            b_out     <= 0;
            valid_out <= 0;
            first_out <= 0;
        end else begin
            a_out     <= a_in;
            b_out     <= b_in;
            valid_out <= valid_in;
            first_out <= first_in;
        end
    end

    always @(posedge clk) begin
        if (reset)
            acc <= 0;
        else if (drain)
            acc <= acc_below;
        else if (valid_in)
            acc <= previous + addend;
    end
endmodule


// ---------------------------------------------------------------------------------------------------------------------------------------------------
// A delay line of DEPTH registers. The lanes at the edges of the array have different depths.
// ---------------------------------------------------------------------------------------------------------------------------------------------------
module skew_lane #(
    parameter WIDTH = 8,
    parameter DEPTH = 1
) (
    input              clk,
    input              reset,
    input  [WIDTH-1:0] entering,
    output [WIDTH-1:0] skewed
);
    reg  [WIDTH*DEPTH-1:0]     stages;                      // the newest value is in the lowest bits
    wire [WIDTH*(DEPTH+1)-1:0] shifted = {stages, entering};

    always @(posedge clk) begin
        if (reset)
            stages <= 0;
        else
            stages <= shifted[WIDTH*DEPTH-1:0];
    end

    assign skewed = stages[WIDTH*DEPTH-1 -: WIDTH];
endmodule


// ---------------------------------------------------------------------------------------------------------------------------------------------------
// Operand buffers: one write port for all of them; A and B are read together, at the same address.
// ---------------------------------------------------------------------------------------------------------------------------------------------------
module buffers (
    input              clk,
    input              wr_en,
    input      [1:0]   wr_sel,
    input      [3:0]   wr_addr,
    input      [63:0]  wr_data,
    input      [3:0]   rd_addr,
    output     [63:0]  a_word,
    output     [63:0]  b_word,
    output reg [127:0] bias
);
    reg [63:0] mem_a [0:15];
    reg [63:0] mem_b [0:15];

    always @(posedge clk) begin
        if (wr_en && wr_sel == 2'd0)
            mem_a[wr_addr] <= wr_data;
        if (wr_en && wr_sel == 2'd1)
            mem_b[wr_addr] <= wr_data;
        if (wr_en && wr_sel == 2'd2 && !wr_addr[0])
            bias[63:0] <= wr_data;
        if (wr_en && wr_sel == 2'd2 && wr_addr[0])
            bias[127:64] <= wr_data;
    end

    assign a_word = mem_a[rd_addr];
    assign b_word = mem_b[rd_addr];
endmodule


// ---------------------------------------------------------------------------------------------------------------------------------------------------
// Controller. A job goes through these states; `count` starts at 0 in each of them:
//   FEED    one buffer word per cycle enters the skew lanes
//   SETTLE  the last operands are still on their way to PE (7, 7)
//   DRAIN   eight cycles, one row of sums per cycle goes to the requantisation lanes
//   FLUSH   the last rows are still in the pipeline of the lanes
// ---------------------------------------------------------------------------------------------------------------------------------------------------
module controller (
    input        clk,
    input        reset,
    input        start,
    input  [4:0] cfg_k,
    output       busy,
    output       feed,
    output       feed_first,
    output [3:0] feed_addr,
    output       drain,
    output [2:0] drain_row
);
    localparam IDLE = 3'd0, FEED = 3'd1, SETTLE = 3'd2, DRAIN = 3'd3, FLUSH = 3'd4;
    localparam SETTLE_CYCLES = 15;              // one skew register, then 7 rows + 7 columns
    localparam LANE_STAGES   = 4;

    reg [2:0] state;
    reg [4:0] count;
    reg [4:0] job_k;
    reg       last;                             // last cycle of the current state

    always @* begin
        case (state)
            FEED:    last = count + 1 == job_k;
            SETTLE:  last = count == SETTLE_CYCLES - 1;
            DRAIN:   last = count == 7;
            FLUSH:   last = count == LANE_STAGES - 1;
            default: last = 0;
        endcase
    end

    always @(posedge clk) begin
        if (reset) begin
            state <= IDLE;
            count <= 0;
            job_k <= 0;
        end else if (state == IDLE) begin
            count <= 0;
            if (start) begin
                state <= FEED;
                job_k <= cfg_k;
            end
        end else if (last) begin
            count <= 0;
            case (state)
                FEED:    state <= SETTLE;
                SETTLE:  state <= DRAIN;
                DRAIN:   state <= FLUSH;
                default: state <= IDLE;
            endcase
        end else begin
            count <= count + 1;
        end
    end

    assign busy       = state != IDLE;
    assign feed       = state == FEED;
    assign feed_first = feed && count == 0;
    assign feed_addr  = count[3:0];
    assign drain      = state == DRAIN;
    assign drain_row  = count[2:0];
endmodule


// ---------------------------------------------------------------------------------------------------------------------------------------------------
// Requantisation lane: turns the sums of one column into int8. Four pipeline stages, one value per cycle.
// Widths: |sum of products| <= 16 * 2^14 = 2^18, with the bias still 20 bits; times 255 still 28 bits. Nothing can overflow.
// ---------------------------------------------------------------------------------------------------------------------------------------------------
module requant_lane #(
    parameter ACC = 20
) (
    input                   clk,
    input                   reset,
    input  signed [ACC-1:0] acc,
    input  signed [15:0]    bias,
    input         [7:0]     mult,               // unsigned
    input         [4:0]     shift,              // 0 to 20
    input  signed [7:0]     zp,
    input                   relu,
    output reg    [7:0]     out_byte
);
    reg  signed [19:0] biased;                  // stage 1
    reg  signed [27:0] scaled;                  // stage 2
    reg  signed [27:0] rounded;                 // stage 3

    wire signed [8:0]  factor = {1'b0, mult};
    wire signed [27:0] scaled_next = biased * factor;

    // Round half up: add one half (in units of the result), then shift with the sign.
    wire signed [27:0] half = shift == 0 ? 28'sd0 : 28'sd1 <<< (shift - 5'd1);
    wire signed [27:0] with_half = scaled + half;

    // Add the zero point, then limit to int8. With relu, the lower limit is the zero point: the code of the real number 0.
    wire signed [28:0] moved = rounded + zp;
    wire signed [7:0]  lowest = relu ? zp : 8'sh80;
    wire               too_high = moved > 127;
    wire               too_low = moved < lowest;

    always @(posedge clk) begin
        if (reset) begin
            biased   <= 0;
            scaled   <= 0;
            rounded  <= 0;
            out_byte <= 0;
        end else begin
            biased   <= acc + bias;
            scaled   <= scaled_next;
            rounded  <= with_half >>> shift;
            out_byte <= too_high ? 8'h7f : too_low ? lowest : moved[7:0];
        end
    end
endmodule


// ---------------------------------------------------------------------------------------------------------------------------------------------------
// Top level: buffers, controller, skew lanes, 8 x 8 PEs, eight requantisation lanes.
// ---------------------------------------------------------------------------------------------------------------------------------------------------
module npu (
    input             clk,
    input             reset,
    // buffer writes
    input             wr_en,
    input      [1:0]  wr_sel,
    input      [3:0]  wr_addr,
    input      [63:0] wr_data,
    // job
    input             start,
    input      [4:0]  cfg_k,
    input      [7:0]  cfg_mult,
    input      [4:0]  cfg_shift,
    input      [7:0]  cfg_zp,
    input             cfg_relu,
    output            busy,
    // result
    output            out_valid,
    output     [2:0]  out_row,
    output     [63:0] out_data
);
    localparam ACC = 20;                        // bits of a sum

    wire         feed, feed_first, drain;
    wire [3:0]   feed_addr;
    wire [2:0]   drain_row;
    wire [63:0]  a_word, b_word;
    wire [127:0] bias;

    controller control (
        .clk(clk), .reset(reset), .start(start), .cfg_k(cfg_k), .busy(busy),
        .feed(feed), .feed_first(feed_first), .feed_addr(feed_addr), .drain(drain), .drain_row(drain_row)
    );

    buffers buffer (
        .clk(clk), .wr_en(wr_en), .wr_sel(wr_sel), .wr_addr(wr_addr), .wr_data(wr_data),
        .rd_addr(feed_addr), .a_word(a_word), .b_word(b_word), .bias(bias)
    );

    // Zeros enter the array when nothing is fed, so its multipliers do not toggle.
    wire [63:0] a_feed = feed ? a_word : 64'd0;
    wire [63:0] b_feed = feed ? b_word : 64'd0;

    // The requantisation parameters of the running job (the controller keeps K).
    reg [7:0] job_mult;
    reg [4:0] job_shift;
    reg [7:0] job_zp;
    reg       job_relu;

    always @(posedge clk) begin
        if (reset) begin
            job_mult  <= 0;
            job_shift <= 0;
            job_zp    <= 0;
            job_relu  <= 0;
        end else if (start && !busy) begin
            job_mult  <= cfg_mult;
            job_shift <= cfg_shift;
            job_zp    <= cfg_zp;
            job_relu  <= cfg_relu;
        end
    end

    genvar r, c;
    generate
        // Left edge: one lane per row; it also carries the flags of the element: {valid, first, value}.
        for (r = 0; r < 8; r = r + 1) begin : a_lane
            wire [9:0] skewed;
            skew_lane #(.WIDTH(10), .DEPTH(r + 1)) lane (
                .clk(clk), .reset(reset), .entering({feed, feed_first, a_feed[8*r +: 8]}), .skewed(skewed)
            );
        end

        // Upper edge: one lane per column.
        for (c = 0; c < 8; c = c + 1) begin : b_lane
            wire [7:0] skewed;
            skew_lane #(.WIDTH(8), .DEPTH(c + 1)) lane (
                .clk(clk), .reset(reset), .entering(b_feed[8*c +: 8]), .skewed(skewed)
            );
        end

        // The array. Each block holds the outputs of its PE; the neighbours read them by name.
        for (r = 0; r < 8; r = r + 1) begin : row
            for (c = 0; c < 8; c = c + 1) begin : col
                wire [7:0]     a_out, b_out, a_in, b_in;
                wire           valid_out, first_out, valid_in, first_in;
                wire [ACC-1:0] acc, acc_below;

                if (c == 0) begin : left
                    assign {valid_in, first_in, a_in} = a_lane[r].skewed;
                end else begin : left
                    assign {valid_in, first_in, a_in} = {row[r].col[c-1].valid_out, row[r].col[c-1].first_out, row[r].col[c-1].a_out};
                end

                if (r == 0) begin : up
                    assign b_in = b_lane[c].skewed;
                end else begin : up
                    assign b_in = row[r-1].col[c].b_out;
                end

                if (r == 7) begin : down
                    assign acc_below = acc;                 // no neighbour: the last row keeps its value
                end else begin : down
                    assign acc_below = row[r+1].col[c].acc;
                end

                pe #(.ACC(ACC)) cell_i (
                    .clk(clk), .reset(reset), .a_in(a_in), .b_in(b_in), .valid_in(valid_in), .first_in(first_in),
                    .drain(drain), .acc_below(acc_below),
                    .a_out(a_out), .b_out(b_out), .valid_out(valid_out), .first_out(first_out), .acc(acc)
                );
            end
        end

        // One requantisation lane per column. The sums of row 0 enter it while the array drains.
        for (c = 0; c < 8; c = c + 1) begin : lane
            wire [7:0] out_byte;
            requant_lane #(.ACC(ACC)) requant (
                .clk(clk), .reset(reset), .acc(row[0].col[c].acc), .bias(bias[16*c +: 16]),
                .mult(job_mult), .shift(job_shift), .zp(job_zp), .relu(job_relu), .out_byte(out_byte)
            );
            assign out_data[8*c +: 8] = out_byte;
        end
    endgenerate

    // The valid bit and the row number walk along with the four stages of the lanes.
    reg [3:0]  valid_pipe;
    reg [11:0] row_pipe;

    always @(posedge clk) begin
        if (reset) begin
            valid_pipe <= 0;
            row_pipe   <= 0;
        end else begin
            valid_pipe <= {valid_pipe[2:0], drain};
            row_pipe   <= {row_pipe[8:0], drain_row};
        end
    end

    assign out_valid = valid_pipe[3];
    assign out_row   = row_pipe[11:9];
endmodule
