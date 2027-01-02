"""Run the agent (Claude Code, headless, with only this project's MCP tools) on a grid of bugs, groups and repeats.

  python run.py --groups A B C D --repeats 2 --parallel 3 --model haiku
Finished sessions are skipped, so the same command continues after a stop. Every session is graded at the end: 300 random
programs the agent never saw, and an equivalence proof against the original CPU.
"""
import argparse
import json
import os
import signal
import random
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cases
import cpu
import hide
import rv32
import shrink
import yosys
from bugs import BUGS, FIRST, SECOND, inject
from session import SESSIONS, TOOLS

HIDDEN, MORE_HIDDEN = range(5000, 5300), range(10000, 11000)       # the second range only for fixes that are not proven


def _sets(ids, size=4, seed=11):
    """24 CPUs with 4 bugs each; every bug is used 4 times and never twice in one CPU."""
    g = random.Random(seed)
    while True:
        cols = [g.sample(ids, len(ids)) for _ in range(size)]
        rows = [tuple(c[i] for c in cols) for i in range(len(ids))]
        if all(len(set(r)) == size for r in rows):
            return ["+".join(r) for r in rows]


SETS, SETS2 = _sets(FIRST), _sets(SECOND, seed=12)
MORE = """You are a hardware verification engineer. A new RISC-V CPU fails many tests. It can have several independent bugs. Find and fix all of
them in the source. You only have the tools of the rtl-debug server. Start with `case`. Give a short reason with every call. Correct each cause with
the smallest edit; do not work around it. Fix one bug, run `test`, and go on with the next failure until everything passes, then call `finish`
(line and cause of the last bug you fixed). Decide everything yourself."""
PROMPT = """You are a hardware verification engineer. A RISC-V CPU has one bug. Find the root cause, fix it in the source, and finish.
You only have the tools of the rtl-debug server. Start with `case`. Give a short reason with every call. Make the smallest edit that
corrects the cause; do not work around it. Decide everything yourself and always end with `finish`."""
ONE = "\nYou can edit the source once and you cannot run any test, so be sure before you edit."


def claude():
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Claude-Data"
    home = Path.home() / ".local" / "bin" / "claude"
    c = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or (str(home) if home.exists() else None) or next(iter(sorted(map(str, base.glob("*/claude-code/*/*/claude.exe")), key=os.path.getmtime,
                                                                                   reverse=True)), None)
    return c or sys.exit("Claude Code not found: set CLAUDE_BIN")


def grade(log):
    """Judge the final source: hidden programs, proof, and distance between the reported and the real line."""
    g = {"compiled": False, "hidden": {"passed": 0, "total": len(HIDDEN)}, "proof": None}
    fin = log.get("finish")
    bugs = log["bug"].split("+")
    g["line_error"] = abs(fin["line"] - BUGS[bugs[0]]["line"]) if fin and len(bugs) == 1 else None
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        f = Path(d, "picorv32.v")
        hid = log.get("names") == "hidden"
        final = apply(hide.hidden(inject(*bugs)) if hid else inject(*bugs), log["patch"])
        gold = cpu.GOLDEN.read_text(encoding="utf-8")
        same = "".join(final.split()) == "".join((hide.hidden(gold) if hid else gold).split())
        f.write_text(hide.real(final) if hid else final, encoding="utf-8", newline="\n")
        try:
            v = cpu.build(f, Path(d, "cpu.vvp"))
        except cpu.CompileError:
            return g
        g["compiled"] = True
        g["same_text"] = same                          # the agent wrote exactly the original line: nothing left to simulate or prove
        if len(bugs) > 1:                              # which of the bugs are gone: each has its own short program
            cs = {b: cases.load(b) for b in bugs}
            g["bugs_fixed"] = [b for b in bugs if same or cpu.check(v, cs[b]["short"], cs[b]["data"], cs[b]["seed"]) is None]
        if same:
            return g | {"hidden": {"passed": len(HIDDEN), "total": len(HIDDEN), "run": 0}, "proof": {"proven": True, "points": 2980, "unproven": [], "how": "same text"}}
        test = lambda s: cpu.check(v, *rv32.generate(s), seed=s) is None
        with ThreadPoolExecutor(shrink.WORKERS) as ex:
            res = []
            for k in range(0, len(HIDDEN), 12):           # a broken CPU is recognised after a few programs
                res += ex.map(test, HIDDEN[k:k + 12])
                if res.count(False) > 3:
                    break
            g["hidden"] = {"passed": res.count(True), "total": len(HIDDEN), "run": len(res)}
            if all(res):
                g["proof"] = yosys.prove(cpu.GOLDEN, f, d)
                if not g["proof"]["proven"]:              # a different circuit is not a wrong one: test it harder
                    g["more"] = {"passed": sum(ex.map(test, MORE_HIDDEN)), "total": len(MORE_HIDDEN)}
    return g


