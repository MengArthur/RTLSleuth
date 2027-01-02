# RTLSleuth

**An LLM agent that finds and fixes RTL bugs at 72% lower LLM cost. Exact tools search for the root cause, the LLM only decides. 93% of buggy CPUs repaired, against 80% for the same agent without these tools.**

一個會自己替晶片設計除錯的 AI agent：把失敗的測試縮到最短、沿著波形追到出錯的那一行 Verilog、修好並驗證。和只能重跑測試的 agent 相比，修好率從 80% 提高到 93%，LLM 成本少 72%。

**Author:** 林孟霆 &nbsp;|&nbsp; B.S. in Computer Science, NTHU · M.S. student, College of AI, NYCU · Parallel Computing Systems Lab (PCS Lab), Institute of Electronics, NYCU<br>
清大資工學士 · 交大 AI 學院碩士生 · 交大電子所平行運算系統實驗室

[Slides (PDF)](slides/RTLSleuth_slides.pdf) · [Slides with the demo video (PPTX)](slides/RTLSleuth_slides.pptx) · [Demo video](docs/demo.mp4) · [Replay page](docs/replay.html) (download and open, no installation)

![A RISC-V CPU fails its regression; the agent finds and fixes three bugs](docs/demo.gif)

*Upload a design, run its tests, get a patch to review. Here all 100 random tests of a CPU fail; the agent finds three different bugs in it, and 1,300 new tests pass, for about 2 cents. (Sped up, waiting time removed.)*

## Highlights

- **93% repaired instead of 80%, at 72% lower LLM cost.** 43 buggy versions of a RISC-V CPU with four bugs each, 86 sessions per side, against the same agent that can read, search, edit and re-run the tests.
- **Two real bugs in a GPU with 14k GitHub stars.** Nothing was injected (only syntax was converted for Icarus Verilog). Its own example programs pass, but 36 of 40 random kernels failed. The random tests exposed two design errors, and the agent fixed both in 10 of 10 sessions.
- **Works on your own design.** Upload Verilog with its testbench; no correct version of the RTL is needed. The output is a patch, the fixed files and a debug report.
- **Three kinds of chips, one agent.** A RISC-V CPU, a GPU, and an int8 NPU designed for this project (all 18 versions with three bugs each repaired).
- **Fixes are checked, not believed.** Every CPU, GPU and NPU result is judged by 300 hidden tests the agent never saw, plus equivalence proof with Yosys or 1,000 more tests.

## Why

Finding the cause of a failing simulation is mostly searching: which instruction matters, which of several hundred signals was wrong first, which branch was active in that cycle. An LLM can do it by reading source code, but it reads millions of tokens, and it can still guess wrong.

This search has exact answers, so RTLSleuth computes them with tools. **The tools search, the LLM decides.** That is where the saving comes from.

## The loop

```
random tests + reference model
  -> first wrong result                                              every retired instruction / every output is compared
  -> shrink            failing test -> 1 to 5 instructions           delta debugging, seconds
  -> back-trace        wrong value -> faulty line                    netlist (what can drive this signal)
                                                                     + waveform (what did drive it in this cycle)
  -> the agent decides: root cause, smallest fix                     LLM, through MCP tools and a debugging Skill
  -> regression        next failure, or finished
  -> hidden tests + equivalence proof                                the judge, invisible to the agent
```

One step of the trace, for a halfword load that forgets the sign:

```
rvfi_rd_wdata = 0xc026   (wanted 0xffffc026)
  cpuregs_wrdata = 0xc026   cycle 25    line 1321: latched_stalu ? alu_out_q : reg_out
    reg_out = 0xc026        cycle 25    line 1904: latched_is_lh: reg_out <= mem_rdata_word[15:0];     <- no $signed
```

At a multiplexer only the input that was selected is followed, and at a register the trace steps one clock cycle back.

## Results

Claude Haiku in all sessions. "Repaired" means that all 300 hidden tests pass, and 1,000 more if the circuit is not proven equal to the original.

**Four bugs per CPU.** 43 versions of PicoRV32 (about 3,000 lines), each with a different set of four injected bugs. The agent is not told how many bugs there are.

