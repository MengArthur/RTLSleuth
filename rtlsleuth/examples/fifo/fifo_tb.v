// Random pushes and pops, compared with a simple queue. Another seed: vvp sim +seed=7
`timescale 1ns/1ps
module fifo_tb;
    reg        clk = 0, rst_n = 0, wr_en = 0, rd_en = 0;
    reg  [7:0] wr_data = 0;
    wire [7:0] rd_data;
    wire       full, empty;
    wire [3:0] level;

    fifo dut (.clk(clk), .rst_n(rst_n), .wr_en(wr_en), .wr_data(wr_data), .rd_en(rd_en),
              .rd_data(rd_data), .full(full), .empty(empty), .level(level));

    always #5 clk = ~clk;

    reg [7:0] queue [0:1023];
    integer   head = 0, tail = 0, errors = 0, n, seed;

    initial begin
        if (!$value$plusargs("seed=%d", seed)) seed = 1;
        repeat (3) @(negedge clk);
        rst_n = 1;
        for (n = 0; n < 400; n = n + 1) begin
            @(negedge clk);
            // the outputs must agree with the queue
            if (level !== tail - head) begin
                $display("ERROR at %0t: level is %0d, expected %0d", $time, level, tail - head);
                errors = errors + 1;
            end
            if (full !== (tail - head == 8)) begin
                $display("ERROR at %0t: full is %b with %0d words", $time, full, tail - head);
                errors = errors + 1;
            end
            if (tail != head && rd_data !== queue[head]) begin
                $display("ERROR at %0t: rd_data is %h, expected %h", $time, rd_data, queue[head]);
                errors = errors + 1;
            end
            if (errors > 3) n = 400;
            wr_en   = ($random(seed) & 3) != 0;
            rd_en   = ($random(seed) & 3) == 0 || n > 200 && ($random(seed) & 1);
            wr_data = $random(seed);
            // update the queue the way the FIFO should at the next clock edge
            if (wr_en && tail - head < 8) begin
                if (rd_en && tail != head) begin queue[tail] = wr_data; tail = tail + 1; head = head + 1; end
                else begin queue[tail] = wr_data; tail = tail + 1; end
            end else if (rd_en && tail != head) head = head + 1;
        end
        if (errors == 0) $display("PASS: all checks are right");
        else             $display("FAIL: %0d errors", errors);
        $finish;
    end
endmodule
