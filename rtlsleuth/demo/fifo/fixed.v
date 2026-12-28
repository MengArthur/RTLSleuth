// Synchronous FIFO with first-word fall-through.
`timescale 1ns/1ps
module fifo #(
    parameter WIDTH = 8,
    parameter DEPTH = 8,
    parameter ADDR  = 3
) (
    input  wire             clk,
    input  wire             rst_n,
    input  wire             wr_en,
    input  wire [WIDTH-1:0] wr_data,
    input  wire             rd_en,
    output wire [WIDTH-1:0] rd_data,
    output wire             full,
    output wire             empty,
    output reg  [ADDR:0]    level
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    reg [ADDR-1:0]  wr_ptr, rd_ptr;

    wire push = wr_en && !full;
    wire pop  = rd_en && !empty;

    assign full    = (level == DEPTH);
    assign empty   = (level == 0);
    assign rd_data = mem[rd_ptr];

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            wr_ptr <= 0;
            rd_ptr <= 0;
            level  <= 0;
        end else begin
            if (push) begin
                mem[wr_ptr] <= wr_data;
                wr_ptr      <= wr_ptr + 1'b1;
            end
            if (pop)
                rd_ptr <= rd_ptr + 1'b1;
            if (push && !pop)
                level <= level + 1'b1;
            else if (pop && !push)
                level <= level - 1'b1;
        end
    end
endmodule