def apply(text, patch):
    """Apply a unified diff made by session.py (own small version: no external program needed)."""
    if not patch:
        return text
    src, out, at = text.splitlines(True), [], 0
    for line in patch.splitlines(True)[2:]:
        if line.startswith("@@"):
            start = int(line.split()[1].split(",")[0][1:]) - 1
            out += src[at:start]
            at = start
        elif line[0] == " ":
            out.append(src[at])
            at += 1
        elif line[0] == "-":
            at += 1
        elif line[0] == "+":
            out.append(line[1:])
    return "".join(out + src[at:])


CHILD = {"process": None, "stop": False}


def stop():
    """End the running agent together with the programs it started; one that is about to start ends as well."""
    CHILD["stop"] = True
    cpu.halt()
    p = CHILD["process"]
    if p and p.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, stdin=subprocess.DEVNULL)
        else:
            os.killpg(p.pid, signal.SIGKILL)


def agent(cfg, prompt, tools, f, model, timeout=3000):
    """One headless Claude Code session with only our MCP tools. Returns its log (file f, written by the server) with the usage added."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")} | {"MCP_TIMEOUT": "120000", "MCP_TOOL_TIMEOUT": "900000"}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        mcp = {"mcpServers": {"rtl": {"command": sys.executable, "args": ["-X", "utf8", str(cpu.HERE / "server.py")], "env": {
            "RTLDEBUG_SESSION": json.dumps(cfg),
            **{k: os.environ[k] for k in ("PYTHONPATH", "RTLDEBUG_WORKERS") if k in os.environ}}}}}
        Path(d, "mcp.json").write_text(json.dumps(mcp))
        cmd = [claude(), "-p", "--mcp-config", str(Path(d, "mcp.json")), "--strict-mcp-config", "--tools", "",
               "--allowedTools", ",".join(f"mcp__rtl__{t}" for t in tools), "--model", model, "--output-format", "json", "--no-session-persistence"]
        t = time.time()
        try:
            # the prompt goes through stdin: as an argument, claude.cmd (npm on Windows) cuts it and everything after it at the first line end
            CHILD["process"] = p = subprocess.Popen(cmd, cwd=d, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=os.name != "nt")
            if CHILD["stop"]:
                stop()
            try:
                out, err = (x.decode("utf-8", "replace") for x in p.communicate(prompt.encode("utf-8"), timeout=timeout))
            except subprocess.TimeoutExpired:
                stop()
                p.communicate()
                raise
            finally:
                CHILD["process"] = None
            r = json.loads(out.strip().splitlines()[-1]) if out.strip() else {"error": err[-300:] or "the agent was stopped"}
        except FileNotFoundError:
            raise RuntimeError(f"Claude Code cannot be started: {cmd[0]} not found. Install it or set CLAUDE_BIN.") from None
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            r = {"error": type(e).__name__}
    if not f.exists() or r.get("is_error") or r.get("error") and r["error"] != "TimeoutExpired":
        if not CHILD["stop"]:
            f.unlink(missing_ok=True)                         # usage limit or start-up problem: not a result, run it again later
        raise RuntimeError(f"{cfg['id']}: {str(r.get('result') or r.get('error'))[:200]}")
    log = json.loads(f.read_text(encoding="utf-8"))
    u = r.get("usage", {})
    log["usage"] = {"os": os.name, "seconds": round(time.time() - t), "input_tokens": sum(u.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")),
                    "output_tokens": u.get("output_tokens"), "cost_usd": r.get("total_cost_usd"), "model": next(iter(r.get("modelUsage", {})), model)}
    return log


def short_name(bug):
    return bug if "+" not in bug else f"cpu{SETS.index(bug) + 1:02d}" if bug in SETS else f"new{SETS2.index(bug) + 1:02d}" if bug in SETS2 else "live"


def one(bug, group, rep, model, names, timeout=3000):
    sid = f"{short_name(bug)}_{group}_{model}_{rep}" + ("" if names == "hidden" else "_original")
    f = SESSIONS / f"{sid}.json"
    if f.exists() and json.loads(f.read_text(encoding="utf-8")).get("grade"):
        return None
    prompt = (MORE if "+" in bug else PROMPT) + (ONE if group == "A" else "")
    if group == "D":
        prompt += "\n\n" + (cpu.HERE / "skills" / "rtl-debug" / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[2]
    log = agent({"bug": bug, "group": group, "id": sid, "model": model, "names": names}, prompt, TOOLS[group], f, model, timeout)
    log["grade"] = grade(log)
    f.write_text(json.dumps(log, indent=1), encoding="utf-8", newline="\n")
    g = log["grade"]
    return (f"{sid:38s} hidden {g['hidden']['passed']:3d}/{g['hidden']['total']} proven {(g['proof'] or {}).get('proven', '-')!s:5s} line error {g['line_error']!s:5s} "
            f"bugs fixed {len(g.get('bugs_fixed', [])) if '+' in bug else '-'} calls {len(log['steps']):2d} {log['usage']['seconds']:4d}s ${log['usage']['cost_usd'] or 0:.3f}")


def all_of(todo, parallel):
    """Run (function, arguments...) jobs, print their result lines, stop after four errors."""
    with ThreadPoolExecutor(parallel) as ex:
        errors = 0
        for f in [ex.submit(*t) for t in todo]:
            try:
                m = f.result()
                if m:
                    print(m, flush=True)
            except Exception as e:
                errors += 1
                print("not counted:", str(e)[:300], flush=True)
                if errors >= 4:
                    ex.shutdown(cancel_futures=True, wait=False)
                    sys.exit("too many errors, stopped")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bugs", nargs="*", default=FIRST)
    ap.add_argument("--groups", nargs="*", default=["A", "B", "C", "D"])
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--first", type=int, default=1)
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--names", default="hidden", choices=["hidden", "original"], help="hidden = internal signals renamed n001, n002, ...")
    ap.add_argument("--sets", nargs="*", type=int, help="CPUs with several bugs at once: numbers 1 to 24, or no number for all")
    ap.add_argument("--sets2", nargs="*", type=int, help="the same with the second set of bugs: numbers 1 to 20, or no number for all")
    ap.add_argument("--regrade", action="store_true")
    a = ap.parse_args()
    if a.sets2 is not None:
        a.bugs = [SETS2[i - 1] for i in a.sets2 or range(1, len(SETS2) + 1)]
    if a.sets is not None:
        a.bugs = [SETS[i - 1] for i in a.sets or range(1, len(SETS) + 1)]
    if a.regrade:                                          # fixes graded before the harder test existed
        for f in sorted(SESSIONS.glob("*.json")):
            s = json.loads(f.read_text(encoding="utf-8"))
            p = (s.get("grade") or {}).get("proof")
            if p and not p["proven"] and "more" not in s["grade"]:
                s["grade"] = grade(s)
                f.write_text(json.dumps(s, indent=1), encoding="utf-8", newline="\n")
                print(s["id"], s["grade"]["hidden"], s["grade"].get("more"), flush=True)
        sys.exit()
    all_of([(one, b, g, r, a.model, a.names) for r in range(a.first, a.first + a.repeats) for b in a.bugs for g in a.groups], a.parallel)
