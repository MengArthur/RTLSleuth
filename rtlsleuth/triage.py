"""Regression triage: many random tests fail at once, how many different problems are there?

Every failing program is shrunk, and the wrong value is traced back. Failures whose wrong value came through the same source lines are
put together. One group = one short example to look at. To measure this, several bugs are injected together and the true cause of every
failure is found by running its short program on CPUs that have only one of the bugs.

  python triage.py --bugs sh-strobe rem-sign branch-writes-rd --programs 40
"""
import argparse
import json
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cpu
import rv32
import shrink
import trace
import yosys
from bugs import inject

SEEDS = 3000


def key(diff):
    """The usual way: same instruction, same kind of error."""
    return f"{diff['insn'].split(':')[1].split()[0]} / {diff['field']}"


def path(net, source, vvp, prog, data, seed, diff, d):
    """The source lines the wrong value came through (three steps back; the RVFI report logic does not count)."""
    w = Path(d, "w.vcd")
    cpu.check(vvp, prog, data, seed, vcd=str(w))
    T = trace.Trace(net, w, source)
    lines = [s["line"] for s in T.back(trace.START[diff["field"]], diff["cycle"], 4, 1) if not s["signal"].startswith(("rvfi_", "dbg_"))]
    return " < ".join(str(l) for l in lines[:3] if l) or diff["field"]


def cpus(d, bugs):
    out = {}
    for name, ids in [("all", bugs)] + [(b, [b]) for b in bugs]:
        f = Path(d, f"{name}.v")
        f.write_text(inject(*ids), encoding="utf-8", newline="\n")
        out[name] = cpu.build(f, Path(d, f"{name}.vvp"))
    return out


def triage(bugs, n):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        v = cpus(d, bugs)
        progs = {s: rv32.generate(s) for s in range(SEEDS, SEEDS + n)}
        with ThreadPoolExecutor(shrink.WORKERS) as ex:
            first = dict(zip(progs, ex.map(lambda s: cpu.check(v["all"], *progs[s], seed=s), progs)))
        fails, src = [], inject(*bugs)
        net = yosys.netlist(Path(d, "all.v"), d)
        for s, long_diff in first.items():
            if not long_diff:
                continue
            short, diff, _ = shrink.shrink(v["all"], *progs[s], s)
            true = [b for b in bugs if cpu.check(v[b], short, progs[s][1], s)]
            fails.append({"seed": s, "before": key(long_diff), "after": path(net, src, v["all"], short, progs[s][1], s, diff, d), "insn": key(diff), "size": len(short), "program": rv32.listing(short), "true": true})
        return {"bugs": bugs, "programs": n, "failures": fails}


def score(fails, by):
    """Pairs of failures: put together correctly / wrongly. Failures with more than one true cause are left out."""
    f = [x for x in fails if len(x["true"]) == 1]
    c = Counter()
    for i, a in enumerate(f):
        for b in f[:i]:
            c[a[by] == b[by], a["true"] == b["true"]] += 1
    groups = defaultdict(Counter)
    for x in f:
        groups[x[by]][x["true"][0]] += 1
    pure = sum(g.most_common(1)[0][1] for g in groups.values())
    return {"failures": len(f), "groups": len(groups), "right_group": round(pure / max(1, len(f)), 3),
            "pair_precision": round(c[True, True] / max(1, c[True, True] + c[True, False]), 3),
            "pair_recall": round(c[True, True] / max(1, c[True, True] + c[False, True]), 3)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bugs", nargs="+", required=True)
    ap.add_argument("--programs", type=int, default=40)
    a = ap.parse_args()
    r = triage(a.bugs, a.programs)
    r["score"] = {"first difference only": score(r["failures"], "before"), "shrinking and back-trace": score(r["failures"], "after")}
    out = cpu.HERE / "results" / f"triage_{'_'.join(a.bugs)}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(r, indent=1), encoding="utf-8", newline="\n")
    print(f"{len(r['failures'])} of {a.programs} programs fail")
    groups = defaultdict(list)
    for x in r["failures"]:
        groups[x["after"]].append(x)
    for k, g in sorted(groups.items(), key=lambda x: -len(x[1])):
        s = min(g, key=lambda x: x["size"])
        print(f"{len(g):3d} x lines {k:20s} e.g. {s['insn']} (seed {s['seed']}): {'; '.join(l.split(': ', 1)[1] for l in s['program'][:-1])}   true cause: {dict(Counter(b for x in g for b in x['true']))}")
    print(json.dumps(r["score"], indent=1))
