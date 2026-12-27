# Results

## claude-haiku-5-5, signal names hidden, 1 bug per CPU (288 sessions)

Compared on the 24 bugs that every group has.

| Group | The agent gets | Sessions | bugs fixed | CPU passes all hidden programs | proven equal | names the exact line | Tool calls | Seconds | Input tokens | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A | source only, one attempt | 72 | 64/72 (78% to 99%) | 64/72 (78% to 99%) | 60/72 (68% to 96%) | 62/72 (72% to 99%) | 14.7 | 57 | 311k | 0.013 |
| B | + test feedback | 72 | 69/72 (89% to 100%) | 69/72 (89% to 100%) | 59/72 (67% to 96%) | 60/72 (69% to 96%) | 17.6 | 80 | 448k | 0.023 |
| C | + shrunk failing program | 72 | 66/72 (81% to 100%) | 66/72 (81% to 100%) | 59/72 (67% to 96%) | 62/72 (72% to 97%) | 16.8 | 60 | 347k | 0.014 |
| D | + back-trace, waveform, skill | 72 | 70/72 (93% to 100%) | 70/72 (93% to 100%) | 61/72 (71% to 96%) | 64/72 (76% to 100%) | 13.7 | 55 | 234k | 0.011 |

Differences between groups, bug by bug (95 % interval):

| Step | Bugs fixed | CPU passes | Proven | Input tokens (ratio) | Seconds (ratio) |
|---|---|---|---|---|---|
| A → B | +7% (+0% to +15%) | +7% (+0% to +15%) | -1% (-6% to +3%) | 1.23 (1.04 to 1.49) | 1.21 (1.04 to 1.44) |
| B → C | -4% (-8% to +0%) | -4% (-8% to +0%) | +0% (+0% to +0%) | 0.76 (0.66 to 0.89) | 0.86 (0.75 to 0.99) |
| C → D | +6% (-1% to +15%) | +6% (-1% to +15%) | +3% (-3% to +10%) | 0.84 (0.69 to 1.02) | 0.95 (0.82 to 1.09) |
| A → D | +8% (-0% to +19%) | +8% (-0% to +19%) | +1% (-6% to +12%) | 0.79 (0.63 to 0.98) | 0.99 (0.83 to 1.16) |
| B → D | +1% (-3% to +7%) | +1% (-3% to +7%) | +3% (-3% to +10%) | 0.64 (0.52 to 0.79) | 0.82 (0.69 to 0.96) |

| Bug | Unit | A | B | C | D |
|---|---|---|---|---|---|
| sltu-signed | ALU | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| sra-by-4 | shifter | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| shift-3 | shifter | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| lh-unsigned | load/store | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| load-lane-2 | load/store | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| sh-strobe | load/store | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| sb-data | load/store | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| store-imm | decoder | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| link-address | control | proven proven proven | proven proven proven | proven proven proven | proven proven ✗ |
| branch-writes-rd | control | ✗ passes ✗ | passes passes passes | ✗ passes passes | passes passes passes |
| bge-equal | ALU | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| bgeu-signed | ALU | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| auipc-pc | control | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| sltiu-group | decoder | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| mulhsu-sign | multiplier | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| mul-steps | multiplier | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| div-by-zero-sign | divider | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| rem-sign | divider | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| div-compare | divider | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| jalr-prefetch | control | ✗ ✗ ✗ | ✗ passes proven | proven ✗ ✗ | proven proven proven |
| branch-flush | control | ✗ ✗ proven | ✗ ✗ passes | ✗ ✗ ✗ | passes passes ✗ |
| rem-negative-divisor | divider | proven proven proven | proven proven proven | proven proven proven | proven proven proven |
| lhu-group | load/store | passes passes passes | passes passes passes | passes passes passes | passes passes passes |
| stale-alu-flag | control | proven ✗ proven | passes proven passes | proven passes passes | proven passes proven |

## claude-haiku-5-5, signal names hidden, 4 bugs per CPU (144 sessions)

Compared on the 24 bugs that every group has.

| Group | The agent gets | Sessions | bugs fixed | CPU passes all hidden programs | proven equal | names the exact line | Tool calls | Seconds | Input tokens | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B | + test feedback | 48 | 157/192 (71% to 92%) | 34/48 (54% to 85%) | 20/48 (25% to 60%) | 0/48 (0% to 0%) | 50.5 | 365 | 2416k | 0.140 |
| C | + shrunk failing program | 48 | 155/192 (69% to 92%) | 35/48 (56% to 88%) | 22/48 (29% to 62%) | 0/48 (0% to 0%) | 46.6 | 294 | 1417k | 0.056 |
| D | + back-trace, waveform, skill | 48 | 176/192 (84% to 98%) | 43/48 (81% to 96%) | 25/48 (35% to 69%) | 0/48 (0% to 0%) | 40.8 | 245 | 1157k | 0.035 |

Differences between groups, bug by bug (95 % interval):

