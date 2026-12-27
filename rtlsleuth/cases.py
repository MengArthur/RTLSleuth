"""Build one debugging case per injected bug: a random program that fails, its shortest version and the first difference.
Saved in cases/<bug>.json so that every later step (agents, analysis) starts from the same evidence."""
import json
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

import cpu
import rv32
import shrink
import trace
import yosys
from bugs import BUGS, inject

CASES = cpu.HERE / "cases"
SEEDS = range(1000, 1600)                 # the agents' fixes are judged on other seeds (see grade.py)


def make(bug):
    with tempfile.TemporaryDirectory() as d:
        f = Path(d, "picorv32.v")
        f.write_text(inject(bug), encoding="utf-8", newline="\n")
        v = cpu.build(f, Path(d, "cpu.vvp"))
        t = time.time()
        seed, prog, data, long_diff = shrink.first_failure(v, SEEDS)
        t1 = time.time()
        short, diff, sims = shrink.shrink(v, prog, data, seed)
        t2 = time.time()
        cpu.check(v, short, data, seed, vcd=str(Path(d, "w.vcd")))
        T = trace.Trace(yosys.netlist(f, d), Path(d, "w.vcd"), f.read_text(encoding="utf-8"))
        sus = list(T.suspects(trace.START[diff["field"]], diff["cycle"], 60))
        line = BUGS[bug]["line"]
        rank = next((i + 1 for i, l in enumerate(sus) if abs(l - line) <= 1), None)
        case = {"bug": bug, "seed": seed, "long": [asdict(p) for p in prog], "short": [asdict(p) for p in short], "data": data,
                "long_diff": long_diff, "diff": diff, "shrink_sims": sims, "shrink_seconds": round(t2 - t1, 1),
                "find_seconds": round(t1 - t, 1), "bug_line": line, "suspects": sus, "rank": rank, "trace_seconds": round(time.time() - t2, 1)}
        CASES.mkdir(exist_ok=True)
        (CASES / f"{bug}.json").write_text(json.dumps(case, indent=1), encoding="utf-8", newline="\n")
        return case


def load(bug):
    c = json.loads((CASES / f"{bug}.json").read_text(encoding="utf-8"))
    c["long"], c["short"] = ([rv32.Ins(**p) for p in c[k]] for k in ("long", "short"))
    return c


if __name__ == "__main__":
    for b in sys.argv[1:] or BUGS:
        c = make(b)
        print(f"{b:22s} {len(c['long'])} -> {len(c['short'])} instructions, {c['shrink_sims']} simulations, {c['shrink_seconds']}s; "
              f"bug line is suspect number {c['rank']}", flush=True)
