"""The demo platform: plant bugs in a chip design, start the agent, and watch it find and fix them.

  python app.py            then open http://127.0.0.1:8765
Recorded sessions can be replayed without anything else. "Run the agent" needs Icarus Verilog, yowasp-yosys and the Claude Code CLI.
"""
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cpu
import make_replay
import npu
import run
import session
import target_agent
import target_session
from bugs import BUGS

LIVE = {"running": False, "id": None, "error": None, "dir": None}
LOCK = threading.Lock()
MOST = 4                                       # bugs at once


def options():
    pick = lambda b: {"id": b["id"], "unit": b["unit"], "cause": b["cause"]}
    return {"cpu": [pick(b) for b in BUGS.values()], "npu": [pick(b) for b in npu.BUGS], "gpu": []}


def start(design, bugs):
    """Check the request, then run one session in the background. Its log file is what the page shows."""
    known = {b["id"] for b in options().get(design, [])}
    if design not in ("cpu", "gpu", "npu") or not set(bugs) <= known or len(bugs) > MOST or not bugs and design != "gpu":
        return f"choose 1 to {MOST} bugs of the list"
    with LOCK:
        if LIVE["running"]:
            return "a session is already running"
        rep, bug = int(time.time()), "+".join(dict.fromkeys(bugs))
        if design == "cpu":
            sid, folder = f"{run.short_name(bug)}_D_haiku_{rep}_original", session.SESSIONS
            job = lambda: run.one(bug, "D", rep, "haiku", "original")
        else:
            name = "original" if design == "gpu" else "live"
            sid, folder = f"{design}_{name}_D_haiku_{rep}", target_session.SESSIONS
            job = lambda: target_agent.one(design, name, bug or "original", "D", rep, "haiku")
        LIVE.update(running=True, id=sid, error=None, dir=folder)

    def work():
        try:
            if design == "gpu":
                import gpu
                gpu.fetch()
            job()
        except BaseException as e:             # also SystemExit of a missing tool: show it on the page
            LIVE["error"] = str(e)[:300] or type(e).__name__
        LIVE["running"] = False
    threading.Thread(target=work, daemon=True).start()
    return None


def current():
    s = None
    if LIVE["id"]:
        try:
            s = json.loads((LIVE["dir"] / f"{LIVE['id']}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):          # not there yet, or being written at this moment
            pass
    return {"running": LIVE["running"], "id": LIVE["id"], "error": LIVE["error"], "session": s}


class Handler(BaseHTTPRequestHandler):
    page = b""
    protocol_version = "HTTP/1.1"             # one connection for all requests of the page
    timeout = 60

    def send(self, body, kind="application/json", code=200):
        body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            self.send(self.page, "text/html")
        elif self.path == "/api/options":
            self.send(options())
        elif self.path == "/api/live":
            self.send(current())
        else:
            self.send({"error": "not found"}, code=404)

    def do_POST(self):
        # only this page may start runs: another web site cannot send this content type without being asked first
        if self.path != "/api/run" or self.headers.get("Content-Type") != "application/json":
            return self.send({"error": "not found"}, code=404)
        try:
            q = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 10000)))
            error = start(q.get("design"), [str(b) for b in q.get("bugs", [])])
        except (ValueError, AttributeError, TypeError):
            error = "bad request"
        self.send({"error": error}, code=400 if error else 200)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    Handler.page = make_replay.page(make_replay.recorded(), live=True).encode("utf-8")
    print(f"http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
