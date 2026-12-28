"""Put recorded sessions into one standalone replay page (no server, no external files).

  python make_replay.py                                  a selection from sessions/ and sessions_targets/ -> web/replay.html
  python make_replay.py sessions/a.json more/ -o x.html  chosen files or folders, in this order

Without files: graded sessions with all tools (group D), first repeat, the first --per-kind of each kind in the order of their names,
whether the agent succeeded or not. Kinds: CPU with one bug, CPU with several bugs, GPU, NPU.
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARK = "/*DATA*/null"
LIMIT = 5_000_000                                                                       # bytes; the page must stay easy to load
NEED = {"id": str, "bug": str, "steps": list}
CASE = ("long_n", "short", "diff")
PRIVATE = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+\w+|/(?:home|Users|c/Users)/\w+")        # the page is public: no paths of the author's machine


def files(paths):
    for p in map(Path, paths):
        if p.is_dir():
            yield from sorted(p.glob("*.json"))
        elif p.is_file():
            yield p
        else:
            sys.exit(f"{p}: not found")


def load(f):
    try:
        s = json.loads(f.read_text(encoding="utf-8"))
    except ValueError as e:
        sys.exit(f"{f}: not a JSON file ({e})")
    if not isinstance(s, dict):
        sys.exit(f"{f}: not a session")
    bad = [k for k, t in NEED.items() if not isinstance(s.get(k), t)]
    if not bad and kind(s) in ("cpu1", "cpuN"):
        bad = [f"case.{k}" for k in CASE if k not in (s.get("case") or {})]
    if bad:
        sys.exit(f"{f}: missing or wrong: {', '.join(bad)}")
    m = PRIVATE.search(json.dumps(s, ensure_ascii=False).replace("\\\\", "\\"))
    if m:
        sys.exit(f"{f}: contains a local path ({m[0]}); remove it before publishing")
    return s


def kind(s):
    return "custom" if s.get("design") == "custom" else s["target"] if s.get("target") in ("gpu", "npu") else "cpuN" if "+" in s["bug"] or s.get("design") else "cpu1"


def without_source(s):
    """tiny-gpu has no licence, so its files are not in this project; long listings of its source do not go into the page either."""
    for x in s["steps"]:
        lines = str(x.get("result", "")).split("\n")
        if x["tool"] == "read" and len(lines) > 1:
            x["result"] = f"({len(lines)} lines of gpu.sv, not included in this page)"
        elif x["tool"] == "search" and len(lines) > 6:
            x["result"] = "\n".join(lines[:5]) + f"\n({len(lines) - 5} more lines, not included in this page)"
    return s


def embed(data):
    """JSON that is safe inside <script>: '</script>' or '<!--' in a tool output must not end or change the script."""
    t = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for c in "<>&\u2028\u2029":
        t = t.replace(c, f"\\u{ord(c):04x}")
    return t


def recorded(per_kind=6):
    """The sessions shown by the platform (app.py): the published selection, plus nothing if there is none."""
    f = HERE / "web" / "recorded.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def page(data, live=False):
    t = (HERE / "web" / "index.html").read_text(encoding="utf-8")
    return t.replace(MARK, embed(data)).replace("/*LIVE*/false", "true" if live else "/*LIVE*/false")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sessions", nargs="*", help="session files or folders (default: see above)")
    ap.add_argument("-o", "--out", type=Path, default=HERE / "web" / "replay.html")
    ap.add_argument("--per-kind", type=int, default=6, help="only without files: sessions of each kind")
    ap.add_argument("--ungraded", action="store_true", help="also include sessions without a grade")
    ap.add_argument("--save", action="store_true", help="also store the selection for the platform (web/recorded.json)")
    a = ap.parse_args()
    page = (HERE / "web" / "index.html").read_text(encoding="utf-8")
    if page.count(MARK) != 1:
        sys.exit(f"web/index.html must contain {MARK} exactly once")
    if a.out.resolve() == HERE / "web" / "index.html":
        sys.exit("this would overwrite the template")
    data = [load(f) for f in files(a.sessions or [d for d in (HERE / "sessions", HERE / "sessions_targets") if d.is_dir()])]
    keep = [s for s in data if a.ungraded or s.get("grade")]
    if not a.sessions:
        n, first = Counter(), []
        for s in keep:
            if s.get("group") == "D" and s["id"].endswith("_1") and n[kind(s)] < a.per_kind:
                n[kind(s)] += 1
                first.append(s)
        keep = first
    if not keep:
        sys.exit("no graded session found")
    twice = [i for i, n in Counter(s["id"] for s in keep).items() if n > 1]
    if twice:
        sys.exit(f"session given twice: {twice[0]}")
    keep = [without_source(s) if s.get("target") == "gpu" else s for s in keep]
    page = page.replace(MARK, embed(keep))
    size = len(page.encode("utf-8"))
    if size > LIMIT:
        big = sorted(keep, key=lambda s: -len(json.dumps(s)))[:3]
        sys.exit(f"the page would have {size / 1e6:.1f} MB (limit {LIMIT / 1e6:.0f} MB); leave some sessions out, the largest are {', '.join(s['id'] for s in big)}")
    if a.save:
        (HERE / "web" / "recorded.json").write_text(json.dumps(keep, ensure_ascii=False, separators=(",", ":")), encoding="utf-8", newline="\n")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(page, encoding="utf-8", newline="\n")
    print(f"{a.out}: {len(keep)} of {len(data)} sessions, {size / 1024:.0f} KB ({', '.join(f'{k} {n}' for k, n in Counter(map(kind, keep)).items())})")


if __name__ == "__main__":
    main()
