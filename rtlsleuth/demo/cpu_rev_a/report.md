# Debug report: cpu_rev_a_1798455992

**Status:** fixed, all new tests pass

## First failure, shortened

```
PicoRV32, a 32-bit RISC-V CPU (RV32IM, no interrupts, no compressed instructions), source file picorv32.v, disagrees with the reference model on a test program. There can be several independent bugs in picorv32.v; this program shows one of them. The testbench and the reference model are correct.
100 of 100 random programs fail at the moment.
First difference: retired instruction number 2, reported in clock cycle 54
  instruction: 8: ebreak
  rd: wanted 0x0, got 0x7
  the CPU executed instruction word 0x02d783b3 instead of 0x00100073

Program (2 instructions, automatically reduced from 151; all registers start at 0):
     0: beq x4, x10, 0x8
     4: mul x7, x15, x13
>    8: ebreak

Correct results of the last instructions before the difference (pc: rd = value / store):
     0: beq x4, x10, 0x8
```

## What the agent changed, in order

- A taken branch must discard the sequential prefetch (pc+4) that was already in flight; without this, its completion sets decoder_trigger and the wrong word is decoded as pc 8.
  - test: 48 of 100 random programs still fail (before: 100). Next failure:
- LH must sign-extend the loaded halfword to 32 bits (as LB already does on the next line); the unextended value 0xab6f is wrong for bit 15 set.
  - test: 11 of 100 random programs still fail (before: 48). Next failure:
- Signed REM takes the sign of the dividend (rs1) only, so the outsign term for rem must test pcpi_rs1[31], not the XOR of both operand signs.
  - test: all 100 random programs pass

## All changes

```diff
--- a/cpu_rev_a.v
+++ b/cpu_rev_a.v
@@ -1815,6 +1815,7 @@
 					if (mem_done)
 						cpu_state <= cpu_state_fetch;
 					if (TWO_CYCLE_COMPARE ? alu_out_0_q : alu_out_0) begin
+						decoder_trigger <= 0;
 						set_mem_do_rinst = 1;
 					end
 				end else begin
@@ -1900,7 +1901,7 @@
 						(* parallel_case, full_case *)
 						case (1'b1)
 							latched_is_lu: reg_out <= mem_rdata_word;
-							latched_is_lh: reg_out <= mem_rdata_word[15:0];
+							latched_is_lh: reg_out <= $signed(mem_rdata_word[15:0]);
 							latched_is_lb: reg_out <= $signed(mem_rdata_word[7:0]);
 						endcase
 						decoder_trigger <= 1;
@@ -2472,7 +2473,7 @@
 			running <= 1;
 			dividend <= (instr_div || instr_rem) && pcpi_rs1[31] ? -pcpi_rs1 : pcpi_rs1;
 			divisor <= ((instr_div || instr_rem) && pcpi_rs2[31] ? -pcpi_rs2 : pcpi_rs2) << 31;
-			outsign <= (instr_div && (pcpi_rs1[31] != pcpi_rs2[31]) && |pcpi_rs2) || (instr_rem && (pcpi_rs1[31] != pcpi_rs2[31]));
+			outsign <= (instr_div && (pcpi_rs1[31] != pcpi_rs2[31]) && |pcpi_rs2) || (instr_rem && pcpi_rs1[31]);
 			quotient <= 0;
 			quotient_msk <= 1 << 31;
 		end else
```

## Verification

1300 of 1300 random tests that the agent never saw pass.

claude-haiku-5-5, 29 tool calls, 163 s, $0.022. Review the diff before you merge it.