| Step | Bugs fixed | CPU passes | Proven | Input tokens (ratio) | Seconds (ratio) |
|---|---|---|---|---|---|
| B → C | -1% (-9% to +7%) | +2% (-8% to +15%) | +4% (-6% to +15%) | 0.62 (0.53 to 0.72) | 0.89 (0.77 to 1.04) |
| C → D | +11% (-1% to +23%) | +17% (+2% to +33%) | +6% (-8% to +23%) | 0.85 (0.72 to 1.00) | 0.92 (0.78 to 1.09) |
| B → D | +10% (-2% to +21%) | +19% (+4% to +35%) | +10% (-2% to +25%) | 0.53 (0.45 to 0.62) | 0.82 (0.66 to 1.02) |

| Bug | Unit | B | C | D |
|---|---|---|---|---|
| sb-data, sra-by-4, div-compare, bge-equal |  | proven proven | proven proven | proven proven |
| jalr-prefetch, bge-equal, sra-by-4, shift-3 |  | 1 of 4 passes | 1 of 4 1 of 4 | proven proven |
| bgeu-signed, rem-negative-divisor, branch-writes-rd, rem-sign |  | passes passes | passes proven | passes 0 of 4 |
| mulhsu-sign, stale-alu-flag, sh-strobe, div-by-zero-sign |  | 3 of 4 proven | proven proven | passes proven |
| branch-writes-rd, lhu-group, sltiu-group, lh-unsigned |  | passes passes | passes passes | passes 0 of 4 |
| link-address, shift-3, store-imm, rem-negative-divisor |  | proven proven | proven passes | passes proven |
| rem-negative-divisor, link-address, load-lane-2, mul-steps |  | proven proven | proven proven | proven proven |
| sh-strobe, branch-flush, stale-alu-flag, store-imm |  | 2 of 4 2 of 4 | 2 of 4 passes | passes 2 of 4 |
| sltu-signed, sh-strobe, jalr-prefetch, div-compare |  | proven passes | proven 0 of 4 | proven proven |
| sra-by-4, div-compare, sltu-signed, branch-flush |  | 1 of 4 1 of 4 | 1 of 4 1 of 4 | 1 of 4 proven |
| auipc-pc, div-by-zero-sign, bge-equal, sltiu-group |  | proven proven | proven proven | passes proven |
| div-compare, jalr-prefetch, lh-unsigned, auipc-pc |  | proven 1 of 4 | 1 of 4 1 of 4 | 1 of 4 proven |
| stale-alu-flag, lh-unsigned, branch-flush, sh-strobe |  | 1 of 4 1 of 4 | 1 of 4 1 of 4 | passes passes |
| lhu-group, sb-data, div-by-zero-sign, link-address |  | passes passes | passes passes | passes passes |
| rem-sign, auipc-pc, link-address, branch-writes-rd |  | 3 of 4 0 of 4 | proven passes | passes passes |
| branch-flush, rem-sign, shift-3, load-lane-2 |  | 2 of 4 passes | proven 1 of 4 | proven proven |
| shift-3, bgeu-signed, auipc-pc, mulhsu-sign |  | proven proven | proven proven | proven proven |
| lh-unsigned, load-lane-2, mulhsu-sign, stale-alu-flag |  | passes proven | passes proven | proven proven |
| div-by-zero-sign, sltiu-group, bgeu-signed, sb-data |  | proven proven | passes proven | proven proven |
| sltiu-group, branch-writes-rd, mul-steps, sltu-signed |  | passes passes | proven passes | passes passes |
| load-lane-2, mulhsu-sign, sb-data, lhu-group |  | passes passes | passes passes | passes passes |
| mul-steps, store-imm, rem-negative-divisor, sra-by-4 |  | proven proven | proven proven | proven proven |
| bge-equal, mul-steps, rem-sign, bgeu-signed |  | proven proven | proven proven | proven proven |
| store-imm, sltu-signed, lhu-group, jalr-prefetch |  | 1 of 4 2 of 4 | 2 of 4 2 of 4 | passes passes |

## tiny-gpu as published, nothing injected

| Group | Sessions | All 300 hidden tests pass | Proven equal | Hidden tests passed, mean | Tool calls | Input tokens | Cost (USD) |
|---|---:|---:|---:|---:|---:|---:|---:|
| B | 5 | 5 | – | 300/300 | 19 | 389k | 0.017 |
| D | 5 | 5 | – | 300/300 | 28 | 732k | 0.024 |

## NPU, three injected bugs per design

| Group | Sessions | All 300 hidden tests pass | Proven equal | Hidden tests passed, mean | Tool calls | Input tokens | Cost (USD) |
|---|---:|---:|---:|---:|---:|---:|---:|
| B | 18 | 18 | 12 | 300/300 | 11 | 157k | 0.011 |
| D | 18 | 18 | 13 | 300/300 | 14 | 189k | 0.008 |

## CirFix benchmark

32 bugs, 64 sessions: testbench passes in 62, repaired (testbench and proof, or second address for the I2C slave) in 53. 25 of 32 bugs were repaired in every run.

Not repaired: first_counter_overflow_wadden_buggy2 (2 of 2), fsm_full_ssscrazy_buggy1 (2 of 2), fsm_full_ssscrazy_buggy2 (1 of 2), fsm_full_wadden_buggy2 (2 of 2), i2c_slave_model_wadden_buggy1 (1 of 2), keccak_wadden_buggy2 (1 of 2), sdram_controller_wadden_buggy1 (2 of 2)

