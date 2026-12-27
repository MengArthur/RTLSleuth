"""Run and grade the agent on the GPU (published design, unknown bugs) and on the NPU (three injected bugs per design).

  python target_agent.py --target gpu --groups B D --repeats 5 --parallel 3 --model haiku
  python target_agent.py --target npu --groups B D --parallel 3
Finished sessions are skipped.
"""
import argparse
import importlib
import json
import random
import tempfile
from pathlib import Path

import cpu
import run
from target_session import SESSIONS, TOOLS, check_all

HIDDEN, MORE_HIDDEN = range(5000, 5300), range(10000, 11000)
PROMPT = """You are a hardware verification engineer. A design fails many random tests. It can have several independent bugs; nobody knows how many. Find and fix
all of them in the source. You only have the tools of the rtl-debug server. Start with `case`: it contains the specification. Give a short reason with every call.
Correct each cause with the smallest edit; do not work around it. Fix one bug, run `test`, and go on with the next failure until everything passes, then call
`finish` (line and cause of the last bug you fixed). Decide everything yourself. Write in English."""


def npu_sets(size=3, seed=5):
    """As many designs as there are bugs, three bugs each; every bug is used three times and never twice in one design."""
    ids, g = [b["id"] for b in importlib.import_module("npu").BUGS], random.Random(seed)
    while True:
        cols = [g.sample(ids, len(ids)) for _ in range(size)]
        rows = [tuple(c[i] for c in cols) for i in range(len(ids))]
        if all(len(set(r)) == size for r in rows):
            return ["+".join(r) for r in rows]


def final_text(t, log):
    start = t.original() if log["bug"] == "original" else t.inject(*log["bug"].split("+"))
    return run.apply(start, log["patch"])


def grade(log):
    t = importlib.import_module(log["target"])
    text = final_text(t, log)
    g = {"compiled": False, "hidden": {"passed": 0, "total": len(HIDDEN)}, "proof": None}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        try:
            v = t.build(text, d)
        except cpu.CompileError:
            return g
        res = check_all(t, v, HIDDEN)
        g |= {"compiled": True, "hidden": {"passed": res.count(None), "total": len(HIDDEN)}}
        kinds = [r["field"] for r in res if r]
        g["failures"] = {k: kinds.count(k) for k in set(kinds)}
        if not kinds:
            if hasattr(t, "prove"):
                g["proof"] = t.prove(text, d)
            if not (g["proof"] or {}).get("proven"):
                g["more"] = {"passed": check_all(t, v, MORE_HIDDEN).count(None), "total": len(MORE_HIDDEN)}
    return g


def one(target, name, bug, group, rep, model):
    sid = f"{target}_{name}_{group}_{model}_{rep}"
    f = SESSIONS / f"{sid}.json"
    log = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    if log.get("grade"):
        return None
    if not log.get("usage"):
        prompt = PROMPT + ("\n\n" + (cpu.HERE / "skills" / "rtl-debug" / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[2] if group == "D" else "")
        log = run.agent({"kind": "target", "target": target, "bug": bug, "group": group, "id": sid, "model": model}, prompt, TOOLS[group], f, model, 5400)
        f.write_text(json.dumps(log, indent=1), encoding="utf-8", newline="\n")
    log["grade"] = grade(log)
    f.write_text(json.dumps(log, indent=1), encoding="utf-8", newline="\n")
    g, u = log["grade"], log["usage"]
    return (f"{sid:32s} hidden {g['hidden']['passed']:3d}/{g['hidden']['total']} proven {(g['proof'] or {}).get('proven', '-')!s:5s} failing during the session "
            f"{' '.join(str(n) for _, n in log['progress'])} calls {len(log['steps']):3d} {u['seconds']:4d}s ${u['cost_usd'] or 0:.3f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, choices=["gpu", "npu"])
    ap.add_argument("--groups", nargs="*", default=["B", "D"])
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--only", nargs="*", type=int, help="NPU: numbers of the designs")
    a = ap.parse_args()
    if a.target == "gpu":
        importlib.import_module("gpu").fetch()
        jobs = [("original", "original")]
    else:
        jobs = [(f"{i:02d}", b) for i, b in enumerate(npu_sets(), 1) if not a.only or i in a.only]
    run.all_of([(one, a.target, n, b, g, r, a.model) for r in range(1, a.repeats + 1) for n, b in jobs for g in a.groups], a.parallel)
