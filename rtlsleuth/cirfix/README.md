# CirFix bugs

32 Verilog bugs in 11 designs, taken from the benchmark of
*CirFix: Automatically Repairing Defects in Hardware Design Code* (Ahmad, Huang, Weimer, ASPLOS 2022),
<https://github.com/hammad-a/verilog_repair>. The benchmark repository is under the MIT licence (`LICENSE`).
Some designs in it come from other projects and keep their own licence, stated in the header of each file:
SHA-3 (Apache 2.0), Tate pairing (LGPL 3 or later), Reed-Solomon decoder (GPL 3 or later), I2C (its own permissive terms).
The full texts are in `LICENSE-Apache-2.0.txt`, `LICENSE-LGPL-3.0.txt` and `LICENSE-GPL-3.0.txt`.

Each folder is one case: `buggy.v` and `correct.v` (the same source file), `tb.v` (testbench), the other source files.
`../cirfix.py` runs and grades them; `python cirfix.py check` verifies the data.

## Changes to the original files

- Line ends and text encoding were normalised.
- `buggy.v`: comment lines that exist only in the buggy file were blanked, because they show the original code or describe the
  bug. Line numbers are unchanged.
- `tb.v`: a module `limit` was added at the end (time limit, optional waveform). A `timescale` was added where there was none.
- Decoder testbench: outputs are sampled 0.1 ns after the clock edge. The inputs change exactly on two of the clock edges, and
  the original result depended on the simulator.
- I2C testbench: both cores drive the same `ack` and `inta` wires. Icarus Verilog feeds the resolved value back into the cores, so each
  core now has its own wire, joined by `assign`.
- Reed-Solomon testbench: the absolute path was removed and the two data files are in hexadecimal (`$readmemh`) to save space.
- Tate pairing, `f3m.v`: six helper modules were rewritten with vector operations because the original is far too slow in Icarus
  Verilog (over an hour, estimated). Each was proven equivalent to the original with Yosys. The bugs are in `tate_pairing.v`, which is unchanged.

With these changes the correct designs print the same rows as the expected outputs in the benchmark (made with Synopsys VCS).
