"""One debugging session: the tools the agent can call, and the log of what it did.

Groups (what the agent is given):
  A  source + failing 151-instruction program, one attempt, no simulation
  B  A + run the tests after every edit
  C  B + the failing program already shrunk to a few instructions
  D  C + back-trace (why), waveform values and the debugging skill
  F  D without the skill: the same tools, no written advice

A session has one injected bug ("lh-unsigned") or several at once ("lh-unsigned+rem-sign+..."). With several, the agent is not told
how many there are, and every test run that still fails gives it a new failing program.
"""
import difflib
import json
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cases
import cpu
import hide
import rv32
import shrink
import trace
import yosys
from bugs import inject

SESSIONS = cpu.HERE / "sessions"
TOOLS = {"A": ["case", "search", "read", "edit", "finish"], "B": ["case", "search", "read", "edit", "test", "finish"]}
TOOLS["C"] = TOOLS["B"]
TOOLS["D"] = TOOLS["F"] = ["case", "why", "values", "search", "read", "edit", "test", "finish"]
REGRESSION = range(2000, 2020)
MAX_TESTS, MAX_CALLS = 8, 60
MULTI = {"regression": range(2000, 2100), "tests": 20, "calls": 150}          # limits when there are several bugs
FORBIDDEN = re.compile(r"\$(?!signed|unsigned|clog2)\w+|`include|\binitial\b|\bforce\b|rvfi_|(PICORV32|COREX)_TESTBUG", re.I)


