# Results

## claude-haiku-5-5, signal names hidden, 4 bugs per CPU (114 sessions)

Compared on the 19 bugs that every group has.

| Group | The agent gets | Sessions | bugs fixed | CPU passes all hidden programs | proven equal | names the exact line | Tool calls | Seconds | Input tokens | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B | + test feedback | 38 | 144/152 (88% to 100%) | 35/38 (84% to 100%) | 32/38 (71% to 95%) | 0/38 (0% to 0%) | 40.6 | 200 | 1383k | 0.061 |
| D | + back-trace, waveform, skill | 38 | 151/152 (98% to 100%) | 37/38 (92% to 100%) | 34/38 (79% to 97%) | 0/38 (0% to 0%) | 34.5 | 121 | 747k | 0.022 |
| F | D without the skill | 38 | 147/152 (93% to 100%) | 35/38 (84% to 100%) | 32/38 (74% to 95%) | 0/38 (0% to 0%) | 39.7 | 148 | 968k | 0.033 |

Differences between groups, bug by bug (95 % interval):

| Step | Bugs fixed | CPU passes | Proven | Input tokens (ratio) | Seconds (ratio) |
|---|---|---|---|---|---|
| B → D | +5% (-1% to +12%) | +5% (-5% to +16%) | +5% (-13% to +24%) | 0.57 (0.47 to 0.69) | 0.67 (0.55 to 0.81) |
| B → F | +2% (-2% to +8%) | +0% (-8% to +8%) | +0% (-16% to +18%) | 0.69 (0.60 to 0.80) | 0.76 (0.65 to 0.89) |
| F → D | +3% (+0% to +7%) | +5% (+0% to +13%) | +5% (-8% to +18%) | 0.83 (0.70 to 0.96) | 0.89 (0.76 to 1.02) |

| Bug | Unit | B | D | F |
|---|---|---|---|---|
| jal-base, half-upper, mulhsu-rs2, or-as-xor |  | proven 2 of 4 | proven proven | proven 2 of 4 |
| half-upper, shamt-register, sh-data, slt-group |  | proven proven | proven proven | passes proven |
| rem-negative-dividend, jal-base, sra-group, jalr-no-jump |  | proven 2 of 4 | proven proven | 2 of 4 proven |
| sb-strobe, branch-target, div-top-bit, srl-by-1 |  | proven proven | proven proven | proven proven |
| lhu-size, lb-unsigned, imm-unsigned, shamt-register |  | proven proven | passes proven | proven proven |
| jalr-no-jump, lhu-size, sub-swapped, half-upper |  | proven proven | proven proven | proven proven |
| sh-data, div-top-bit, lhu-size, imm-unsigned |  | proven proven | proven proven | proven proven |
| divu-signed, slt-group, mulhu-group, sra-group |  | proven proven | proven passes | proven passes |
| mulhsu-rs2, jalr-no-jump, sb-strobe, divu-signed |  | proven proven | proven proven | proven proven |
| sub-swapped, divu-signed, shamt-register, branch-target |  | proven passes | proven proven | proven proven |
| branch-target, mulhu-group, lb-unsigned, mulhsu-rs2 |  | proven proven | proven proven | proven passes |
| srl-by-1, imm-unsigned, slt-group, rem-negative-dividend |  | proven proven | passes proven | proven proven |
| sra-group, rem-negative-dividend, branch-target, lhu-size |  | passes 0 of 4 | proven proven | proven proven |
| or-as-xor, mulhsu-rs2, half-upper, sub-swapped |  | proven proven | proven proven | proven proven |
| mulhu-group, sb-strobe, or-as-xor, div-top-bit |  | passes proven | proven proven | proven proven |
| slt-group, or-as-xor, srl-by-1, jal-base |  | proven proven | proven proven | proven proven |
| lb-unsigned, sra-group, rem-negative-dividend, sb-strobe |  | proven proven | proven proven | proven proven |
| shamt-register, sub-swapped, jal-base, sh-data |  | proven proven | proven 3 of 4 | proven 3 of 4 |
| imm-unsigned, sh-data, divu-signed, lb-unsigned |  | proven proven | proven proven | proven proven |

