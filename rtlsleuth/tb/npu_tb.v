// Runs a list of commands on the NPU: buffer writes and jobs, with random idle cycles between them. Prints every output row.
// One file can hold several tests; each one starts with a reset and with cycle = 0.
// "cycle" is the number of rising clock edges since the start of the test. Inputs change at falling edges.
`timescale 1ns/1ns
module tb;
    reg clk = 0, reset = 1, wr_en = 0, start = 0;
    reg [1:0]  wr_sel = 0;
    reg [3:0]  wr_addr = 0;
    reg [63:0] wr_data = 0;
    reg [4:0]  k = 0, shift = 0;
    reg [7:0]  mult = 0, zp = 0;
    reg        relu = 0;
    wire busy, out_valid;
    wire [2:0]  out_row;
    wire [63:0] out_data;
    integer cycle = 0, seed = 1, i = 0, job = -1, rows = 0, quiet = 0, idle;
    reg [71:0] cmd [0:8191];            // {operation, address, data}; operation 0 to 2: write A, B, bias; 3: start a job; 4: new test; 5: end of test; f: stop

    npu npu_i (.clk(clk), .reset(reset), .wr_en(wr_en), .wr_sel(wr_sel), .wr_addr(wr_addr), .wr_data(wr_data), .start(start), .cfg_k(k),
        .cfg_mult(mult), .cfg_shift(shift), .cfg_zp(zp), .cfg_relu(relu), .busy(busy), .out_valid(out_valid), .out_row(out_row), .out_data(out_data));

    always #5 clk = ~clk;

    always @(posedge clk) begin
        cycle <= cycle + 1;
        if (out_valid) begin
            $display("O %0d %0d %0d %h", cycle, job, out_row, out_data);
            rows <= rows + 1;
        end
    end

    initial begin
        $readmemh("c.hex", cmd);
        if ($test$plusargs("vcd")) begin $dumpfile("wave.vcd"); $dumpvars(0, npu_i); end
        while (cmd[i][71:68] != 4'hf) begin
            if (cmd[i][71:68] == 4) begin                                // next test
                $display("TEST");
                seed = cmd[i][31:0];
                cycle = 0;
                job = -1;
                reset = 1;
                repeat (2) @(negedge clk);
                reset = 0;
            end else if (cmd[i][71:68] == 5) begin                       // end of the test: late extra rows would show here
                repeat (20) @(negedge clk);
                $display("DONE %0d", cycle);
            end else begin
                idle = $random(seed);
                if (idle[2:0] == 0) repeat (idle[4:3]) @(negedge clk);
                if (cmd[i][71:68] == 3) begin
                    start = 1;
                    {k, mult, shift, zp, relu} = cmd[i][26:0];
                    job = job + 1;
                    rows = 0;
                    quiet = 0;
                    @(negedge clk);
                    start = 0;
                    {k, mult, shift, zp, relu} = $random(seed);          // the configuration is only valid together with start
                    while ((rows < 8 || busy !== 0) && quiet < 300) begin
                        @(negedge clk);
                        quiet = quiet + 1;
                    end
                    if (quiet == 300) begin                              // give up this test
                        $display("HANG %0d", cycle);
                        while (cmd[i+1][71:68] != 4 && cmd[i+1][71:68] != 4'hf) i = i + 1;
                    end
                end else begin
                    wr_en = 1;
                    {wr_sel, wr_addr, wr_data} = cmd[i][69:0];
                    @(negedge clk);
                    wr_en = 0;
                end
            end
            i = i + 1;
        end
        $finish;
    end
endmodule