class Session:
    def __init__(self, bug, group, sid, model="", names="hidden", source=None):
        """source: a design file with unknown problems (debug.py) instead of an experiment with injected bugs"""
        bugs = bug.split("+")
        self.multi, self.group, self.hidden = len(bugs) > 1 or bool(source), group, names == "hidden"
        self.file = "cpu.v" if self.hidden else "picorv32.v"             # the real name would tell the agent which CPU it is
        self.max_tests, self.max_calls = (MULTI["tests"], MULTI["calls"]) if self.multi else (MAX_TESTS, MAX_CALLS)
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.rtl = Path(self.dir.name, "picorv32.v")
        text = Path(source).read_text(encoding="utf-8") if source else inject(*bugs)
        self.start = hide.hidden(text) if self.hidden else text      # the text the agent sees and edits
        self.text = self.start
        self.c = self.find(self.build())[0] if self.multi else cases.load(bug)
        self.t0 = time.time()
        self.tests, self.passed, self.edits, self.tr, self.warned = 0, None, 0, None, False
        d = self.c["diff"]
        short = self.c.get("short")
        self.log = {"id": sid, "bug": bug, "group": group, "names": names, "model": model, "finish": None, "patch": "", "steps": [],
                    "case": {"long_n": len(self.c["long"]), "short": rv32.listing(short) if short else [], "diff": d, "long_diff": self.c["long_diff"],
                             "shrink_seconds": self.c.get("shrink_seconds"), "shrink_sims": self.c.get("shrink_sims")}}
        if source:
            self.log["design"] = "cpu"
        self.save()

    def find(self, vvp):
        """Several bugs: run the regression, make a case from the first program that fails. Returns (case or None, number of failures)."""
        with ThreadPoolExecutor(shrink.WORKERS) as ex:
            progs = [rv32.generate(s) for s in MULTI["regression"]]
            res = list(ex.map(lambda a: cpu.check(vvp, *a[1], seed=a[0]), zip(MULTI["regression"], progs)))
        bad = [k for k, r in enumerate(res) if r]
        if not bad:
            return None, 0
        k = bad[0]
        seed, (prog, data), t = MULTI["regression"][k], progs[k], time.time()
        c = {"seed": seed, "long": prog, "data": data, "long_diff": res[k], "diff": res[k], "fails": len(bad)}
        if self.group in "CDF":
            c["short"], c["diff"], c["shrink_sims"] = shrink.shrink(vvp, prog, data, seed)
            c["shrink_seconds"] = round(time.time() - t, 1)
        return c, len(bad)

    def real(self):
        return hide.real(self.text) if self.hidden else self.text

    def shown(self, answer):
        return hide.words(answer) if self.hidden else answer

    def save(self):
        SESSIONS.mkdir(exist_ok=True)
        self.log["patch"] = "".join(difflib.unified_diff(self.start.splitlines(True), self.text.splitlines(True), f"a/{self.file}", f"b/{self.file}", n=2))
        self.log["rtl_changed"] = self.text != self.start
        (SESSIONS / f"{self.log['id']}.json").write_text(json.dumps(self.log, indent=1), encoding="utf-8", newline="\n")

    def call(self, tool, a):
        a = dict(a)
        say = str(a.pop("reason", ""))
        if self.log["finish"]:
            return "The session is finished."
        if tool not in TOOLS[self.group]:
            return f"error: no tool {tool}"
        if len(self.log["steps"]) >= self.max_calls and tool != "finish":
            return "error: no calls left, call finish now"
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
        short = self.group in "CDF"
        prog, d = (c["short"], c["diff"]) if short else (c["long"], c["long_diff"])
        want = rv32.run(prog, c["data"])
        lines = rv32.listing(prog)
        i = d["index"]
        t = [("A" if self.hidden else "PicoRV32, a") + " 32-bit RISC-V CPU (RV32IM, no interrupts, no compressed instructions), source file {FILE}, disagrees with the reference "
             "model on a test program. " + ("There can be several independent bugs in {FILE}; this program shows one of them. " if self.multi else
                                            "Exactly one place in {FILE} is wrong. ") + "The testbench and the reference model are correct.",
             f"{c['fails']} of {len(MULTI['regression'])} random programs fail at the moment." if self.multi else "",
             f"First difference: retired instruction number {i + 1}, reported in clock cycle {d['cycle']}",
             f"  instruction: {d['insn'].strip()}", f"  {d['field']}: wanted {d['want']}, got {d['got']}"]
        if d.get("executed"):
            t.append(f"  the CPU executed {d['executed']}")
        t += ["", f"Program ({len(prog)} instructions{', automatically reduced from ' + str(len(c['long'])) if short else ''}; all registers start at 0):"]
        t += [("> " if int(l.split(":")[0], 16) == d["pc"] else "  ") + l for l in lines]
        t += ["", "Correct results of the last instructions before the difference (pc: rd = value / store):"]
        for pc, rd, v, sa, sm, sd in want[max(0, i - 6):i + 1]:
            t.append(f"  {lines[pc >> 2]}" + (f"   x{rd} = {v:#x}" if rd else "") + (f"   mem[{sa:#x}] mask {sm:04b} = {sd:#x}" if sm else ""))
        return "\n".join(t).replace("{FILE}", self.file)

    def t_search(self, pattern):
        r = re.compile(pattern)
        hit = [f"{i + 1}: {l.strip()[:150]}" for i, l in enumerate(self.text.splitlines()) if r.search(l)]
        return "\n".join(hit[:40]) + (f"\n... {len(hit) - 40} more" if len(hit) > 40 else "") if hit else "no match"

    def t_read(self, start, end=None):
        start = max(1, int(start))
        end = min(int(end or start + 40), start + 149)
        return "\n".join(f"{i}: {l}" for i, l in enumerate(self.text.splitlines(), 1) if start <= i <= end)

    def t_edit(self, old, new, line=None):
        if self.group == "A" and self.edits and not self.multi:
            return "error: only one edit is allowed"
        if FORBIDDEN.search(new) or FORBIDDEN.search(old):
            return "error: system tasks, initial blocks and the rvfi_ report logic must not be changed"
        n = self.text.count(old)
        if not n:
            return "error: old text not found (it must match exactly, including tabs)"
        if n > 1 and not line:
            return f"error: old text appears {n} times; add more context or give line"
        at = self.text.index(old)
        if n > 1:
            ls = [m.start() for m in re.finditer(re.escape(old), self.text)]
            at = min(ls, key=lambda p: abs(self.text.count("\n", 0, p) + 1 - int(line)))
        self.text = self.text[:at] + new + self.text[at + len(old):]
        self.edits, self.passed, self.tr = self.edits + 1, None, None
        k = self.text.count("\n", 0, at) + 1
        return "edited:\n" + self.t_read(k - 2, k + new.count("\n") + 2)

    def build(self):
        self.rtl.write_text(self.real(), encoding="utf-8", newline="\n")
        return cpu.build(self.rtl, Path(self.dir.name, "cpu.vvp"))

    def t_test(self):
        if self.tests >= self.max_tests:
            return "error: no test runs left"
        self.tests += 1
        self.passed = False
        left = f"\n({self.max_tests - self.tests} test runs left)"
        try:
            v = self.build()
        except cpu.CompileError as e:
            return f"does not compile:\n{self.shown(str(e))}{left}"
        if self.multi:
            before = self.c["fails"]
            c, n = self.find(v)
            if c:
                self.c, self.tr = c, None
                return f"{n} of {len(MULTI['regression'])} random programs still fail (before: {before}). Next failure:\n{self.t_case()}{left}"
            self.passed = True
            return f"all {len(MULTI['regression'])} random programs pass"
        c = self.c
        for name, p in (("reduced", c["short"]), ("original", c["long"])):
            if name == "reduced" and self.group not in "CDF":
                continue
            r = cpu.check(v, p, c["data"], c["seed"])
            if r:
                return f"the {name} failing program still fails: {self._diff(r)}{left}"
        bad = shrink.first_failure(v, REGRESSION)
        if bad:
            return f"the failing program passes now, but random program {bad[0]} fails: {self._diff(bad[3])}{left}"
        self.passed = True
        return f"all pass: the failing program and {len(REGRESSION)} other random programs"

    @staticmethod
    def _diff(r):
        return f"{r['insn'].strip()} | {r['field']}: wanted {r['want']}, got {r['got']} (cycle {r['cycle']})" + (f"; executed {r['executed']}" if r.get("executed") else "")

    def tracer(self):
        if self.tr is None:
            v = self.build()
            w = Path(self.dir.name, "w.vcd")
            self.now = cpu.check(v, self.c["short"], self.c["data"], self.c["seed"], vcd=str(w))
            self.tr = trace.Trace(yosys.netlist(self.rtl, self.dir.name), w, self.real())
        return self.tr

    def known(self, signal):
        """The real name of a signal. An original name that the agent remembers does not exist in the text it sees."""
        return "?" + signal if self.hidden and signal.split(".")[-1] in hide.NAMES else hide.real(signal) if self.hidden else signal

    def t_why(self, signal=None, cycle=None, depth=4):
        T = self.tracer()
        signal = self.known(signal) if signal else signal
        d = self.now or self.c["diff"]
        signal, cycle = signal or trace.START[d["field"]], int(cycle or d["cycle"])
        if signal not in T.nets:
            near = [n for n in T.nets if n.endswith("." + signal)] or difflib.get_close_matches(signal, T.nets, 6)
            if len(near) != 1:
                return f"error: no signal {signal}. Similar: {self.shown(', '.join(near))}"
            signal = near[0]
        head = "" if self.now else "(the reduced program passes with the current source; this trace shows the passing run)\n"
        return head + self.shown("\n".join("  " * s["depth"] + T.text(s).replace("\n", "\n" + "  " * s["depth"]) for s in T.back(signal, cycle, min(int(depth), 10))))[:9000]

    def t_values(self, signals, start, end):
        T = self.tracer()
        a, b = int(start), min(int(end), int(start) + 39)
        rows = [["cycle", *signals]]
        signals = [self.known(s) for s in signals]
        for k in range(a, b + 1):
            rows.append([str(k)] + [trace.show(T.value(s, k)) if s in T.wave else "no such signal" for s in signals])
        w = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        return "\n".join("  ".join(x.rjust(n) for x, n in zip(r, w)) for r in rows)

    def t_finish(self, line, cause):
        if self.group != "A" and not self.passed and not self.warned and self.tests < self.max_tests:
            self.warned = True
            return "The current source has not passed the tests. Run test first, or call finish again to give up."
        self.log["finish"] = {"file": self.file, "line": int(line), "cause": cause, "tests": self.tests, "passed": self.passed}
        return "finished"
