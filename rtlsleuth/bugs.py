"""The injected bugs: each one replaces one piece of text in the original picorv32.v.
bugs.json = first set. bugs2.json = second set, written after the tools and the skill were finished, for a clean check."""
import json

from cpu import GOLDEN, HERE

FIRST, SECOND = ([b["id"] for b in json.loads((HERE / f).read_text(encoding="utf-8"))] for f in ("bugs.json", "bugs2.json"))
BUGS = {b["id"]: b for f in ("bugs.json", "bugs2.json") for b in json.loads((HERE / f).read_text(encoding="utf-8"))}


def inject(*ids):
    src = GOLDEN.read_text(encoding="utf-8")
    for i in ids:
        assert BUGS[i]["old"] in src, i
        src = src.replace(BUGS[i]["old"], BUGS[i]["new"], 1)      # the first match; the file also has a fast multiplier that is not used
    return src
