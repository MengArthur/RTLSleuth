"""Give the source meaningless signal names, so that an agent cannot use what it remembers about this well-known open-source CPU.

Comments and debug text are removed, internal signals and modules are renamed (n001, n002, ...), and so are the macros and
ports that contain the name of the CPU or of its coprocessor interface. Other ports, parameters and line numbers stay.
The agent sees and edits the renamed text; it is translated back before anything is compiled, traced or proven.
"""
import random
import re

from cpu import GOLDEN

WORD = re.compile(r"(?<![\w$`'])[A-Za-z_]\w*")


def _clean(text):
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    text = re.sub(r"`debug\(\$display\(.*\);\)", "", text)
    return re.sub(r'"[^"\n]*"', '""', text)


def _names():
    text = _clean(GOLDEN.read_text(encoding="utf-8"))
    ports = set()
    for m in re.finditer(r"\b(?:input|output)\b([^;)\n]*)", text):
        ports |= set(WORD.findall(m[1]))
    own = set()
    for m in re.finditer(r"\b(?:reg|wire|integer|localparam)\b([^;]*);", text):
        body = re.sub(r"\[[^\]]*\]|=[^,;]*", "", m[1])
        own |= set(WORD.findall(body))
    own |= set(re.findall(r"^module (\w+)", text, re.M))
    keep = ports | {"reg", "wire", "signed", "integer", "begin", "end", "if", "else"}
    own = sorted(n for n in own - keep if not n.isupper() and not n.startswith("rvfi_") and len(n) > 2)
    order = list(range(1, len(own) + 1))
    random.Random(7).shuffle(order)                       # the number must not reveal the alphabetical position
    return {n: f"n{k:03d}" for n, k in zip(own, order)}


NAMES = _names()
BACK = {v: k for k, v in NAMES.items()}


PARTS = [("PICORV32", "COREX"), ("picorv32", "corex"), ("PCPI", "XCOP"), ("pcpi", "xcop")]      # macros and ports that give the CPU away


def _parts(text, back=False):
    for a, b in PARTS:
        text = text.replace(b, a) if back else text.replace(a, b)
    return text


def _sub(text, table):
    return WORD.sub(lambda m: table.get(m[0], m[0]), text)


def hidden(text):
    return _parts(_sub(_clean(text), NAMES))


def words(text):
    """Translate the names in a tool answer. Messages of Icarus Verilog quote names as `name', which looks like a macro: change the quote first."""
    text = re.sub(r"`(\w+)'", r'"\1"', text)
    return _parts(_sub(text, {k: v for k, v in NAMES.items() if k not in ("input", "output")}))


def real(text):
    return _sub(_parts(text, back=True), BACK)
