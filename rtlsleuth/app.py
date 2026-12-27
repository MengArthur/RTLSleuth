"""The web platform: load a design, run its regression, and watch the agent find and fix what is wrong.

  python app.py            then open http://127.0.0.1:8765
Recorded sessions can be replayed without anything else. A new run needs Icarus Verilog, yowasp-yosys and the Claude Code CLI.
"""
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cpu
import debug
import make_replay

LIVE = {"running": False, "id": None, "message": "", "error": None}
LOCK = threading.Lock()
FILES = {"/api/patch": "patch.diff", "/api/fixed": "fixed.v", "/api/report": "report.md"}


def start(sample, design, text):
    """Start one run in the background. The page follows its session file."""
    if sample and sample not in debug.SAMPLES or not sample and (design not in ("cpu", "npu") or not text.strip()):
        return "choose a design, or a Verilog file"
    with LOCK:
        if LIVE["running"]:
            return "a run is already in progress"
        LIVE.update(running=True, id=f"{sample or 'my-' + design}_{int(time.time())}", message="Loading the design ...", error=None)

    def work():
        try:
            debug.debug(*(debug.sample(sample) if sample else (design, text)), LIVE["id"], say=lambda t: LIVE.update(message=t))
        except cpu.CompileError as e:
            LIVE["error"] = f"The design does not compile: {str(e)[:400]}"
        except BaseException as e:             # also SystemExit of a missing tool: show it on the page
            LIVE["error"] = str(e)[:400] or type(e).__name__
        LIVE["running"] = False
    threading.Thread(target=work, daemon=True).start()
    return None


def current():
    s, folder = None, debug.RUNS / str(LIVE["id"])
    if LIVE["id"]:
        try:
            s = json.loads((folder / f"{LIVE['id']}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):          # not there yet, or being written at this moment
            pass
    return LIVE | {"session": s, "files": not LIVE["running"] and (folder / "fixed.v").exists()}


class Handler(BaseHTTPRequestHandler):
    page = b""
    protocol_version = "HTTP/1.1"             # one connection for all requests of the page
    timeout = 60

    def send(self, body, kind="application/json", code=200, name=None):
        body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if name:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        f = debug.RUNS / str(LIVE["id"]) / FILES.get(self.path, "-")
        if self.path.split("?")[0] == "/":
            self.send(self.page, "text/html")
        elif self.path == "/api/options":
            self.send(debug.SAMPLES)
        elif self.path == "/api/live":
            self.send(current())
        elif self.path in FILES and LIVE["id"] and f.exists():
            self.send(f.read_bytes(), "text/plain", name=f"{LIVE['id']}_{f.name}")
        else:
            self.send({"error": "not found"}, code=404)

    def do_POST(self):
        # only this page may start runs: another web site cannot send this content type without being asked first
        size = int(self.headers.get("Content-Length", 0))
        if self.path != "/api/run" or self.headers.get("Content-Type") != "application/json" or size > 3_000_000:
            self.close_connection = True
            return self.send({"error": "not found or file too large"}, code=404)
        try:
            q = json.loads(self.rfile.read(size))
            error = start(q.get("sample"), q.get("design"), str(q.get("text") or ""))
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
