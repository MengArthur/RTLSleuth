"""The web platform: load a design, run its regression, and watch the agent find and fix what is wrong.

  python app.py            then open http://127.0.0.1:8765
  python app.py --demo     the same, but a file with a saved run in demo/ shows that run again, at its real pace and without calling an LLM
Recorded sessions can be replayed without anything else. A new run needs Icarus Verilog, yowasp-yosys and the Claude Code CLI.
"""
import argparse
import hashlib
import io
import json
import os
import re
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import cpu
import custom
import debug
import make_replay
import run

LIVE = {"running": False, "id": None, "file": "", "design": None, "said": [], "error": None, "demo": False, "stopped": False, "note": ""}
RUN = {"start": 0.0, "folder": None}
DEMO = {}                                      # hash of a design file -> folder with its saved run (only with --demo)
DESIGNS = {"cpu": ("RISC-V CPU (PicoRV32)", "picorv32"), "npu": ("8x8 int8 NPU", "npu"), "gpu": ("GPU (tiny-gpu)", "gpu")}      # name, top module
EXAMPLES = {"fifo": "FIFO with its testbench (your own design works like this)", "cpu-a": "RISC-V CPU, revision A", "cpu-b": "RISC-V CPU, revision B", "npu-a": "NPU, revision A", "gpu": "tiny-gpu, as published on GitHub"}
LOCK = threading.Lock()
FILES = {"/api/patch": "patch.diff", "/api/report": "report.md"}


def detect(text):
    """Which built-in design a file is a version of, by its top module."""
    return next((k for k, (_, top) in DESIGNS.items() if re.search(rf"^\s*module\s+{top}\b", custom.plain(text), re.M)), None)


def look(files):
    """What was uploaded and what is missing: {"files", "kind", "ready", "message"}. The page shows this after every change."""
    r = {"files": [], "kind": None, "ready": False, "message": ""}
    try:
        found = custom.inspect(files)
        r["files"] = [{"name": f["own"], "role": f["role"], "lines": f["text"].count("\n") + 1} for f in found]
        have = {f["role"] for f in found}
        kind = detect("\n".join(f["text"] for f in found if f["role"] == "design"))
        if kind and not have & {"testbench", "expected", "both"}:
            return r | {"kind": kind, "ready": True, "message": f"Recognised as {DESIGNS[kind][0]}. Its reference model and random tests are built in, so no testbench is needed."}
        top, where, other = custom.structure(found)
        text = f"Design {top}, tested by {', '.join(where)}."
        if other:
            text += f" Not used: {', '.join(other)}, because it tests another module. Run it separately."
        if "expected" in have:
            text += " The output is compared with your file."
        return r | {"kind": "custom", "ready": True, "message": text}
    except custom.Problem as e:
        return r | {"message": str(e)}


def example(name):
    if name == "fifo":
        return [{"name": f.name, "text": f.read_text(encoding="utf-8")} for f in sorted((cpu.HERE / "examples" / "fifo").glob("*.v"))]
    return [{"name": {"gpu": "tiny_gpu.sv"}.get(name, name.replace("-", "_rev_") + ".v"), "text": debug.sample(name)[1]}]


def digest(files):
    return hashlib.sha256(json.dumps(sorted((f["name"], "\n".join(f["text"].split())) for f in files)).encode("utf-8")).hexdigest()


