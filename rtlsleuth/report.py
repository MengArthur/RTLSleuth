"""Write the case report a support engineer would send: symptom, how to reproduce, cause, evidence, fix, verification.

  python report.py sessions/lh-unsigned_D_haiku_1.json        -> reports/lh-unsigned_D_haiku_1.md
"""
import json
import sys
from pathlib import Path

import cpu


def report(s):
    d, g, f = s["case"]["diff"], s.get("grade") or {}, s.get("finish")
    why = next((x["result"] for x in s["steps"] if x["tool"] == "why" and x["ok"]), None)
    proof = g.get("proof") or {}
    good = g.get("hidden", {}).get("passed") == g.get("hidden", {}).get("total")
    o = [f"# Case {s['id']}", "", f"**Status:** {'fixed and proven' if proof.get('proven') else 'fixed, passes all tests, not proven' if good else 'NOT fixed'}", "",
         "## Symptom", "", f"`{d['insn'].strip()}` gives a wrong {d['field']}: expected `{d['want']}`, got `{d['got']}`."]
    if d.get("executed"):
        o.append(f"The CPU executed {d['executed']}.")
    o += ["", "## Reproduce", "", f"The failing random program had {s['case']['long_n']} instructions. This is the shortest one that still fails "
          f"({len(s['case']['short']) - 1} instructions, found in {s['case']['shrink_seconds']} s with {s['case']['shrink_sims']} simulations):", "", "```", *s["case"]["short"], "```", "",
          "## Cause", "", f"`{f['file']}` line {f['line']}: {f['cause']}" if f else "Not found.", ""]
    if why:
        o += ["## Evidence", "", "Back-trace from the wrong value:", "", "```", why, "```", ""]
    o += ["## Fix", "", "```diff", s["patch"].rstrip() or "(no change)", "```", "", "## Verification", "",
          f"- {g['hidden']['passed']} of {g['hidden'].get('run', g['hidden']['total'])} new random programs match the reference model" if g.get("hidden") else "- not graded"]
    if proof:
        o.append(f"- Equivalence with the original CPU: {proof['points']} points, " + ("all proven equal" if proof["proven"] else f"not proven for {', '.join(proof['unproven'][:8])}"))
    if g.get("same_text"):
        o[-1 - bool(proof)] = "- The repaired source is identical to the original CPU before the bug was put in"
        o = o[:-1] if proof else o
    o += ["", f"Agent: {s.get('usage', {}).get('model', s['model'])}, {len(s['steps'])} tool calls, {s.get('usage', {}).get('seconds', '?')} s.", ""]
    return "\n".join(o)


if __name__ == "__main__":
    out = cpu.HERE / "reports"
    out.mkdir(exist_ok=True)
    for a in sys.argv[1:]:
        s = json.loads(Path(a).read_text(encoding="utf-8"))
        (out / f"{s['id']}.md").write_text(report(s), encoding="utf-8", newline="\n")
        print(out / f"{s['id']}.md")
