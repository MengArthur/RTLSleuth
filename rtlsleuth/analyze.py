"""Summarise sessions/*.json -> results/summary.md and results/summary.json.

A session counts as fixed when all hidden programs pass (300, and 1,000 more if the circuit is not proven equal), and as proven when Yosys shows that
the CPU equals the original. "Fixed but not proven" is a different circuit, not necessarily a wrong one.
Groups are compared bug by bug (same bugs, same number of repeats); intervals come from resampling the bugs.
"""
import json
import random
import statistics as st
from collections import defaultdict

import cpu
from bugs import BUGS
from session import SESSIONS

WHAT = {"A": "source only, one attempt", "B": "+ test feedback", "C": "+ shrunk failing program", "D": "+ back-trace, waveform, skill", "F": "D without the skill"}
METRICS = {"part": "bugs fixed", "fixed": "CPU passes all hidden programs", "proven": "proven equal", "line": "names the exact line"}


def load():
    rows = []
    for f in sorted(SESSIONS.glob("*.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        g = s.get("grade")
        if not g:
            continue
        ok = g["compiled"] and all(h["passed"] == h["total"] for h in (g["hidden"], g.get("more") or {"passed": 0, "total": 0}))
        bugs = s["bug"].split("+")
        n = len(g.get("bugs_fixed", [])) if len(bugs) > 1 else int(ok)
        rows.append({"id": s["id"], "bug": s["bug"], "group": s["group"], "names": s.get("names", "original") + (f", {len(bugs)} bugs per CPU" if len(bugs) > 1 else ", 1 bug per CPU"), "bugs": len(bugs), "part": n / len(bugs), "model": s["usage"].get("model") or s["model"],
                     "fixed": ok, "proven": ok and bool((g["proof"] or {}).get("proven")), "line": g["line_error"] == 0,
                     "calls": len(s["steps"]), "os": s["usage"].get("os", "nt"), "seconds": s["usage"]["seconds"], "tokens": s["usage"]["input_tokens"], "out": s["usage"]["output_tokens"] or 0,
                     "cost": s["usage"].get("cost_usd") or 0, "tests": (s["finish"] or {}).get("tests"), "ended": bool(s["finish"])})
    return rows


def interval(per_bug, n=4000, seed=0):
    """Mean over bugs and its 95 % bootstrap interval."""
    v = list(per_bug)
    g = random.Random(seed)
    b = sorted(sum(g.choices(v, k=len(v))) / len(v) for _ in range(n))
    return sum(v) / len(v), b[int(.025 * n)], b[int(.975 * n) - 1]


def others(js):
    """GPU, NPU and the CirFix benchmark: simple counts."""
    out = []
    read = lambda d: [s for s in (json.loads(f.read_text(encoding="utf-8")) for f in sorted((cpu.HERE / d).glob("*.json"))) if s.get("grade")]
    T = read("sessions_targets")
    for target, title in (("gpu", "tiny-gpu as published, nothing injected"), ("npu", "NPU, three injected bugs per design")):
        S = [s for s in T if s["target"] == target]
        if not S:
            continue
        out += [f"## {title}", "", "| Group | Sessions | All 300 hidden tests pass | Proven equal | Hidden tests passed, mean | Tool calls | Input tokens | Cost (USD) |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for g in sorted({s["group"] for s in S}):
            R = [s for s in S if s["group"] == g]
            ok = [s for s in R if s["grade"]["hidden"]["passed"] == s["grade"]["hidden"]["total"]]
            m = lambda f: st.mean(f(s) for s in R)
            row = {"n": len(R), "ok": len(ok), "proven": sum(bool((s["grade"]["proof"] or {}).get("proven")) for s in R), "hidden": m(lambda s: s["grade"]["hidden"]["passed"]),
                   "calls": m(lambda s: len(s["steps"])), "tokens": m(lambda s: s["usage"]["input_tokens"]), "cost": m(lambda s: s["usage"].get("cost_usd") or 0)}
            js["tables"][f"{target}/{g}"] = row
            out.append(f"| {g} | {row['n']} | {row['ok']} | {row['proven'] if target == 'npu' else '–'} | {row['hidden']:.0f}/300 | {row['calls']:.0f} | {row['tokens'] / 1000:.0f}k | {row['cost']:.3f} |")
        out.append("")
    C = read("sessions_cirfix")
    if C:
        by = defaultdict(list)
        for s in C:
            by[s["bug"]].append(s["grade"])
        n = len(C)
        t, p, r = (sum(bool(f(s["grade"])) for s in C) for f in (lambda g: g["testbench"], lambda g: (g["proof"] or {}).get("proven"), lambda g: g["repaired"]))
        always = sum(all(g["repaired"] for g in v) for v in by.values())
        js["tables"]["cirfix"] = {"sessions": n, "bugs": len(by), "testbench": t, "proven": p, "repaired": r, "repaired_every_time": always}
        out += ["## CirFix benchmark", "", f"{len(by)} bugs, {n} sessions: testbench passes in {t}, repaired (testbench and proof, or second address for the I2C slave) in {r}. "
                f"{always} of {len(by)} bugs were repaired in every run.", "", "Not repaired: " + ", ".join(f"{b} ({sum(not g['repaired'] for g in v)} of {len(v)})" for b, v in by.items()
                if not all(g["repaired"] for g in v)), ""]
    return out


def main():
    rows = load()
    out, js = ["# Results", ""], {"sessions": rows, "tables": {}}
    for names, model in sorted({(r["names"], r["model"]) for r in rows}):
        R = [r for r in rows if (r["names"], r["model"]) == (names, model)]
        by = defaultdict(lambda: defaultdict(list))
        for r in R:
            by[r["group"]][r["bug"]].append(r)
        groups = sorted(by)
        common = set.intersection(*(set(by[g]) for g in groups))
        out += [f"## {model}, signal names {names} ({len(R)} sessions)", "",
                f"Compared on the {len(common)} bugs that every group has.", "",
                "| Group | The agent gets | Sessions | " + " | ".join(METRICS.values()) + " | Tool calls | Seconds | Input tokens | Cost (USD) |",
                "|---|---|---:|" + "---:|" * (len(METRICS) + 4)]
        T = {}
        for g in groups:
            rs = [r for b in common for r in by[g][b]]
            m = {k: interval([st.mean(r[k] for r in by[g][b]) for b in sorted(common)]) for k in METRICS}
            fast = [r for r in rs if r["os"] == "posix"] or rs                  # sessions from the slow laptop do not count for the time
            T[g] = {"n": len(rs), **{k: {"count": sum(r[k] for r in rs), "mean": round(v[0], 3), "low": round(v[1], 3), "high": round(v[2], 3)} for k, v in m.items()},
                    **{k: round(st.mean(r[k] for r in rs), 4) for k in ("calls", "tokens", "cost")}, "seconds": round(st.mean(r["seconds"] for r in fast))}
            out.append(f"| {g} | {WHAT[g]} | {len(rs)} | " + " | ".join(f"{'PART' if k == 'part' else str(sum(r[k] for r in rs)) + '/' + str(len(rs))} ({v[1]:.0%} to {v[2]:.0%})" for k, v in m.items())
.replace("PART", f"{sum(round(r['part'] * r['bugs']) for r in rs)}/{sum(r['bugs'] for r in rs)}")
                       + f" | {T[g]['calls']:.1f} | {T[g]['seconds']:.0f} | {T[g]['tokens'] / 1000:.0f}k | {T[g]['cost']:.3f} |")
        out += ["", "Differences between groups, bug by bug (95 % interval):", "", "| Step | Bugs fixed | CPU passes | Proven | Input tokens (ratio) | Seconds (ratio) |", "|---|---|---|---|---|---|"]
        for a, b in [p for p in (("A", "B"), ("B", "C"), ("C", "D"), ("A", "D"), ("B", "D"), ("B", "F"), ("F", "D")) if set(p) <= set(groups)]:
            d = lambda k: interval([st.mean(r[k] for r in by[b][x]) - st.mean(r[k] for r in by[a][x]) for x in sorted(common)])
            import math
            q = lambda k: [math.exp(v) for v in interval([math.log(st.mean(r[k] for r in by[b][x]) / st.mean(r[k] for r in by[a][x])) for x in sorted(common)])]
            z, f, p, t, s = d("part"), d("fixed"), d("proven"), q("tokens"), q("seconds")
            T[f"{a}->{b}"] = {"bugs": z, "fixed": f, "proven": p, "tokens": t, "seconds": s}
            out.append(f"| {a} → {b} | {z[0]:+.0%} ({z[1]:+.0%} to {z[2]:+.0%}) | {f[0]:+.0%} ({f[1]:+.0%} to {f[2]:+.0%}) | {p[0]:+.0%} ({p[1]:+.0%} to {p[2]:+.0%}) | "
                       f"{t[0]:.2f} ({t[1]:.2f} to {t[2]:.2f}) | {s[0]:.2f} ({s[1]:.2f} to {s[2]:.2f}) |")
        out += ["", "| Bug | Unit | " + " | ".join(groups) + " |", "|---|---|" + "---|" * len(groups)]
        for b in sorted({r["bug"] for r in R}, key=lambda b: list(BUGS).index(b) if b in BUGS else 0):
            cell = lambda g: " ".join("proven" if r["proven"] else "passes" if r["fixed"] else f"{round(r['part'] * r['bugs'])} of {r['bugs']}" if r["bugs"] > 1 else "✗" for r in by[g].get(b, [])) or "–"
            out.append(f"| {b.replace('+', ', ')} | {BUGS[b]['unit'] if b in BUGS else ''} | " + " | ".join(cell(g) for g in groups) + " |")
        out.append("")
        js["tables"][f"{model}/{names}"] = T
    out += others(js)
    (cpu.HERE / "results").mkdir(exist_ok=True)
    (cpu.HERE / "results" / "summary.md").write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    (cpu.HERE / "results" / "summary.json").write_text(json.dumps(js, indent=1), encoding="utf-8", newline="\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
