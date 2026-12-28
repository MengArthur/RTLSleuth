"""The debugging session for any target module (gpu.py, npu.py): same tools as session.py, but the design, the tests and the reference model
come from the target.

Groups: B = source, failing test, test feedback.  D = B + shortened failing test, back-trace, waveform values, skill.
gpu: the published tiny-gpu, nothing injected; how many bugs it has is unknown.   npu: three injected bugs at once ("a+b+c").
"""
import difflib
import importlib
import json
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cpu
import shrink
import trace
import yosys
from npu import minimise

SESSIONS = cpu.HERE / "sessions_targets"
TOOLS = {"B": ["case", "search", "read", "edit", "test", "finish"], "D": ["case", "why", "values", "search", "read", "edit", "test", "finish"]}
REGRESSION, MAX_TESTS, MAX_CALLS = range(2000, 2060), 20, 150
FORBIDDEN = re.compile(r"\$(?!(?:signed|unsigned|clog2|bits|size|left|right|high|low|countones|onehot0?)\b)\w+|`include|\binitial\b|\bforce\b", re.I)


def check_all(t, vvp, seeds, tests=None):
    """Results of many tests; several per simulation if the target can do that."""
    seeds = list(seeds)
    tests = tests or [t.generate(s) for s in seeds]
    n = getattr(t, "BATCH", 1)
    run = (lambda k: t.check_many(vvp, tests[k:k + n], seeds[k:k + n])) if n > 1 else (lambda k: [t.check(vvp, tests[k], seeds[k])])
    with ThreadPoolExecutor(shrink.WORKERS) as ex:
        return [r for part in ex.map(run, range(0, len(seeds), n)) for r in part]