| The agent has | CPUs repaired | Bugs fixed | Input tokens | LLM cost |
|---|---:|---:|---:|---:|
| Source, search, edit, test feedback | 69 / 86 (80%) | 301 / 344 | 1.96M | $0.105 |
| **RTLSleuth: + shrinking, back-trace, Skill** | **80 / 86 (93%)** | **327 / 344** | **0.98M** | **$0.029** |

Tokens and cost are means per session. Compared CPU by CPU: 13 points more repaired (95% interval 2 to 23) and 45% fewer input tokens (38% to 52%). The saving is largest on the hardest CPUs.

**What each part adds** (first 24 CPUs, 48 sessions per row):

| Step | CPUs repaired | Input tokens |
|---|---|---|
| Test feedback → + shrinking | 34 → 35 | 38% fewer |
| → + back-trace and Skill | 35 → 43 | another 15% fewer (95% interval −1% to 28%) |

**A clean check.** The last 19 CPUs use 20 new bugs that were written after the tools and the Skill were finished, and hide every name that identifies the CPU. RTLSleuth repaired 37 of 38 against 35 of 38, with 43% fewer tokens and 63% lower cost. The saving is confirmed; these bugs are easier, so the repair rates are close.

**Other designs**

| Design | Result |
|---|---|
| [tiny-gpu](https://github.com/adam-maj/tiny-gpu), as published | both real bugs fixed in 10 of 10 sessions (5 with the back-trace, 5 without) |
| int8 NPU (8x8 systolic array, `rtlsleuth/npu/npu.v`), 3 bugs each | 36 of 36 sessions repaired (18 with the back-trace, 18 without), 25 with proof |
| One bug per CPU, 24 bugs x 3 runs | 70 of 72 repaired; 64 of 72 without any test feedback |
| [CirFix benchmark](https://github.com/hammad-a/verilog_repair), 32 bugs x 2 runs | agent with test feedback only, no back-trace: testbench passes in 62 of 64; 53 also pass a stricter check (50 equivalence proofs, 3 with a second test address) |

On the small designs (GPU, NPU) the agent also succeeds without the back-trace, and the back-trace does not save tokens there. The tools pay off when the design is large or several bugs overlap.

**Regression triage.** 176 failing tests from three broken CPUs were grouped by the source lines the wrong value came through: 16 groups instead of 37, and no group mixed two different bugs.

### The GPU bugs

| Found by random tests | Shortest failing kernel | Also reported by |
|---|---|---|
| `CMP`/`BRnzp`: the flags for "less" and "greater" are swapped, and the subtraction is unsigned | 6 instructions | [PR 53](https://github.com/adam-maj/tiny-gpu/pull/53), [issue 65](https://github.com/adam-maj/tiny-gpu/issues/65) |
| The next PC comes from the last thread of a block; with fewer than 4 threads that thread is off and the core hangs | 1 instruction | [PR 52](https://github.com/adam-maj/tiny-gpu/pull/52), [PR 48](https://github.com/adam-maj/tiny-gpu/pull/48) |

The tests found both before these reports were read. The reports are older, so this is an independent confirmation, not a first discovery.

## Run it

Needs Python 3.10+, [Icarus Verilog](https://github.com/steveicarus/iverilog) 12 and, for the agent, the Claude Code CLI. No commercial tools.

```bash
pip install -r requirements.txt
cd rtlsleuth
python app.py                       # the platform: http://127.0.0.1:8765
python app.py --demo                # without an LLM: the FIFO and CPU revision A examples show a saved run at its real pace
```

Upload your files (or pick an example), press **Run tests and debug**, and download the patch, the fixed files and a debug report.

| You give | |
|---|---|
| **Your design** | Verilog or SystemVerilog, one or more files, with include and memory files |
| **What is correct** | a testbench that prints PASS or ERROR, or any testbench plus a text file with the expected output |
| A specification | optional; a few sentences are enough |

No correct RTL is needed. If the testbench takes `+seed=N`, many seeds are run and the fix is checked with new ones. PicoRV32, tiny-gpu and the NPU
have built-in reference models and random tests: their Verilog alone is enough. A design without bugs ends with "nothing to debug".

The same from the command line:

```bash
python debug.py fifo.v fifo_tb.v          # your design and testbench -> runs/<name>/patch.diff, fixed files, report.md
python debug.py my_cpu.v --design cpu     # a version of PicoRV32, no testbench needed
```

Limits: simulation uses Icarus Verilog 12 (no UVM, no encrypted IP, no SystemVerilog interface ports); the trace counts cycles of one main clock; the agent sends the parts of the files that it reads to Claude.

The experiments:

```bash
python cpu.py 100                                    # 100 random programs: original CPU against the reference model
python cases.py lh-unsigned                          # one benchmark bug: find a failing program, shrink it, trace it
python run.py --bugs lh-unsigned --groups D          # one agent session, graded at the end
python gpu.py fetch && python gpu.py 40              # 40 random kernels on tiny-gpu
python run.py --sets --groups B D --parallel 4       # the comparison (24 CPUs, four bugs each)
python report.py sessions/<name>.json                # case report: symptom, reproducer, cause, evidence, fix, verification
pytest ../tests
```

## Where things are

| Path | What |
|---|---|
| `rtlsleuth/debug.py`, `app.py`, `web/` | Debug a design from the command line or in the browser; replay page |
| `rtlsleuth/custom.py`, `examples/` | Any uploaded design: file roles, clock detection, reading the verdict of the testbench, patch with the original file names |
| `rtlsleuth/demo/` | Saved runs for `app.py --demo` |
| `rtlsleuth/rv32.py`, `cpu.py`, `gpu.py`, `npu.py`, `tb/` | Reference models, random tests, lock-step comparison |
| `rtlsleuth/shrink.py` | Test shrinking |
| `rtlsleuth/trace.py` | Back-trace on netlist and waveform |
| `rtlsleuth/server.py`, `session.py`, `target_session.py` | MCP server (no third-party packages) and the tools of the agent |
| `rtlsleuth/skills/rtl-debug/SKILL.md` | The debugging procedure the agent follows |
| `rtlsleuth/run.py`, `target_agent.py`, `yosys.py` | Sessions, hidden tests, equivalence proof |
| `rtlsleuth/triage.py`, `report.py` | Grouping of failures, case reports |
| `rtlsleuth/cirfix.py`, `cirfix/` | The CirFix benchmark with automatic grading |
| `results/` | Tables and one row per CPU session (546) |

The agent has no shell and no file access, only the MCP tools. It cannot change the testbench or the reporting logic, and cannot add system tasks, so printing "passed" does not help.

## Notes on the experiments

- In the experiments, the bugs in the CPU and the NPU are injected; the correct design is known, which is what makes hidden grading and proof possible. On a new design the agent has only the tests.
- Not proven equal does not mean wrong: some fixes are a different circuit that passes every test.
- 72% compares the total LLM cost of all sessions. The mean saving per CPU is 56% (46% to 65%).
- In the 6 sessions that were not repaired, the agent stopped by itself with a branch or jump bug left. In 5 of them the trace had shown a source line that is not compiled (`ifdef`), which may have misled it. This is fixed now; the numbers are from before the fix.
- Sessions with a network error or a usage limit are not counted; they were run again.
- PicoRV32 is well known. Its signal names were replaced by codes, but in the first set the file name was still visible. The clean check removes it.
- The Skill was written after the first set of bugs, before the second.
- Costs are the API prices reported by the CLI.

## Credits

[PicoRV32](https://github.com/YosysHQ/picorv32) (ISC), [tiny-gpu](https://github.com/adam-maj/tiny-gpu) (no licence, downloaded by the user, not included), [CirFix](https://github.com/hammad-a/verilog_repair) (MIT, with parts under their own licences, see `rtlsleuth/cirfix/README.md`), [Icarus Verilog](https://github.com/steveicarus/iverilog), [Yosys](https://github.com/YosysHQ/yosys) through [YoWASP](https://yowasp.org), Claude Code. Claude assisted with the code.

Sister project: [PragmaSeer](https://github.com/MengArthur/PragmaSeer), an agent for high-level synthesis that traces routing congestion back to a line of C.
