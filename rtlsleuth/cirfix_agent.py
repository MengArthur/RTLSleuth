"""The same agent loop on the public CirFix benchmark (32 bugs, 11 designs): source, failing testbench, edit, test. No back-trace here.

  python cirfix_agent.py --parallel 3 --repeats 1 --model haiku
A repair counts when the benchmark's testbench passes AND Yosys proves the module equal to the correct design. The I2C slave cannot be
synthesised; it is simulated a second time with another slave address instead.
"""
import argparse
import difflib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import cirfix
import cpu
import run

SESSIONS = cpu.HERE / "sessions_cirfix"
MAX_TESTS, MAX_CALLS = 8, 60
TOOLS = ["case", "search", "read", "edit", "test", "finish"]
FORBIDDEN = re.compile(r"\$(?!signed|unsigned|clog2|random)\w+|`include|\bforce\b", re.I)
PROMPT = """You are a hardware verification engineer. A Verilog module has a bug: its testbench gives wrong outputs. Find the root cause, fix it in the
source, and finish. You only have the tools of the rtl-debug server. Start with `case`. Give a short reason with every call. Make the smallest edit
that corrects the cause; do not fit the code to the testbench. Decide everything yourself and always end with `finish`."""


class Session:
    def __init__(self, bug, group, sid, model="", names=""):
        self.case, c = bug, cirfix.CASES[bug]
        self.file, self.files = c["changed"], ["tb.v", *c["files"]]
        self.start = self.text = cirfix.text(bug)
        self.t0, self.tests, self.passed, self.warned = time.time(), 0, None, False
        self.log = {"id": sid, "bug": bug, "group": group, "model": model, "finish": None, "patch": "", "steps": []}
        self.save()

    def save(self):
        SESSIONS.mkdir(exist_ok=True)
        self.log["patch"] = "".join(difflib.unified_diff(self.start.splitlines(True), self.text.splitlines(True), f"a/{self.file}", f"b/{self.file}", n=2))
        self.log["final"] = self.text
        (SESSIONS / f"{self.log['id']}.json").write_text(json.dumps(self.log, indent=1), encoding="utf-8", newline="\n")

    def call(self, tool, a):
        a = dict(a)
        say = str(a.pop("reason", ""))
        if tool not in TOOLS or len(self.log["steps"]) >= MAX_CALLS and tool != "finish":
            return "error: no such tool or no calls left; call finish"
        ok = True
        try:
            out = getattr(self, "t_" + tool)(**a)
        except Exception as e:
            ok, out = False, f"error: {type(e).__name__}: {str(e)[:300]}"
        self.log["steps"].append({"t": round(time.time() - self.t0, 1), "tool": tool, "args": a, "say": say, "result": out, "ok": ok})
        self.save()
        return out

    def source(self, file):
        return self.text if file == self.file else cirfix.text(self.case, file) if file in self.files else None

    def t_case(self):
        r = cirfix.run(self.case, self.text)
        return (f"File with the bug: {self.file} ({len(self.text.splitlines())} lines). Other files, read only: {', '.join(f for f in self.files if f != self.file)}\n"
                f"Testbench: tb.v. First differences between the outputs and the correct design ({r['end']}):\n{r['log']}")

    def t_search(self, pattern, file=None):
        r = re.compile(pattern)
        hit = [f"{f}:{i}: {l.strip()[:140]}" for f in ([file] if file else self.files) for i, l in enumerate((self.source(f) or "").splitlines(), 1) if r.search(l)]
        return "\n".join(hit[:40]) or "no match"

    def t_read(self, start, end=None, file=None):
        s = self.source(file or self.file)
        if s is None:
            return f"error: files are {', '.join(self.files)}"
        a = max(1, int(start))
        return "\n".join(f"{i}: {l}" for i, l in enumerate(s.splitlines(), 1) if a <= i <= min(int(end or a + 60), a + 199))

    def t_edit(self, old, new, line=None):
        if FORBIDDEN.search(new):
            return "error: system tasks are not allowed in the repair"
        n = self.text.count(old)
        if not n or n > 1 and not line:
            return f"error: old text appears {n} times" + ("; give the line number" if n else " (it must match exactly)")
        at = min((m.start() for m in re.finditer(re.escape(old), self.text)), key=lambda p: abs(self.text.count("\n", 0, p) + 1 - int(line or 0)))
        self.text, self.passed = self.text[:at] + new + self.text[at + len(old):], None
        k = self.text.count("\n", 0, at) + 1
        return "edited:\n" + self.t_read(k - 2, k + new.count("\n") + 2)

    def t_test(self):
        if self.tests >= MAX_TESTS:
            return "error: no test runs left"
        self.tests += 1
        r = cirfix.run(self.case, self.text)
        self.passed = r["passed"]
        return "the testbench passes" if r["passed"] else f"fails ({r['end']}):\n{r['log']}\n({MAX_TESTS - self.tests} test runs left)"

    def t_finish(self, line, cause):
        if not self.passed and not self.warned and self.tests < MAX_TESTS:
            self.warned = True
            return "The current source has not passed the testbench. Run test first, or call finish again to give up."
        self.log["finish"] = {"file": self.file, "line": int(line), "cause": cause, "tests": self.tests, "passed": self.passed}
        return "finished"


def grade(log):
    r = cirfix.run(log["bug"], log["final"])
    p = cirfix.prove(log["bug"], log["final"]) if r["passed"] else None
    return {"compiled": r["compiled"], "testbench": r["passed"], "proof": p, "repaired": bool(r["passed"] and p and p["proven"] is not False),
            "line_error": abs(log["finish"]["line"] - cirfix.CASES[log["bug"]]["line"]) if log["finish"] else None}


def one(bug, rep, model):
    sid = f"{bug}_{model}_{rep}"
    f = SESSIONS / f"{sid}.json"
    if f.exists() and json.loads(f.read_text(encoding="utf-8")).get("grade"):
        return None
    log = run.agent({"kind": "cirfix", "bug": bug, "group": "B", "id": sid, "model": model}, PROMPT, TOOLS, f, model)
    log["grade"] = grade(log)
    f.write_text(json.dumps(log, indent=1), encoding="utf-8", newline="\n")
    g = log["grade"]
    return f"{sid:46s} testbench {g['testbench']!s:5s} proof {(g['proof'] or {}).get('proven')!s:5s} repaired {g['repaired']!s:5s} calls {len(log['steps']):2d} {log['usage']['seconds']:4d}s ${log['usage']['cost_usd'] or 0:.3f}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", nargs="*", default=list(cirfix.CASES))
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--model", default="haiku")
    a = ap.parse_args()
    run.all_of([(one, c, r, a.model) for r in range(1, a.repeats + 1) for c in a.cases], a.parallel)