class Session:
    def __init__(self, bug, group, sid, model="", target="gpu", source=None):
        self.t, self.group = importlib.import_module(target), group
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.start = self.text = Path(source).read_text(encoding="utf-8") if source else self.t.inject(*bug.split("+")) if bug != "original" else self.t.original()
        self.t0, self.tests, self.passed, self.tr, self.warned = time.time(), 0, None, None, False
        self.log = {"id": sid, "bug": bug, "target": target, "group": group, "model": model, "finish": None, "patch": "", "steps": [], "progress": []}
        if source:
            self.log["design"] = target
        self.c = self.find(self.build())
        self.save()

    def save(self):
        SESSIONS.mkdir(exist_ok=True)
        f = self.t.FILE
        self.log["patch"] = "".join(difflib.unified_diff(self.start.splitlines(True), self.text.splitlines(True), f"a/{f}", f"b/{f}", n=2))
        (SESSIONS / f"{self.log['id']}.json").write_text(json.dumps(self.log, indent=1), encoding="utf-8", newline="\n")

    def build(self):
        return self.t.build(self.text, self.dir.name)

    def find(self, vvp):
        """Run the regression; the first failing test becomes the current case (shortened for group D). None if all pass."""
        tests = [self.t.generate(s) for s in REGRESSION]
        res = check_all(self.t, vvp, REGRESSION, tests)
        bad = [i for i, r in enumerate(res) if r]
        self.log["progress"].append([round(time.time() - self.t0), len(bad)])
        if not bad:
            return None
        k = bad[0]
        c = {"seed": REGRESSION[k], "test": tests[k], "diff": res[k], "fails": len(bad), "size": self.t.size(tests[k])}
        if self.group == "D":
            c["test"], c["diff"], c["sims"] = minimise(self.t, vvp, c["test"], c["seed"], 300)
            c["short"] = self.t.size(c["test"])
            self.log.setdefault("shrunk", []).append([c["size"], c["short"], c["sims"]])
        return c

    def call(self, tool, a):
        a = dict(a)
        say = str(a.pop("reason", ""))
        if self.log["finish"]:
            return "The session is finished."
        if tool not in TOOLS[self.group] or len(self.log["steps"]) >= MAX_CALLS and tool != "finish":
            return "error: no such tool or no calls left; call finish"
        ok = True
        try:
            out = getattr(self, "t_" + tool)(**a)
        except Exception as e:                        # an error is information for the agent, not a crash
            ok, out = False, f"error: {type(e).__name__}: {str(e)[:500]}"
        self.log["steps"].append({"t": round(time.time() - self.t0, 1), "tool": tool, "args": a, "say": say, "result": out, "ok": ok})
        self.save()
        return out

    # ------------------------------------------------------------------ tools
    def t_case(self):
        c = self.c
        if not c:
            return "All tests pass."
        d = c["diff"]
        more = "".join(f", {k} {d[k]}" for k in ("thread", "job", "row", "column") if d.get(k) is not None)
        return "\n".join([self.t.SPEC, "", f"The design ({self.t.FILE}, {len(self.text.splitlines())} lines) can have several independent bugs; this test shows one of them. "
                          "The testbench and the reference model are correct.", f"{c['fails']} of {len(REGRESSION)} random tests fail at the moment.",
                          f"First difference, in clock cycle {d['cycle']}: {d['field']}{more}: wanted {d['want']}, got {d['got']}" + (f"   ({d['insn']})" if d.get("insn") else ""),
                          "", *self.t.describe(c["test"])])

    def t_search(self, pattern):
        r = re.compile(pattern)
        hit = [f"{i}: {l.strip()[:150]}" for i, l in enumerate(self.text.splitlines(), 1) if r.search(l)]
        return "\n".join(hit[:40]) + (f"\n... {len(hit) - 40} more" if len(hit) > 40 else "") if hit else "no match"

    def t_read(self, start, end=None):
        a = max(1, int(start))
        return "\n".join(f"{i}: {l}" for i, l in enumerate(self.text.splitlines(), 1) if a <= i <= min(int(end or a + 60), a + 199))

    def t_edit(self, old, new, line=None):
        if FORBIDDEN.search(re.sub(r"//[^\n]*|/\*.*?\*/", "", new, flags=re.S)):
            return "error: system tasks and initial blocks are not allowed"
        n = self.text.count(old)
        if not n or n > 1 and not line:
            return f"error: old text appears {n} times" + ("; give the line number" if n else " (it must match exactly)")
        at = min((m.start() for m in re.finditer(re.escape(old), self.text)), key=lambda p: abs(self.text.count("\n", 0, p) + 1 - int(line or 0)))
        self.text, self.passed, self.tr = self.text[:at] + new + self.text[at + len(old):], None, None
        k = self.text.count("\n", 0, at) + 1
        return "edited:\n" + self.t_read(k - 2, k + new.count("\n") + 2)

    def t_test(self):
        if self.tests >= MAX_TESTS:
            return "error: no test runs left"
        self.tests += 1
        self.passed, left = False, f"\n({MAX_TESTS - self.tests} test runs left)"
        try:
            v = self.build()
        except cpu.CompileError as e:
            return f"does not compile:\n{e}{left}"
        before = self.c["fails"] if self.c else 0
        self.c, self.tr = self.find(v), None
        if not self.c:
            self.passed = True
            return f"all {len(REGRESSION)} random tests pass"
        return f"{self.c['fails']} of {len(REGRESSION)} random tests still fail (before: {before}). Next failure:\n" + self.t_case().split("\n", 4)[-1] + left

    def tracer(self):
        if self.tr is None:
            v, w = self.build(), Path(self.dir.name, "w.vcd")
            self.now = self.t.check(v, self.c["test"], self.c["seed"], vcd=str(w))
            self.tr = trace.Trace(yosys.design(Path(self.dir.name, self.t.FILE), self.t.TOP), w, self.text, split=True)
        return self.tr

    def t_why(self, signal=None, cycle=None, depth=4):
        T = self.tracer()
        d = self.now or self.c["diff"]
        name, lo, hi, cyc = self.t.START[d["field"]](d)
        if signal:
            m = re.fullmatch(r"(.+?)(?:\[(\d+)(?::(\d+))?\])?", signal.strip())
            name = signal.strip()
            rng = None
            if name not in T.nets and m[1] in T.nets or name not in T.nets and m[2]:
                name, rng = m[1], (int(m[3] or m[2]), int(m[2]))
            name, near = self.resolve(name, T.nets)
            if not name:
                return f"error: no signal {signal}. Similar: {near}"
            lo, hi = rng or (0, len(T.nets[name]) - 1)
        head = "" if self.now else "(this test passes with the current source; the trace shows the passing run)\n"
        steps = T.back((name, lo, hi), int(cycle or cyc), min(int(depth), 10))
        return head + "\n".join("  " * s["depth"] + T.text(s).replace("\n", "\n" + "  " * s["depth"]) for s in steps)[:9000]

    @staticmethod
    def resolve(name, known):
        """(full signal name, "") or ("", similar names)"""
        if name in known:
            return name, ""
        near = [n for n in known if n.endswith("." + name)] or [n for n in known if n.split(".")[-1] == name.split(".")[-1]]
        if len(near) == 1:
            return near[0], ""
        return "", ", ".join(sorted(near or difflib.get_close_matches(name, known, 8), key=len)[:12])

    def t_values(self, signals, start, end):
        T = self.tracer()
        a, b = int(start), min(int(end), int(start) + 39)
        full = [self.resolve(s, T.wave) for s in signals]
        missing = [f"no signal {s}. Similar: {near}" for s, (n, near) in zip(signals, full) if not n]
        full = [n for n, _ in full if n]
        rows = [["cycle", *full]] + [[str(k)] + [trace.show(T.value(s, k)) for s in full] for k in range(a, b + 1)]
        w = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        return "\n".join(missing + ["  ".join(x.rjust(n) for x, n in zip(r, w)) for r in rows] * bool(full))

    def t_finish(self, line, cause):
        if not self.passed and not self.warned and self.tests < MAX_TESTS:
            self.warned = True
            return "The current source has not passed all tests. Go on, or call finish again to give up."
        self.log["finish"] = {"file": self.t.FILE, "line": int(line), "cause": cause, "tests": self.tests, "passed": self.passed}
        return "finished"