def start(files):
    """Start one run in the background. The page follows its session file."""
    seen = look(files)
    if not seen["ready"]:
        return seen["message"] or "Choose your files first."
    design, files = seen["kind"], custom.inspect(files)
    main = next(f["own"] for f in files if f["role"] in ("design", "both"))
    n = sum(f["role"] in ("design", "both") for f in files)
    title = main if n == 1 else f"{custom.structure(files)[0]} ({n} files)" if design == "custom" else f"{main} and {n - 1} more"
    with LOCK:
        if LIVE["running"]:
            return "A run is already in progress."
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(main).stem if n == 1 or design != "custom" else custom.structure(files)[0]).strip("-")[:40] or "design"
        run.CHILD["stop"] = False
        cpu.HALT.clear()
        LIVE["note"] = (re.findall(r"Not used: .*", seen["message"]) or [""])[0]
        saved = DEMO.get(digest(files))
        LIVE.update(running=True, id=f"{stem}_{int(time.time())}", file=title, design=design, said=[], error=None, demo=bool(saved), stopped=False)
        RUN.update(start=time.time(), folder=saved or debug.RUNS / LIVE["id"])
    if saved:
        return None                            # current() shows the saved run by the clock

    def say(t):
        if LIVE["stopped"]:
            raise RuntimeError("Stopped.")
        LIVE["said"].append([round(time.time() - RUN["start"], 1), t])

    def work():
        try:
            if design == "gpu":
                import gpu
                gpu.fetch()
            text = "\n".join(f["text"] for f in files if f["role"] == "design")
            RUN["folder"].mkdir(parents=True, exist_ok=True)
            (RUN["folder"] / "files.json").write_text(json.dumps(files), encoding="utf-8")
            debug.debug(design, text, LIVE["id"], say=say, files=files if design == "custom" else None, owner=files[0] if design != "custom" and n == 1 else None)
            (RUN["folder"] / "said.json").write_text(json.dumps(LIVE["said"], indent=1), encoding="utf-8", newline="\n")
        except cpu.CompileError as e:
            LIVE["error"] = f"The files do not compile. Icarus Verilog says:\n{str(e)[:1500]}"
        except BaseException as e:             # also SystemExit of a missing tool: show it on the page
            LIVE["error"] = "Stopped." if LIVE["stopped"] else str(e)[:600] if isinstance(e, (custom.Problem, RuntimeError, SystemExit)) else f"Something went wrong inside RTLSleuth ({type(e).__name__}: {str(e)[:300]})."
        LIVE["running"] = False
    threading.Thread(target=work, daemon=True).start()
    return None


def stop():
    if LIVE["running"]:
        LIVE["stopped"] = True
        if LIVE["demo"]:
            LIVE.update(running=False, error="Stopped.", demo=False, id=None)
        run.stop()


def session_file(folder):
    return next((f for f in folder.glob("*.json") if f.name not in ("said.json", "files.json", "project.json")), None)


def saved_run(folder, seconds):
    """What a live run would have shown after this many seconds: (messages, session or None, still running)."""
    said = json.loads((folder / "said.json").read_text(encoding="utf-8"))
    s = json.loads(session_file(folder).read_text(encoding="utf-8"))
    if seconds >= said[-1][0]:
        return said, s, False
    s["steps"] = [x for x in s["steps"] if said[1][0] + x["t"] <= seconds]
    for k in ("grade", "usage"):
        s.pop(k, None)
    s["progress"] = [x for x in s.get("progress", []) if said[1][0] + x[0] <= seconds]
    return [m for m in said if m[0] <= seconds], s | {"patch": "", "finish": None} if s["steps"] else None, True


def earlier():
    """Sessions of the runs made on this computer, newest first."""
    out = []
    for d in sorted(debug.RUNS.glob("*"), key=lambda d: d.stat().st_mtime, reverse=True)[:30]:
        try:
            s = json.loads((d / f"{d.name}.json").read_text(encoding="utf-8"))
            if s.get("grade") and d.name != LIVE["id"]:
                out.append(s | {"own": True})
        except (OSError, ValueError):
            pass
    return out


