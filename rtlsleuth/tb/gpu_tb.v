// Runs one kernel on tiny-gpu. Both memories answer after 0 to 3 wait cycles. Prints every write to data memory.
// "cycle" is the number of rising clock edges so far.
`timescale 1ns/1ns
module tb;
    reg clk = 0, reset = 1, start = 0, dcr_we = 0;
    reg [7:0] threads = 1;
    integer cycle = 0, quiet = 0, seed = 1, i;
    reg [15:0] pmem [0:255];
    reg [7:0]  dmem [0:255];
    wire done;
    wire        p_valid;
    wire [7:0]  p_addr;
    reg         p_ready = 0;
    reg  [15:0] p_data = 0;
    wire [3:0]  r_valid, w_valid;
    wire [31:0] r_addr, w_addr, w_data;
    reg  [3:0]  r_ready = 0, w_ready = 0;
    reg  [31:0] r_data = 0;
    reg  [1:0]  wait_r [0:3], wait_w [0:3], wait_p = 0;

    gpu gpu_i (.clk(clk), .reset(reset), .start(start), .done(done), .device_control_write_enable(dcr_we), .device_control_data(threads),
        .program_mem_read_valid(p_valid), .program_mem_read_address(p_addr), .program_mem_read_ready(p_ready), .program_mem_read_data(p_data),
        .data_mem_read_valid(r_valid), .data_mem_read_address(r_addr), .data_mem_read_ready(r_ready), .data_mem_read_data(r_data),
        .data_mem_write_valid(w_valid), .data_mem_write_address(w_addr), .data_mem_write_data(w_data), .data_mem_write_ready(w_ready));

    always #5 clk = ~clk;

    initial begin
        $readmemh("p.hex", pmem);
        $readmemh("d.hex", dmem);
        if (!$value$plusargs("threads=%d", threads)) threads = 4;
        if (!$value$plusargs("seed=%d", seed)) seed = 1;
        if ($test$plusargs("vcd")) begin $dumpfile("wave.vcd"); $dumpvars(0, gpu_i); end
        for (i = 0; i < 4; i = i + 1) begin wait_r[i] = 0; wait_w[i] = 0; end
        repeat (2) @(negedge clk);
        reset = 0; dcr_we = 1;
        @(negedge clk);
        dcr_we = 0; start = 1;
    end

    always @(posedge clk) begin
        cycle <= cycle + 1;
        quiet <= quiet + 1;
        p_ready <= 0;
        if (p_valid && !p_ready) begin
            if (wait_p != 0) wait_p <= wait_p - 1;
            else begin p_ready <= 1; p_data <= pmem[p_addr]; wait_p <= $random(seed); end
        end
        for (i = 0; i < 4; i = i + 1) begin
            r_ready[i] <= 0;
            w_ready[i] <= 0;
            if (r_valid[i] && !r_ready[i]) begin
                if (wait_r[i] != 0) wait_r[i] <= wait_r[i] - 1;
                else begin r_ready[i] <= 1; r_data[8*i +: 8] <= dmem[r_addr[8*i +: 8]]; wait_r[i] <= $random(seed); end
            end
            if (w_valid[i] && !w_ready[i]) begin
                if (wait_w[i] != 0) wait_w[i] <= wait_w[i] - 1;
                else begin
                    w_ready[i] <= 1;
                    dmem[w_addr[8*i +: 8]] <= w_data[8*i +: 8];
                    wait_w[i] <= $random(seed);
                    quiet <= 0;
                    $display("W %0d %0d %h %h", cycle, i, w_addr[8*i +: 8], w_data[8*i +: 8]);
                end
            end
        end
    end

    always @(negedge clk) begin
        if (done === 1'b1) begin $display("DONE %0d", cycle); $finish; end
        if (quiet > 3000) begin $display("HANG %0d no write for 3000 cycles", cycle); $finish; end
    end
endmodule
