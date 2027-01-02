"""Any Verilog design with a testbench of its owner, as a debugging target.

What is correct comes from the owner, in one of two forms:
  a testbench that checks itself (it prints a line with ERROR, FAIL, mismatch ..., or calls $error / $fatal), or
  a testbench that only prints, together with a file of the expected output.
If the testbench takes a random seed (+seed=N, read with $value$plusargs), many seeds are run, and the final check uses new ones.

The testbench is never changed by the agent. In a private copy, every $display also prints the simulation time, so that the first wrong line can be
matched to a clock cycle of the waveform.
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path

import cpu
import shrink
import target_session
import trace
import yosys

ROLES = {"design": "Design", "testbench": "Testbench", "both": "Design and testbench", "expected": "Expected output", "spec": "Specification", "data": "Include or data file"}
CODE, MARK = (".v", ".sv"), "// ===== file: {} ====="
COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/', re.S)
MODULE = re.compile(r"\bmodule\s+(?:automatic\s+)?(\w+)(.*?)\bendmodule\b", re.S)
_W = r"(?:errors?|fail(?:s|ed|ures?)?|mismatch(?:es|ed)?|incorrect|wrong|assertions?|fatal)"
FAIL = re.compile(rf"(?<![A-Za-z]){_W}(?![A-Za-z])|\bnot\s+(?:ok|passed|correct|equal|match\w*)\b|n't\s+match\b|\bunsuccessful|\b(?:ok|pass(?:ed)?|success)\s*=\s*0\b|\b(?-i:BAD|NG)\b", re.I)
NONE = re.compile(rf"\b(?:no|none|0+|zero|without(?:\s+any)?)\s+(?:(?:of|/)\s*(?:the\s+)?\S+\s+)?(?:\w+\s+)?{_W}\b|\b0+\s*/\s*\d+\s+(?:\w+\s+)?{_W}\b"
                  rf"|(?<![A-Za-z]){_W}(?:[ _](?:count(?:er)?|total|number|num|found|detected|seen|reported|occurred|so|far|samples?|tests?|checks?|vectors?|cases?|cycles?|bits?|words?))*\s*(?:[:=]|\bis\b|\bare\b)?\s*0+(?=\s*(?:$|[,;.|)\]]|in\b|out\b|(?:pass|warn)\w*))", re.I)
GOOD = re.compile(r"^\W*(?:pass(?:ed)?|ok)\b(?!.*\bfail)|(?:\.\.+|:)\s*(?:pass(?:ed)?|ok)\W*$|(?<!not )\bas\s+(?:it\s+)?(?:should|expected|intended)\b|\berrors?\s+(?:(?:is|are)\s+)?expected\W*$", re.I)
VALUES = re.compile(r"expect|\bgot\b|!==?|\bvs\b|instead|should", re.I)
_TALK = r"(?!\s+(?:flag|signal|bit|line|output|detect\w*|inject\w*|recover\w*|correct\w*|handling|response|interrupt)\b)"
LOUD = re.compile(rf"^\W*(?:\w+\s*:\s*)?(?:error{_TALK}|fatal|mismatch|assert)|\b(?-i:ERROR|FATAL|MISMATCH|BAD|NG)\b{_TALK}|\bfail(?:s|ed|ures?)?\b(?!-)|\bnot\s+(?:ok|passed|correct|equal|match\w*)\b|n't\s+match\b"
                  r"|\d\s+(?:\w+\s+)?(?:errors|mismatch\w*)\b|\d\s+error\W*$", re.I)
SIGNAL = re.compile(r"(?<![\w.])\w*err(?:or)?(?:_\w+)?\s*=\s*[01xz]\b(?=[\s,;|]+\w+\s*=)|(?<=\w)(?<=[0-9a-fxz])[\s,;|]+err(?:or)?\s*=\s*[01xz]\b", re.I)     # a printed signal called error, next to others
PART = re.compile(r"(?P<n>\d+)\s*(?:of|/|out\s+of)\s*(?P<m>\d+)\b[^.\d]*?\b(?:pass\w*|ok|correct|success\w*)|\b(?:pass\w*|ok|correct|score)\W*(?P<n2>\d+)\s*(?:of|/|out\s+of)\s*(?P<m2>\d+)", re.I)
PASS = re.compile(r"\b(?:pass|passed|success\w*|succeeded|ok|correct)\b", re.I)
ENDED = re.compile(r"\b(?:simulation|run|program)\b[^.]*\b(?:success\w*|ok)\b", re.I)           # says that it ended, not that the result is right
NOISE = re.compile(r"^(?:VCD (?:info|warning):|\S+:\d+: \$(?:finish|stop)\b|\s+Time: .*Scope:|\*\* VVP Stop)")
SECONDS = {"s": 1e9, "ms": 1e6, "us": 1e3, "ns": 1, "ps": 1e-3, "fs": 1e-6}                    # in ns
JOINED = "design.v"                                        # name of several design files put together
FILE, TOP = JOINED, ""
LIMIT = 120                                               # seconds for one simulation
WINDOW, BIG = 1000, 390_000_000                           # a waveform of this size was cut off ($dumplimit below): record it again, only this many clock cycles before the failure
P = None                                                  # the loaded project


class Problem(Exception):
    """Something the owner of the design has to change; the text is shown as it is."""


def plain(text):
    """The code without comments and strings; positions and line numbers stay the same."""
    return COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def modules(text):
    """{module name: (its text without comments, True if it has ports)}"""
    out = {}
    for name, body in MODULE.findall(plain(text)):
        body = re.sub(r"^((?:\s*import\b[^;]*;)+)", lambda m: re.sub(r"[^\n]", " ", m[0]), body)
        head = re.sub(r"#\s*\((?:[^()]|\([^()]*\))*\)", "", body.split(";", 1)[0], count=1)
        out[name] = (body, bool(re.search(r"\(\s*[^\s)]", head)))
    return out


def instances(body, names):
    """[(module, instance name)] of the modules `names` that are used in this code."""
    out = []
    for m in re.finditer(r"\b(" + "|".join(map(re.escape, names)) + r")\b\s*(?:#\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*)?(\w+)\s*(?:\[[^\]]*\]\s*)?\(", body) if names else ():
        out.append((m[1], m[2]))
    return out


def role(name, text):
    """What a file is, from its name and content."""
    stem, ext = os.path.splitext(name.lower())
    if ext in (".vh", ".svh", ".hex", ".mem", ".dat", ".bin", ".coe", ".mif"):
        return "data"
    if ext == ".md" or re.search(r"spec|readme", stem) and ext not in CODE:
        return "spec"
    if ext not in CODE:
        return "expected" if ext in (".txt", ".out", ".log", ".exp", ".gold", ".golden", ".csv") or re.search(r"expect|gold", stem) else "data"
    mods = modules(text)
    tops = [n for n, (_, ports) in mods.items() if not ports]
    if re.search(r"(?:^|[_.])(?:tb|test|testbench|bench)(?:[_.]|\d*$)", stem) and mods or any(re.search(r"\binitial\b", mods[n][0]) for n in tops):
        return "testbench"
    return "design" if mods or re.search(r"\b(?:package|interface)\b|`define\b", plain(text)) else "data"


def digest_name(name):
    """A name that every tool accepts; the patch and the page use the name that the owner gave ("own")."""
    return re.sub(r"[^A-Za-z0-9_.-]", "_", base(name)).lstrip(".-")[:80] or "file"


def base(name):
    return os.path.basename(name.replace("\\", "/")) or "file"


def own(name):
    return next((f.get("own", name) for f in (P or {}).get("files", []) if f["name"] == name), name)


def decode(raw):
    """(text, encoding) of the bytes of a file; the text can be written back to the same bytes."""
    for enc in ("utf-8", "cp950", "gb18030"):
        try:
            if raw.decode(enc).encode(enc) == raw:
                return raw.decode(enc), enc
        except UnicodeError:
            pass
    return raw.decode("latin-1"), "latin-1"


def read(path):
    text, enc = decode(Path(path).read_bytes())
    return {"name": Path(path).name, "text": text, "enc": enc}


def normal(raw):
    """The text as the tools see it, with the same number of lines."""
    t = re.sub(r"[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", " ", raw.removeprefix("\ufeff").replace("\r\n", "\n"))
    return t if t.endswith("\n") else t + "\n"


def rows(text):
    return re.findall(r"[^\n]*\n|[^\n]+", text)


# ---------------------------------------------------------------------------------------------- the project
def inspect(files):
    """What was uploaded. files: [{"name", "text", "role" (optional)}]. The original text is kept as "raw", for the patch."""
    out = []
    for f in files:
        raw, enc = f.get("raw") or f["text"], f.get("enc")
        if f.get("bytes") and not enc:                                     # not UTF-8: the page sends one character per byte
            raw, enc = decode(raw.encode("latin-1", "replace"))
        o = base(f.get("own") or f["name"])
        out.append({"name": digest_name(o), "own": o, "raw": raw, "enc": enc if enc in ("cp950", "gb18030", "latin-1") else "utf-8", "text": normal(raw), "auto": f.get("role") not in ROLES if isinstance(f.get("role"), str) else True,
                    "role": f.get("role") if isinstance(f.get("role"), str) and f["role"] in ROLES else None})
    twice = {f["own"] for f in out if sum(g["own"] == f["own"] for g in out) > 1}
    if twice:
        raise Problem(f"Two files have the name {sorted(twice)[0]}. Remove one of them.")
    for i, f in enumerate(out):
        if any(g["name"].lower() == f["name"].lower() for g in out[:i]):   # different names that look the same without their special characters
            f["name"] = f"f{i}_{f['name']}"
    if any(f["own"].lower().endswith((".vhd", ".vhdl")) for f in out) and not any(f["name"].lower().endswith(CODE) for f in out):
        raise Problem("VHDL is not supported. Upload Verilog or SystemVerilog files.")
    if any("\0" in f["text"] or f["name"].lower().endswith((".pdf", ".docx", ".zip")) for f in out):
        raise Problem("Only text files can be used. Paste the specification into the text box instead of uploading a PDF.")
    code = [f for f in out if f["name"].lower().endswith((*CODE, ".vh", ".svh"))]
    asked = {digest_name(m) for f in code for m in re.findall(r'"([^"\n]+)"', f["text"])}           # files that a source opens by name
    for f in out:
        f["role"] = f["role"] or ("data" if f["name"] in asked and not f["name"].lower().endswith(CODE) else role(f["own"], f["text"]))
    if not any(f["role"] in ("design", "both") for f in out):                                     # one file with everything, as in many small projects
        for f in out:
            m = modules(f["text"]) if f["role"] == "testbench" else {}
            if any(not p and instances(b, [k for k in m if m[k][1]]) for b, p in m.values()):
                f["role"] = "both"
    says = any(re.search(r'"[^"\n]*\b(?:pass|fail|error|mismatch)', f["text"], re.I) for f in out if f["role"] in ("testbench", "both"))
    for f in out:                                                          # notes.txt next to a testbench that checks its results is no expected output
        if f.pop("auto") and f["role"] == "expected" and says and not re.search(r"expect|gold|ref|out|result|correct", os.path.splitext(f["own"].lower())[0]):
            f["role"] = "spec" if f["own"].lower().endswith(".txt") else "data"
    return out


HIDDEN = "/* RTLSLEUTH TESTBENCH "


def expand(files):
    """A file with design and testbench becomes two, on the same line numbers; restore() brings the testbench back."""
    out = []
    for f in files:
        if f["role"] != "both":
            out.append(f)
            continue
        mods, t = modules(f["text"]), f["text"]
        bench = {n for n, (_, p) in mods.items() if not p}
        spans = [(m.start(), m.end(), m[1] in bench) for m in MODULE.finditer(plain(t))]
        a = b = t
        for i, j, tb in reversed(spans):
            n = t[i:j].count("\n")
            if tb:
                a = a[:i] + HIDDEN + "\n" * n + "*/" + a[j:]
            else:
                b = b[:i] + "\n" * n + b[j:]
        out += [f | {"role": "design", "text": a}, {"name": "testbench_in_" + f["name"], "own": f["own"], "raw": b, "text": b, "role": "testbench"}]
    return out


def restore(name, text):
    """The file as the owner had it. Lines that were not changed come from the original, with their line ends and hidden parts."""
    raw = next(x for x in P["files"] if x["name"] == name)["raw"]
    old, new, first = rows(P.get("base", {}).get(name) or normal(raw)), rows(text), rows(raw)
    if len(old) != len(first):                                              # cannot happen for a file that was loaded by this module
        return text
    a = next((i for i, (x, y) in enumerate(zip(old, new)) if x != y), min(len(old), len(new)))
    z = next((i for i, (x, y) in enumerate(zip(reversed(old[a:]), reversed(new[a:]))) if x != y), min(len(old), len(new)) - a)
    end, out = "\r\n" if raw.count("\r\n") * 2 > raw.count("\n") else "\n", first[:a]
    for how, i, j, k, l in difflib.SequenceMatcher(None, old[a:len(old) - z], new[a:len(new) - z], autojunk=False).get_opcodes():
        out += first[a + i:a + j] if how == "equal" else [x.rstrip("\n") + (end if i == j else re.search(r"\r?\n?$", first[a + min(i + n, j - 1)])[0] or end) for n, x in enumerate(new[a + k:a + l])]
    out = "".join(out + first[len(first) - z:])
    return out if raw.endswith("\n") or out.endswith(first[-1]) else out.rstrip("\r\n")


def structure(files):
    """(top module, {testbench module: path of its instance}, testbenches that are not used); raises Problem with an explanation."""
    design, bench = {}, {}
    for f in expand(files):
        if f["role"] in ("design", "testbench"):
            to, new = design if f["role"] == "design" else bench, modules(f["text"])
            if set(new) & (set(design) | set(bench)):
                raise Problem(f"The module {sorted(set(new) & (set(design) | set(bench)))[0]} is defined in two files. Remove one of them.")
            to.update(new)
    if not design:
        cut = next((f["own"] for f in files if f["name"].lower().endswith(CODE) and re.search(r"\bmodule\s+\w", plain(f["text"])) and "endmodule" not in plain(f["text"])), None)
        if cut:
            raise Problem(f"{cut} has no endmodule. Is the file complete?")
        raise Problem("Add the Verilog files of your design." + (" If a file has the wrong role, change it in the menu next to it." if bench else ""))
    if not bench:
        raise Problem("Add a testbench, so that RTLSleuth knows what is correct. It has to check the results itself, or come with a file of the expected output.")
    used = {m for b, _ in bench.values() for m, _ in instances(b, list(bench))}
    tops = [n for n, (_, ports) in bench.items() if not ports and n not in used]
    if not tops:
        swap = next((n for n, (_, ports) in design.items() if not ports), None)
        raise Problem(f"The module {swap} looks like the testbench, but its file has the role Design. Correct the roles in the menus." if swap else
                      "No testbench module without ports was found. Check which file is the testbench.")
    known = {}

    def below(m):
        if m not in known:
            known[m] = {m}
            for k, _ in instances(design[m][0], list(design)):
                known[m] = known[m] | below(k)
        return known[m]
    size = lambda m: sum(len(design[k][0]) for k in below(m))

    def find(module, path, seen=()):
        body = bench[module][0]
        hits = [(m, f"{path}.{i}") for m, i in instances(body, list(design))]
        for m, i in instances(body, list(bench)):
            if m not in seen and m != module:
                hits += find(m, f"{path}.{i}", (*seen, module))
        return hits
    where = {}
    for t in tops:
        hits = find(t, t)
        hits = [h for h in hits if not re.search(r"(?:^|_)(?:ref|reference|gold|golden|model)(?:_|$)", h[0], re.I)] or hits
        if hits:
            where[t] = max(hits, key=lambda h: size(h[0]))                   # the first one of the largest module
    if not where:
        raise Problem(f"The testbench {tops[0]} does not use any module of the design ({', '.join(list(design)[:6])}). Check which file is which.")
    top = max((m for m, _ in where.values()), key=size)
    return top, {t: p for t, (m, p) in where.items() if m == top}, [t for t in tops if where.get(t, (None,))[0] not in (top, None)]


def includes(text):
    return re.findall(r'`include\s+"(?:[^"]*/)?([^"/]+)"', re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S))


INLINE = "/* RTLSLEUTH INCLUDE "


def join(files):
    """All design files as one text (packages first), because the netlist, the trace and the agent use one list of line numbers."""
    d, needs, inside = {f["name"]: f for f in files if f["role"] == "design"}, defaultdict(list), set()
    for n, f in list(d.items()):                                            # `include of another design file: that file is put in front instead
        code, text = plain(f["text"]), f["text"]
        spans = [m.span() for m in MODULE.finditer(code)]
        for m in reversed(list(re.finditer(r'`include\s+"([^"\n]+)"', text))):
            k = digest_name(m[1])
            if code[m.start()] == "`" and k in d and k != n:
                if any(a < m.start() < b for a, b in spans):
                    inside.add(k)
                else:
                    needs[n].append(k)
                    text = text[:m.start()] + INLINE + f'"{m[1]}" */' + text[m.end():]
        d[n] = f | {"text": text}
    order, busy = [], set()

    def visit(n):
        if n in busy or n in inside:
            return
        busy.add(n)
        for k in reversed(needs[n]):
            visit(k)
        order.append(n)
    for n in sorted(d, key=lambda n: (not re.search(r"\bpackage\b", plain(d[n]["text"])), bool(modules(d[n]["text"])))):
        visit(n)
    if len(order) == 1:
        return d[order[0]]["text"], order[0]
    return "".join(MARK.format(n) + "\n" + d[n]["text"].rstrip("\n") + "\n" for n in order), JOINED


def split(text):
    """The reverse of join(): {file name: text}"""
    part = re.split(r"^// ===== file: (\S+) =====\n", text, flags=re.M)
    return dict(zip(part[1::2], part[2::2])) if len(part) > 1 else {FILE: text}


def origin(text, line):
    """(file, line in that file) of a line of the joined text"""
    for name, t in split(text).items() if text.startswith("// ===== file:") else ():
        n = len(t.splitlines())
        if line <= n + 1:
            return own(name), line - 1
        line -= n + 1
    return own(FILE), line


def complaint(text, msg):
    """The messages of the compiler, with the file names and lines of the owner."""
    miss = re.search(r"Include file (\S+) not found", msg)
    if miss:
        return f"{miss[0]}. Upload this file as well."
    if "syntax error" in msg and re.search(r"\binterface\s+\w+", plain(text + "".join(P["texts"].values()))):
        msg += "\nIcarus Verilog does not support SystemVerilog interface ports. Replace them by normal ports."
    msg = re.sub(r"\bdesign_all\.v:(\d+)", lambda m: "{}:{}".format(*origin(text, int(m[1]))), msg)
    lines = re.sub(r"\btestbench_in_", "", re.sub(r"\btb_(?=\S+?\.s?v:)", "", msg)).splitlines()
    return "\n".join(lines[:4] + ([f"({len(lines) - 4} more messages)"] if len(lines) > 4 else []) + [l for l in lines[4:] if l.startswith("Icarus Verilog does not")])


def patch(old, new, raw=False):
    """A patch with the file names of the owner, for `patch -p1` or `git apply`. raw: bytes, every file in its own encoding."""
    a, b, out = split(old), split(new), []
    for n in a:
        name = n if len(a) > 1 else P["file"]
        f = next(x for x in P["files"] if x["name"] == name)
        shown = f.get("own", name) + ("\t" if " " in f.get("own", name) else "")
        part = []
        for l in difflib.unified_diff(rows(restore(name, a[n])), rows(restore(name, b.get(n, ""))), f"a/{shown}", f"b/{shown}"):
            part.append(l if l.endswith("\n") else l + "\n\\ No newline at end of file\n")
        if part and raw:                                                    # the names are UTF-8, the lines as in the file
            out.append("".join(part[:2]).encode("utf-8") + "".join(part[2:]).encode(f.get("enc", "utf-8"), "replace"))
        else:
            out.append("".join(part))
    return b"".join(x for x in out if x) if raw else "".join(out)


def deliver(folder, text):
    """Write the repaired files as the owner had them, and return their names."""
    (folder / "fixed").mkdir(exist_ok=True)
    part = split(text)
    for n, t in part.items():
        f = next(x for x in P["files"] if x["name"] == (n if len(part) > 1 else P["file"]))
        (folder / "fixed" / f.get("own", f["name"])).write_bytes(restore(f["name"], t).encode(f.get("enc", "utf-8"), "replace"))


def save(folder, files):
    """Write a project folder and load it. Returns the text of the design."""
    files = inspect(files)
    top, where, _ = structure(files)
    files = expand(files)
    folder = Path(folder)
    (folder / "files").mkdir(parents=True, exist_ok=True)
    for f in files:
        (folder / "files" / f["name"]).write_text(f["text"], encoding="utf-8", newline="\n")
    text, name = join(files)
    seed = next((m[1] for f in files if f["role"] == "testbench" and (m := re.search(r'\$value\$plusargs\s*\(\s*"(\w*seed\w*)=%', f["text"], re.I))), None)
    wanted = {f["name"]: f["text"] for f in files if f["role"] == "expected"}
    expected = {t: next((n for n in wanted if t in n), next(iter(wanted))) for t in where} if wanted else {}
    if len(where) > 1 and len(wanted) == 1:
        expected = {t: n for t, n in expected.items() if t in n} or expected
    p = {"files": [{k: f[k] for k in ("name", "own", "enc", "role", "raw") if k in f} for f in files], "file": name, "top": top, "where": where, "seed": None if expected else seed, "expected": expected,
         "spec": "\n\n".join(f["text"] for f in files if f["role"] == "spec")[:12000], "seeds": 1}
    (folder / "project.json").write_text(json.dumps(p, indent=1), encoding="utf-8")
    load(folder)
    return text


def load(folder):
    global P, FILE, TOP
    P = json.loads((Path(folder) / "project.json").read_text(encoding="utf-8")) | {"folder": Path(folder)}
    FILE, TOP = P["file"], P["top"]
    target_session.REGRESSION = range(P["seeds"])
    P["benches"], P["texts"] = sorted(P["where"]), {f["name"]: (Path(folder) / "files" / f["name"]).read_text(encoding="utf-8") for f in P["files"]}
    P["base"] = split(join([f | {"text": P["texts"][f["name"]]} for f in P["files"]])[0])


def store(**k):
    P.update(k)
    f = P["folder"] / "project.json"
    f.write_text(json.dumps(json.loads(f.read_text(encoding="utf-8")) | k, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------------------------- simulation
def timed(text):
    """The testbench with the time in front of every printed line, and without its own waveform files."""
    for m in reversed(list(re.finditer(r"\$dump(?:file|vars|on|off|all|limit|flush|ports)\b\s*(?:\([^;]*?\))?\s*;", plain(text)))):
        text = text[:m.start()] + ";" + "\n" * m[0].count("\n") + text[m.end():]
    for m in reversed(list(re.finditer(r"\$(?:display|write|strobe|monitor|error)[bho]?\s*\((\s*\))?|\$fatal\s*\(\s*\d+\s*,", plain(text)))):
        if m[1] is None or text[m.start(1):m.end(1) - 1].strip():             # plain() has blanked the strings: ("text") looks empty there
            at = m.end() if m[1] is None else m.start(1)
            text = text[:at] + '"\\001%0.4f\\002",$realtime,' + text[at:]
        else:
            text = text[:m.start(1) - 1] + text[m.end():]
    return text


def unfold(text, depth=0):
    """With the uploaded include files put in, to see their directives."""
    return re.sub(r'`include\s+"(?:[^"]*/)?([^"/]+)"', lambda m: unfold(P["texts"].get(digest_name(m[1]), ""), depth + 1) if depth < 5 else "", text)


def scale(texts):
    """Time unit in ns that is in force after these files."""
    m = [x for t in texts for x in re.findall(r"^\s*`timescale\s+(\d+)\s*(s|ms|us|ns|ps|fs)\s*/", t, re.M)]
    return int(m[-1][0]) * SECONDS[m[-1][1]] if m else SECONDS["s"]


def ports():
    """[(name, direction, bits)] of the top module and its clock (name, rising edge?), from Yosys; ([], None) if Yosys cannot read the design."""
    if "ports" not in P:
        text, _ = join([f | {"text": P["texts"][f["name"]]} for f in P["files"]])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            try:
                n = netlist(text, d)
            except (RuntimeError, subprocess.TimeoutExpired) as e:
                body = modules(text)[TOP][0]                              # good enough to count clock cycles
                name = re.search(r"\binput\b[^;)]*?\b(\w*(?:clk|clock)\w*)", body, re.I)
                f = Path(d, "y", "ports.json")                         # the names of the ports can still be read, without the logic
                try:
                    yosys.run(f"read_verilog -sv design.v; hierarchy -top {TOP}; delete */p:*; write_json ports.json", Path(d, "y"), 60)
                    found = json.loads(f.read_text(encoding="utf-8"))["modules"]
                    found = [[k, v["direction"], len(v["bits"])] for k, v in (found.get(TOP) or {"ports": {}})["ports"].items()]
                except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
                    found = []
                store(ports=found, clock=[name[1], True] if name else None, no_trace=str(e)[:300])
                return P["ports"], P["clock"]
        votes = defaultdict(int)
        for c in n["cells"].values():
            if c["type"] in ("$dff", "$mem_v2") and "CLK" in c["connections"]:
                votes[c["connections"]["CLK"][0], c["parameters"].get("CLK_POLARITY", "1")[-1] == "1"] += 1
            elif c["type"] == "$mem_v2" and c["connections"].get("WR_CLK"):
                votes[c["connections"]["WR_CLK"][0], True] += 1
        clock = None
        for (bit, rising), _ in sorted(votes.items(), key=lambda x: -x[1]):
            clock = next(([k, rising] for k, v in n["ports"].items() if v["direction"] == "input" and v["bits"] == [bit]), None)
            if clock:
                break
        store(ports=[[k, v["direction"], len(v["bits"])] for k, v in n["ports"].items()], clock=clock, clocks=len({b for b, _ in votes}))
    return P["ports"], P["clock"]


def netlist(text, d, params=()):
    """Word-level netlist. Asynchronous resets, enables and latches are rewritten to plain registers, which is all that the trace knows."""
    Path(d, "y").mkdir(exist_ok=True)
    data_files(Path(d, "y"))
    Path(d, "y", "design.v").write_text(needed(text), encoding="utf-8", newline="\n")
    par = "".join(f" -chparam {k} {v}" for k, v in params)
    f = Path(d, "y", "net.json")
    for extra in ("", "opt_expr -keepdc; "):                               # some memories with initial values need constants to be folded first
        p = yosys.run(f"read_verilog -sv design.v; hierarchy -top {TOP}{par}; proc -noopt; flatten; {extra}async2sync; dffunmap; memory_collect; write_json net.json", Path(d, "y"), 180)
        if f.exists():
            break
    else:
        raise RuntimeError("no netlist: " + (re.findall(r"ERROR: .*", p.stdout + p.stderr) or [p.stderr[-300:]])[0])
    mods = json.loads(f.read_text(encoding="utf-8"))["modules"]
    f.unlink()
    return mods.get(TOP) or next(m for k, m in mods.items() if "top" in m.get("attributes", {}) or TOP in k)


def needed(text):
    """Only the modules under the top module, on the same lines: another one that Yosys cannot read must not stop the trace."""
    mods, use, todo = modules(text), set(), [TOP]
    while todo:
        m = todo.pop()
        if m not in use:
            use.add(m)
            todo += [k for k, _ in instances(mods[m][0], list(mods))] if m in mods else []
    out = text
    for m in MODULE.finditer(plain(text)):
        if m[1] not in use:
            out = out[:m.start()] + re.sub(r"[^\n]", " ", text[m.start():m.end()]) + out[m.end():]
    return out


def data_files(d):
    """Include and data files, at the paths under which the sources ask for them."""
    want = {m for t in P["texts"].values() for m in re.findall(r'"([^"\n]+/[^"\n]+)"', t)}
    for f in P["files"]:
        if f["role"] == "data" or f["role"] == "design":
            root = Path(d).resolve()
            for q in {root / f["name"], *((root / w).resolve() for w in want if os.path.basename(w) == f["name"])}:
                if not q.is_relative_to(root):
                    continue
                q.parent.mkdir(parents=True, exist_ok=True)
                q.write_text(P["texts"][f["name"]], encoding="utf-8", newline="\n")


def build(text, d):
    """Compile every testbench with the design. Returns the folder with the programs."""
    d = Path(d, "sim")
    d.mkdir(exist_ok=True)
    data_files(d)
    part = split(text)
    for n, t in part.items():
        Path(d, n if len(part) > 1 else FILE).write_text(t, encoding="utf-8", newline="\n")           # `include of a design file
    (d / "design_all.v").write_text(re.sub(r"\$dump\w+\s*(?:\([^;]*?\))?\s*;", ";", text), encoding="utf-8", newline="\n")
    names = {f["name"] for f in P["files"] if f["role"] == "design"}
    benches = {}
    for f in P["files"]:
        if f["role"] == "testbench":
            t = re.sub(r'`include\s+"(?:[^"]*/)?([^"/]+)"', lambda m: "" if m[1] in names else m[0], P["texts"][f["name"]])
            benches[f["name"]] = t
            (d / f"tb_{f['name']}").write_text(timed(t), encoding="utf-8", newline="\n")
    for top in P["benches"]:
        last = next(n for n, t in benches.items() if top in modules(t))
        order = [n for n in benches if n != last] + [last]
        times = [m for n in order for m in re.findall(r"`timescale[^\n]*", unfold(benches[n]))]
        P["unit"] = scale([unfold(text), *(unfold(benches[n]) for n in order)])
        fine = [int(a) * SECONDS[b] for x in (unfold(text), *(unfold(benches[n]) for n in order)) for a, b in re.findall(r"^\s*`timescale\s+\d+\s*\w+\s*/\s*(\d+)\s*(s|ms|us|ns|ps|fs)\b", x, re.M)]
        P["tick"] = min(fine, default=P["unit"]) / P["unit"]                    # simulator time step, in units of the testbench
        P["bench_file"] = P.get("bench_file", {}) | {top: last}
        (d / f"units_{top}.v").write_text((times[0].split("//")[0] if times else "") + "\n", encoding="utf-8")              # for design files without a time unit
        (d / "between.v").write_text("`default_nettype wire\n", encoding="utf-8")
        (d / f"watch_{top}.v").write_text(watch(top), encoding="utf-8")
        cmd = [cpu.IVERILOG, "-g2012", "-I", ".", "-o", f"{top}.vvp", "-s", top]
        bench, extra = [f"tb_{n}" for n in order], ["-s", "rtlsleuth_watch", f"watch_{top}.v"]
        ways = [[f"units_{top}.v", "design_all.v", "between.v", *bench], [*bench, "design_all.v"]]
        first = None
        slow = ["-gspecify"] if re.search(r"\bspecify\b", text + "".join(benches.values())) else []               # the delays in specify blocks, if Icarus can read them
        tries = [(src, more, s) for s in ([slow, []] if slow else [[]]) for src, more in ((ways[0], extra), (ways[1], extra), (ways[0], []), (ways[1], []))]
        for src, more, s in tries:                     # the usual order; testbench first if it defines macros; without our module
            p = cpu.sh([*cmd, *s, *more[:2], *(src if src is ways[0] else bench + more[2:] + ["design_all.v"]), *(more[2:] if src is ways[0] else [])], cwd=d, timeout=120)
            if not p.returncode:
                break
            first = first or (None if s else complaint(text, p.stdout + p.stderr))          # with the delays Icarus also complains about what it does not support
        else:
            raise cpu.CompileError(first)
    return d


def watch(top):
    """A second top module: records the clock edges and the waveform when asked to."""
    path, (names, clock) = P["where"][top], ports()
    at = f"@({'posedge' if clock[1] else 'negedge'} {path}.{clock[0]})" if clock else "@(" + " or ".join(f"{path}.{n}" for n, way, _ in names if way == "input") + ")"
    return f"""module rtlsleuth_watch;
    real stop, from;
    reg on = 0;
    initial begin
        if ($test$plusargs("rtlsleuth_wave")) begin on = 1; if ($value$plusargs("rtlsleuth_from=%f", from)) #(from); $dumpfile("rtlsleuth.vcd"); $dumplimit(400000000); $dumpvars(0, {path}); end
    end
    initial if ($value$plusargs("rtlsleuth_stop=%f", stop)) begin #(stop) $finish; end
    {f'always {at} if (on) $display("%cE%0.4f", 1, $realtime);' if clock or any(way == 'input' for _, way, _ in names) else ''}