def current():
    s, folder, seconds = None, RUN["folder"], round(time.time() - RUN["start"], 1)
    if LIVE["demo"]:
        said, s, running = saved_run(folder, seconds)
        LIVE.update(said=said, running=running)
        s = s and s | {"id": LIVE["id"]}
    elif LIVE["id"]:
        try:
            s = json.loads((folder / f"{LIVE['id']}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):          # not there yet, or being written at this moment
            pass
    if s and s.get("finish") and LIVE["design"] != "custom" and re.fullmatch(r"\S+", LIVE["file"] or ""):
        s["finish"]["file"] = LIVE["file"]
    return LIVE | {"seconds": seconds, "session": s, "files": bool(folder) and not LIVE["running"] and not LIVE["error"] and (folder / "fixed.v").exists()}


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
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        """Only this computer: a web site that points its own name here is refused."""
        ok = self.headers.get("Host", "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")
        if not ok:
            self.close_connection = True
            self.send({"error": "not found"}, code=404)
        return ok

    def do_GET(self):
        if not self.local():
            return
        self.path, _, old = self.path.partition("?run=")                   # a file of an earlier run
        folder, name = RUN["folder"], LIVE["id"]
        if re.fullmatch(r"[\w-]+", old) and (debug.RUNS / old).is_dir():
            folder, name = debug.RUNS / old, old
        elif LIVE["running"]:
            name = None
        if self.path.split("?")[0] == "/":
            self.send(self.page, "text/html")
        elif self.path == "/api/options":
            self.send({"designs": [n for n, _ in DESIGNS.values()], "examples": EXAMPLES, "roles": custom.ROLES, "demo": bool(DEMO)})
        elif self.path.startswith("/api/example/") and self.path[13:] in EXAMPLES:
            self.send({"files": example(self.path[13:])})
        elif self.path == "/api/live":
            self.send(current())
        elif self.path == "/api/runs":
            self.send(earlier())
        elif self.path == "/api/files" and LIVE["id"] and (folder / "files.json").exists():
            self.send({"files": [{"name": f.get("own", f["name"]), "text": f["raw"], "enc": f.get("enc"), "role": f["role"]} for f in json.loads((folder / "files.json").read_text(encoding="utf-8"))]})
        elif self.path in ("/api/patch", "/api/report") and name and (f := folder / FILES[self.path]).exists():
            self.send(f.read_bytes(), "text/plain", name=f"{name}_{f.name}")
        elif self.path == "/api/fixed" and name and (folder / "fixed.v").exists():
            made = sorted((folder / "fixed").glob("*"))
            if len(made) > 1:
                z = io.BytesIO()
                with zipfile.ZipFile(z, "w") as out:
                    for f in made:
                        out.write(f, f.name)
                return self.send(z.getvalue(), "application/zip", name=f"{name}_fixed.zip")
            self.send((made[0] if made else folder / "fixed.v").read_bytes(), "text/plain", name=made[0].name if made else re.sub(r"_\d+$", "", name) + ".v")
        else:
            self.send({"error": "not found"}, code=404)

    def do_POST(self):
        if not self.local():
            return
        # only this page may start runs: another web site cannot send this content type without being asked first
        size = int(self.headers.get("Content-Length", 0))
        if self.path not in ("/api/look", "/api/run", "/api/stop") or self.headers.get("Content-Type") != "application/json" or size > 20_000_000:
            self.close_connection = True
            return self.send({"error": "The files are larger than 20 MB." if size > 20_000_000 else "not found"}, code=404)
        try:
            q = json.loads(self.rfile.read(size))
            files = [{"name": str(f["name"]), "text": str(f["text"]), "role": f.get("role"), "enc": f.get("enc"), "bytes": f.get("bytes")} for f in q.get("files", [])]
            if q.get("spec", "").strip():
                files.append({"name": "specification.md", "text": str(q["spec"]), "role": "spec"})
        except (ValueError, AttributeError, TypeError, KeyError):
            return self.send({"error": "bad request"}, code=400)
        if self.path == "/api/look":
            return self.send(look(files) if files else {"files": [], "kind": None, "ready": False, "message": ""})
        error = stop() if self.path == "/api/stop" else start(files)
        self.send({"error": error}, code=400 if error else 200)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"                                  # on Windows two servers could share a port, and the old one would answer


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    if a.demo:
        DEMO.update({digest(json.loads((f.parent / "files.json").read_text(encoding="utf-8"))): f.parent for f in sorted((cpu.HERE / "demo").glob("*/said.json"))})
    Handler.page = make_replay.page(make_replay.recorded(), live=True).encode("utf-8")
    try:
        server = Server(("127.0.0.1", a.port), Handler)
    except OSError as e:
        raise SystemExit(f"Port {a.port} cannot be used ({e.strerror}). Close the other server or choose another one with --port.")
    print(f"http://127.0.0.1:{a.port}", flush=True)
    server.serve_forever()
