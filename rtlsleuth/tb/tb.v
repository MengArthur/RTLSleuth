// Runs one program on PicoRV32 (RV32IM) and prints every retired instruction through the RVFI port.
// Memory answers after 0 to 3 wait cycles. "cycle" is the number of rising clock edges so far.
`timescale 1ns/1ns
module tb;
    reg clk = 0, resetn = 0;
    integer cycle = 0, quiet = 0, seed = 1, n = 0, max = 100000;
    reg [1023:0] hex;
    reg [31:0] mem [0:2047];

    wire        trap, mem_valid, mem_instr;
    wire [31:0] mem_addr, mem_wdata;
    wire [3:0]  mem_wstrb;
    reg         mem_ready = 0;
    reg  [31:0] mem_rdata = 0;
    reg  [1:0]  waits = 0;

    wire        rvfi_valid, rvfi_trap;
    wire [31:0] rvfi_insn, rvfi_pc_rdata, rvfi_rd_wdata, rvfi_mem_addr, rvfi_mem_wdata;
    wire [4:0]  rvfi_rd_addr;
    wire [3:0]  rvfi_mem_wmask;

    picorv32 #(.ENABLE_MUL(1), .ENABLE_DIV(1), .REGS_INIT_ZERO(1)) cpu (
        .clk(clk), .resetn(resetn), .trap(trap),
        .mem_valid(mem_valid), .mem_instr(mem_instr), .mem_ready(mem_ready),
        .mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_wstrb(mem_wstrb), .mem_rdata(mem_rdata),
        .pcpi_wr(1'b0), .pcpi_rd(32'd0), .pcpi_wait(1'b0), .pcpi_ready(1'b0), .irq(32'd0),
        .rvfi_valid(rvfi_valid), .rvfi_trap(rvfi_trap), .rvfi_insn(rvfi_insn), .rvfi_pc_rdata(rvfi_pc_rdata),
        .rvfi_rd_addr(rvfi_rd_addr), .rvfi_rd_wdata(rvfi_rd_wdata),
        .rvfi_mem_addr(rvfi_mem_addr), .rvfi_mem_wmask(rvfi_mem_wmask), .rvfi_mem_wdata(rvfi_mem_wdata));

    always #5 clk = ~clk;

    initial begin
        if (!$value$plusargs("hex=%s", hex)) $finish;
        if (!$value$plusargs("seed=%d", seed)) seed = 1;
        if (!$value$plusargs("max=%d", max)) max = 100000;       // the program is known to need fewer instructions than this
        $readmemh(hex, mem);
        if ($test$plusargs("vcd")) begin $dumpfile("wave.vcd"); $dumpvars(0, cpu); end
    end

    always @(posedge clk) begin
        cycle <= cycle + 1;
        if (cycle == 4) resetn <= 1;
        mem_ready <= 0;
        if (mem_valid && !mem_ready) begin
            if (waits != 0) waits <= waits - 1;
            else begin
                mem_ready <= 1;
                mem_rdata <= mem[mem_addr[12:2]];
                if (mem_wstrb[0]) mem[mem_addr[12:2]][7:0]   <= mem_wdata[7:0];
                if (mem_wstrb[1]) mem[mem_addr[12:2]][15:8]  <= mem_wdata[15:8];
                if (mem_wstrb[2]) mem[mem_addr[12:2]][23:16] <= mem_wdata[23:16];
                if (mem_wstrb[3]) mem[mem_addr[12:2]][31:24] <= mem_wdata[31:24];
                waits <= $random(seed);
            end
        end
    end

    always @(negedge clk) begin
        quiet <= rvfi_valid ? 0 : quiet + 1;
        if (rvfi_valid) begin
            $display("R %0d %h %h %h %h %h %h %h", cycle, rvfi_pc_rdata, rvfi_insn, rvfi_rd_addr, rvfi_rd_wdata,
                     rvfi_mem_addr, rvfi_mem_wmask, rvfi_mem_wdata);
            n = n + 1;
            if (n >= max) begin $display("LONG %0d", cycle); $finish; end
            if (rvfi_trap) begin $display("TRAP %0d", cycle); $finish; end
        end
        if (quiet > 400) begin $display("HANG %0d", cycle); $finish; end
        if (cycle > 30000) begin $display("LONG %0d", cycle); $finish; end
    end
endmodule