endmodule
"""


def short(line):
    """True for "15 of 20 tests passed"; "test 3 of 10 passed" only counts the tests."""
    m = PART.search(line)
    return bool(m) and int(m["n"] or m["n2"]) < int(m["m"] or m["m2"]) and not re.search(r"\b(?:test|case|check|vector|step|iteration|pattern)\s*#?\s*$", line[:m.start()], re.I)


def is_bad(line):
    if short(line):
        return True
    line = SIGNAL.sub(" ", line)
    return not GOOD.search(line) and bool(FAIL.search(line if VALUES.search(line) else NONE.sub("", line)))


def is_good(line):
    return not is_bad(line) and bool(PART.search(line) or PASS.search(line) and not ENDED.search(line) or NONE.search(line))


def judge(lines, rc, top, ended=True):
    """The first sign of a failure in the output, or None. lines: [(time or None, text, clock edges before it)]"""
    kept = [x for x in lines if x[1].strip() and not NOISE.match(x[1])]
    text = [(t, l.rstrip()) for t, l, _ in kept]
    r = _judge(text, rc, top, ended)
    if r:
        r["seen"] = kept[min(r.pop("at"), len(kept) - 1)][2] if kept else 0
    return r


def _judge(text, rc, top, ended):
    time_of = lambda k: next((t for t, _ in reversed(text[:k + 1]) if t is not None), 0.0)
    near = lambda k: [l[:200] for _, l in text[max(0, k - 3):k + 8]]
    if not ended:
        return {"at": len(text) - 1, "time": time_of(len(text) - 1) if text else 0.0, "field": "end of the simulation", "want": "the testbench finishes", "got": "it runs forever, or needs more than 2 minutes", "log": near(len(text) - 1)}
    if P["expected"].get(top):
        want = [l.rstrip() for l in P["texts"][P["expected"][top]].splitlines() if l.strip() and not NOISE.match(l)]
        for k in range(max(len(want), len(text))):
            w, g = want[k] if k < len(want) else "(no more output)", text[k][1] if k < len(text) else "(no more output)"
            if w.split() != g.split():
                return {"at": k, "time": time_of(min(k, len(text) - 1)) if text else 0.0, "field": f"output line {k + 1}", "want": w[:200], "got": g[:200], "log": near(k)}
        return None
    fine = any(is_good(l) for _, l in text[-6:])                            # a summary such as "all tests passed" decides about lines that only mention an error
    for k, (_, l) in enumerate(text):
        if is_bad(l) and (not fine or VALUES.search(l) or short(l) or LOUD.search(NONE.sub("", l))):
            return {"at": k, "time": time_of(k), "field": "message of the testbench", "want": "no error", "got": l.strip()[:200], "log": near(k)}
    if rc:
        return {"at": len(text) - 1, "time": time_of(len(text) - 1) if text else 0.0, "field": "end of the simulation", "want": "a normal end", "got": f"exit code {rc}", "log": near(len(text) - 1)}
    return None


def simulate(d, test, vcd=None, stop=None, limit=None, start=0):
    """(first failure or None, printed lines, times of the clock edges)"""
    top, seed = test
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as w:
        data_files(w)
        args = [f"+{P['seed']}={seed}"] if seed is not None else []
        args += ["+rtlsleuth_wave"] if vcd else []
        args += [f"+rtlsleuth_stop={stop:.4f}"] if stop else []
        args += [f"+rtlsleuth_from={start:.4f}"] if start else []
        out, rc, ended = cpu.sh_file([cpu.VVP, "-n", str(Path(d, f"{top}.vvp")), *args], w, limit or LIMIT)
        if vcd and Path(w, "rtlsleuth.vcd").exists():
            shutil.move(str(Path(w, "rtlsleuth.vcd")), vcd)
    out, lines, edges, clean, at = out.replace("\r\n", "\n"), [], [], [], 0
    where = []                                                             # (position in the cleaned output, number of edges so far)
    for part in re.split("(\1E\\d[\\d.]*\n)", out):
        if re.fullmatch("\1E\\d[\\d.]*\n", part):                                         # can be in the middle of a line that $write has not finished
            if not edges or float(part[2:]) > edges[-1]:
                edges.append(float(part[2:]))
                where.append(at)
        else:
            clean.append(part)
            at += len(part)
    at = 0
    for l in "".join(clean).split("\n"):
        marks = list(re.finditer("\1(\\d[\\d.]*)\2", l))
        pos = at + (marks[-1].start() if marks else 0)
        lines.append((float(marks[-1][1]) if marks else None, re.sub(r"(?<=: )tb_(?:testbench_in_)?(?=[\w.-]+\.s?v:\d)", "", re.sub("\1[^\2]*\2", "", l)), bisect_right(where, pos)))
        at += len(l) + 1
    for k, (t, l, n) in enumerate(lines[:-1]):                             # assert(...) without its own message: the simulator prints the time below
        m = t is None and re.match(r"\s+Time: (\d+)\s+Scope:", lines[k + 1][1])
        if m:
            lines[k] = (int(m[1]) * P.get("tick", 1), l, n)
    return judge(lines, rc, top, ended), lines, edges


def generate(i):
    """Test number i: (testbench, seed or None)"""
    n = len(P["benches"])
    return P["benches"][i % n], i // n + 1 if P["seed"] else None


def check(d, test, seed=0, vcd=None):
    diff, lines, edges = simulate(d, test)
    if diff:
        diff["cycle"] = 0
        if vcd and "forever" in diff["got"]:                              # look at a cycle that is late enough to show where it hangs
            edges = simulate(d, test, vcd, limit=4)[2]
            if edges:
                diff["time"] = edges[min(300, len(edges) - 1)]
                diff["edges"] = simulate(d, test, vcd, diff["time"] * 1.02)[2]
                diff["cycle"] = bisect_left(diff["edges"], diff["time"])
                diff["got"] += f"; cycle {diff['cycle']} is shown, long after the start"
                return diff
        if vcd:
            again, _, diff["edges"] = simulate(d, test, vcd, diff["time"] * 1.02 + 200)
            k = bisect_left(diff["edges"], diff["time"]) - WINDOW
            if ports()[1] and k > 0 and Path(vcd).exists() and Path(vcd).stat().st_size > BIG:       # it would be cut off before the failure
                again, _, diff["edges"] = simulate(d, test, vcd, diff["time"] * 1.02 + 200, start=diff["edges"][k])
                diff["start"] = k + 1
            if not ports()[1] and again and again["got"] == diff["got"]:      # no clock: the order of the output says which inputs were seen
                diff["edges"] = [-1.0, *diff["edges"]]
                diff["cycle"] = again["seen"] + 1
                return diff
            if not ports()[1] or not bisect_left(diff["edges"], diff["time"]):
                diff["edges"] = [-1.0, *diff["edges"]]                             # so that the time before the first edge is a cycle too
            diff["cycle"] = bisect_left(diff["edges"], diff["time"])                # values that were seen at an edge belong to the cycle before it
    elif vcd:
        diff = None
    return diff


def tests(seconds):
    """How many tests a regression may have so that it takes about this long; 1 per testbench without a random seed."""
    n = len(P["benches"])
    if not P["seed"]:
        return n
    return n * max(4, min(100, int(seconds * shrink.WORKERS / max(P["took"], .05) / n)))


def first_run(text):
    """Compile, run every testbench once, and make sure that a result can be read from its output."""
    ports()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        d, t = build(text, d), time.time()
        for i, top in enumerate(P["benches"]):
            diff, lines, _ = simulate(d, generate(i))
            lines = [x for x in lines if x[1].strip() and not NOISE.match(x[1])]
            gone = next((m[1] for _, l, _ in lines if (m := re.search(r"Unable to open (\S+)|(?:cannot|can't|could not) open (?:file )?(\S+)", l))), None)
            if gone:
                raise Problem(f"The testbench needs the file {gone.strip('.,;')}. Upload it as well, with the role Include or data file.")
            if diff and diff["field"].startswith("end of") and "forever" in diff["got"] and not re.search(r"\$(?:finish|stop|fatal)\b", "".join(plain(t) for t in P["texts"].values())):
                raise Problem("The simulation does not end. Let the testbench call $finish after its last check.")
            if not diff and not P["expected"].get(top) and not any(is_good(l) for _, l, _ in lines):
                raise Problem(f"The testbench {top} runs, but its output does not say whether the result is right. Either let it print a line with PASS or ERROR, or add a "
                              "text file with the expected output. " + (f"Its last line is: {lines[-1][1][:120]}" if lines else "It prints nothing."))
        store(took=round((time.time() - t) / len(P["benches"]), 2))
    store(seeds=tests(25))
    target_session.REGRESSION = range(P["seeds"])


def size(test):
    return 1


def smaller(test):
    return iter(())


class BadProgram(Exception):
    pass


def spec():
    text, _ = join([f | {"text": P["texts"][f["name"]]} for f in P["files"]])
    many, parts, at = len(split(text)) > 1, [], 1
    for n, t in split(text).items():
        k = len(t.splitlines())
        parts.append(f"  {n}: lines {at + many} to {at + many + k - 1}")
        at += k + 1
    names, clock = ports()
    return "\n".join([f"The design of an engineer. Top module: {TOP}. Clock: {clock[0] if clock else 'none found, a cycle here is a change of an input'}.",
                      "Source, as one listing with one set of line numbers:", *parts, f"Ports of {TOP}: " + ", ".join(f"{w} {n}[{b - 1}:0]" if b > 1 else f"{w} {n}" for n, w, b in names),
                      "Testbench files (correct, cannot be changed): " + ", ".join(f["name"] for f in P["files"] if f["role"] in ("testbench", "expected", "data")) + ". Look at them with read or search and the argument file.",
                      "Specification from the engineer:\n" + P["spec"] if P["spec"].strip() else "There is no written specification. What is right follows from the testbench, the names and the comments. "
                      "Repair the general behaviour, never write code that only satisfies the values of this test."])


class _Start(dict):
    def __missing__(self, field):
        return start


START = _Start()


def start(d):
    """Where a trace begins without a signal name: an output that the message names, else the first output."""
    outs = [(n, b) for n, way, b in ports()[0] if way == "output"]
    if not outs:
        raise Problem("no trace: " + P.get("no_trace", "the design has no outputs"))
    pairs = [dict(re.findall(r"([\w.]+)\s*=\s*(\S+)", x)) for x in (d["want"], d["got"])]
    wrong = {k.split(".")[-1] for k in pairs[0] if k in pairs[1] and pairs[0][k] != pairs[1][k]}        # name=value with another value than expected
    n, b = next(((n, b) for n, b in outs if n in wrong), None) or next(((n, b) for n, b in outs if re.search(rf"\b{re.escape(n)}\b", d["got"])), outs[0])
    return n, 0, b - 1, d["cycle"]


class Wave(trace.Trace):
    """Trace with any clock: cycle n = what the logic settles to between clock edges n and n + 1."""
    def __init__(self, net, vcd, source, edges, unit, depth, fail=None):
        super().__init__(net, vcd, source, split=True, drop=depth)
        e = [x * unit for x in edges]

        def at(t):
            near = max(1e-6, t * 1e-12)                                   # without a `timescale the unit is a second: 65 s = 6.5e10 ns, too big for a fixed limit
            k = bisect_right(e, t + near)                                 # number of edges up to this time
            if fail and k == fail[0] and t >= fail[1] * unit - near:
                return 10 * k + .5                                        # the testbench changed it after the failing check: not seen in this cycle
            a, b = e[k - 1] if k else 0.0, e[k] if k < len(e) else (e[-1] if e else 0.0) + 1e9
            return 10 * (k - 1) + 1 + 8 * min(1.0, max(0.0, (t - a) / max(b - a, 1e-9)))
        old, done = list(self.wave.values()), {}                          # `old` keeps the lists alive: a freed list could give its id to a new one
        for n, (t, v) in list(self.wave.items()):
            if id(t) not in done:
                done[id(t)] = ([at(x) for x in t], v)
            self.wave[n] = done[id(t)]
        del old

    def _cell(self, d, port, cy):
        try:
            return super()._cell(d, port, cy)
        except KeyError:                                                   # a cell type that the trace does not calculate
            return "x" * len(d["connections"][port])


class Session(target_session.Session):
    stale = False

    def call(self, tool, a):
        out = super().call(tool, a)
        x = self.log["steps"][-1] if self.log["steps"] else {}
        if tool == "edit" and out.startswith("edited") and len(split(self.text)) > 1:
            k = next((i for i, (p, q) in enumerate(zip(self.before.splitlines(), self.text.splitlines()), 1) if p != q), 1)
            x["where"] = "{}, line {}".format(*origin(self.text, k))                       # the page shows the line in the file of the owner
            self.save()
        return out

    def t_finish(self, line, cause):
        r = super().t_finish(line, cause)
        if self.log["finish"]:
            self.log["finish"]["file"], self.log["finish"]["line"] = origin(self.text, int(line))
        return r

    def find(self, vvp):
        tests = [generate(i) for i in range(P["seeds"])]
        res = target_session.check_all(self.t, vvp, range(len(tests)), tests)
        bad = [i for i, r in enumerate(res) if r]
        self.log["progress"].append([round(time.time() - self.t0), len(bad)])
        if not bad:
            return None
        k = min(bad, key=lambda i: res[i]["time"])                        # the test that fails earliest is the shortest one to look at
        diff = check(vvp, tests[k], vcd=str(Path(self.dir.name, "w.vcd"))) or res[k]
        return {"seed": k, "test": tests[k], "diff": diff, "fails": len(bad), "size": 1}

    def tracer(self):
        if self.tr is None:
            vcd, d = Path(self.dir.name, "w.vcd"), self.c["diff"]
            if self.stale:                                                 # edited since the last simulation
                v, self.stale = self.build(), False
                new = check(v, self.c["test"], vcd=str(vcd))
                if new:
                    d = self.c["diff"] = new
                else:
                    d["edges"], d["start"] = simulate(v, self.c["test"], str(vcd), d["time"] * 1.02 + 200)[2], 0
                    if d["cycle"] and not ports()[1]:
                        d["edges"] = [-1.0, *d["edges"]]
            if not vcd.exists():
                raise RuntimeError("no waveform for this test; use search and read")
            self.now, path = d, P["where"][self.c["test"][0]]
            depth = path.count(".") + 1
            wave = trace.read_vcd(vcd, depth)
            text = plain(self.text)
            par = [(n, int(v[1][0], 2)) for n, v in wave.items() if "." not in n and re.search(rf"\bparameter\b[^;)]*?\b{re.escape(n)}\s*=", text) and v[1] and set(v[1][0]) <= {"0", "1"}]
            self.no_net = ""
            try:
                net = netlist(self.text, self.dir.name, par)
            except (RuntimeError, subprocess.TimeoutExpired) as e:
                net, self.no_net = {"cells": {}, "netnames": {}}, str(e)[:200]
            e, k = d.get("edges", []), d["cycle"]
            cut = k and (ports()[1] or k <= len(e) and e[k - 1] < d["time"] - 1e-6)
            self.tr = Wave(net, vcd, self.text, e, P["unit"], depth, (k, d["time"]) if cut else None)
            self.tr.begin = d.get("start", 0)
        return self.tr

    def t_case(self):
        c = self.c
        if not c:
            return "All tests pass."
        d, (bench, seed) = c["diff"], c["test"]
        one = lambda s: s.replace("\n", " ")
        return "\n".join([spec(), "", "The design can have several independent bugs; this failure shows one of them.",
                          f"{c['fails']} of {P['seeds']} tests fail at the moment.",
                          f"First difference, in clock cycle {d['cycle']}: {d['field']}: wanted {one(d['want'])}, got {one(d['got'])}" + (f" (the waveform starts at cycle {d['start']})" if d.get("start") else ""),
                          "", f"Testbench {bench} in {P['bench_file'][bench]}" + (f", seed {seed}" if seed is not None else "") + f", simulation time {d['time']:g}. Output around the failure:",
                          *("  " + l for l in d["log"])])

    def t_test(self):
        self.stale = False
        r = super().t_test().replace(" random tests", " tests")
        return r[:r.index("Next failure:\n") + 14] + r[r.index("First difference, in"):] if "Next failure:\n" in r else r      # not the specification again

    def t_why(self, signal=None, cycle=None, depth=4):
        self.tracer()
        if self.no_net:
            return f"error: no trace, Yosys cannot read this design ({self.no_net}). Use values, search and read."
        return super().t_why(signal, cycle, depth) or "nothing: this is before the first clock edge. Use a later cycle, or values."

    def other(self, file):
        t = P["texts"].get(file)
        if t is None:
            raise ValueError(f"no file {file}; the files are {', '.join(P['texts'])}")
        return t.splitlines()

    def t_search(self, pattern, file=None):
        if not file or file == FILE or file in split(self.text):
            return super().t_search(pattern)
        r = re.compile(pattern)
        return "\n".join(f"{i}: {l.strip()[:150]}" for i, l in enumerate(self.other(file), 1) if r.search(l)) [:6000] or "no match"

    def t_read(self, start, end=None, file=None):
        if not file or file == FILE or file in split(self.text):
            return super().t_read(start, end)
        a = max(1, int(start))
        return "\n".join(f"{i}: {l}" for i, l in enumerate(self.other(file), 1) if a <= i <= min(int(end or a + 60), a + 199))

    def t_edit(self, old, new, line=None):
        if "// ===== file:" in old + new:
            return "error: the lines that separate the files cannot be changed"
        self.before = self.text
        r = super().t_edit(old, new, line)
        self.stale = self.stale or r.startswith("edited")
        return r
