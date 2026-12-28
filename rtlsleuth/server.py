"""MCP server (JSON-RPC over stdio, no third-party package) around one debugging session.
RTLDEBUG_SESSION = {"bug": ..., "group": ..., "id": ..., "model": ...} chooses the session; the agent cannot change it."""
import json
import os
import sys
from pathlib import Path

from session import TOOLS, Session

STR, INT = {"type": "string"}, {"type": "integer"}
WHY = {"reason": {"type": "string", "description": "one or two sentences: what you expect to learn or why you do this (shown to the user)"}}
SPEC = {
    "case": ("The failing test: first difference between the CPU and the reference model, and the program.", {}, []),
    "why": ("Back-trace on the waveform of the reduced program: which source line gave this signal its value in this cycle, which conditions selected that "
            "line, and which values it used; then the same for those values, depth steps back in time. Without arguments it starts at the wrong value.",
            {"signal": STR, "cycle": INT, "depth": INT}, []),
    "values": ("Waveform values of some signals over a range of clock cycles (at most 40).",
               {"signals": {"type": "array", "items": STR}, "start": INT, "end": INT}, ["signals", "start", "end"]),
    "search": ("Search picorv32.v with a regular expression; returns line numbers.", {"pattern": STR}, ["pattern"]),
    "read": ("Read lines start to end of picorv32.v (at most 150).", {"start": INT, "end": INT}, ["start", "end"]),
    "edit": ("Replace text in picorv32.v. old must match exactly (tabs included) and be unique, or give the line number.",
             {"old": STR, "new": STR, "line": INT}, ["old", "new"]),
    "test": ("Compile the current source and run the failing program and 20 other random programs. Limited number of runs.", {}, []),
    "finish": ("End the session: line number and cause of the bug.", {"line": INT, "cause": STR}, ["line", "cause"]),
}


def main():
    cfg = json.loads(os.environ["RTLDEBUG_SESSION"])
    global Session, TOOLS
    if cfg.get("kind") == "cirfix":
        import cirfix_agent
        Session, TOOLS = cirfix_agent.Session, {"B": cirfix_agent.TOOLS}
        for n in ("search", "read"):
            SPEC[n][1]["file"] = STR
            SPEC[n] = (SPEC[n][0].replace("picorv32.v", "the source files (default: the file with the bug)"), *SPEC[n][1:])
        SPEC["edit"] = (SPEC["edit"][0].replace("picorv32.v", "the file with the bug"), *SPEC["edit"][1:])
        SPEC["test"] = ("Compile the current source and run the testbench. Limited number of runs.", {}, [])
        SPEC["case"] = ("The failing testbench: files and first wrong outputs.", {}, [])
    more = {}
    if cfg.get("kind") == "design":                       # a design file from debug.py
        import session
        import target_session
        more = {"source": cfg["source"]}
        session.SESSIONS = target_session.SESSIONS = Path(cfg["folder"])
        cfg |= {"bug": "design", "group": "D", "target": cfg["design"], "kind": "experiment" if cfg["design"] == "cpu" else "target", "names": "original"}
        if cfg["design"] == "custom":
            import custom
            custom.load(cfg["folder"])
    if cfg.get("kind") == "target":
        import importlib

        import target_session
        t = importlib.import_module(cfg["target"])
        Session, TOOLS, cfg["names"] = getattr(t, "Session", target_session.Session), target_session.TOOLS, cfg["target"]
        for n in ("search", "read", "edit", "test"):
            SPEC[n] = (SPEC[n][0].replace("picorv32.v", t.FILE), *SPEC[n][1:])
        SPEC["test"] = ("Compile the current source and run 60 random tests; shows the next failing one. Limited number of runs.", {}, [])
        SPEC["case"] = ("The specification and the current failing test: first difference to the reference model.", {}, [])
        SPEC["why"] = ("Back-trace on the waveform of the current failing test: which source line gave this signal its value in this cycle, which conditions selected "
                       "that line, and which values it used; then the same for those values, depth steps back in time. Signals can be hierarchical and can have a "
                       "bit range, e.g. a.b.acc[47:24]. Without arguments it starts at the wrong value.", *SPEC["why"][1:])
        if cfg["target"] == "custom":
            for n in ("search", "read"):
                SPEC[n] = (SPEC[n][0] + " With file: the same in a testbench or data file.", SPEC[n][1] | {"file": STR}, SPEC[n][2])
            SPEC["test"] = ("Compile the current source and run the testbench (all seeds); shows the next failure. Limited number of runs.", {}, [])
            SPEC["case"] = ("The files, the specification if there is one, and the current failure of the testbench.", {}, [])
            SPEC["why"] = (SPEC["why"][0].replace("Without arguments it starts at the wrong value.", "Name the signal that has the wrong value; without a name it starts at an output of the design."), *SPEC["why"][1:])
    if "kind" not in cfg and cfg.get("names", "hidden") == "hidden":
        for n in ("search", "read", "edit"):
            SPEC[n] = (SPEC[n][0].replace("picorv32.v", "cpu.v"), *SPEC[n][1:])
    s = None                              # made at the first call: preparing a case takes longer than a client waits for a server to start
    tools = [{"name": n, "description": SPEC[n][0], "inputSchema": {"type": "object", "properties": SPEC[n][1] | WHY, "required": SPEC[n][2] + ["reason"]}}
             for n in TOOLS[cfg["group"]]]
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        i, method, p = m.get("id"), m.get("method"), m.get("params") or {}
        if i is None:
            continue
        if method == "initialize":
            r = {"protocolVersion": p.get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}}, "serverInfo": {"name": "rtl-debug", "version": "1.0"}}
        elif method == "tools/list":
            r = {"tools": tools}
        elif method == "tools/call":
            s = s or Session(cfg["bug"], cfg["group"], cfg["id"], cfg.get("model", ""), cfg.get("names", "hidden"), **more)
            out = s.call(p.get("name"), p.get("arguments") or {})
            r = {"content": [{"type": "text", "text": out}], "isError": out.startswith("error")}
        elif method == "ping":
            r = {}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": i, "error": {"code": -32601, "message": method}}), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": i, "result": r}), flush=True)


if __name__ == "__main__":
    main()
