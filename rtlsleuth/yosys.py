"""Yosys (the yowasp-yosys package) in a separate process: netlist export and equivalence proof."""
import json
import re
import sys
from pathlib import Path

from cpu import sh

PARAM = "chparam -set ENABLE_MUL 1 -set ENABLE_DIV 1 picorv32"


def run(script, cwd, timeout=600):
    """The package's own launcher .exe is avoided on purpose: antivirus programs ask about it on every run."""
    code = "import sys, yowasp_yosys; sys.exit(yowasp_yosys.run_yosys(sys.argv[1:]))"
    return sh([sys.executable, "-c", code, "-Q", "-p", script], cwd=str(cwd), timeout=timeout)


def netlist(rtl, workdir):
    """Word-level netlist of the whole CPU as a dict; every cell keeps its source line."""
    rtl, workdir = Path(rtl), Path(workdir)
    out = workdir / (rtl.stem + ".netlist.json")
    p = run(f"read_verilog -sv -DRISCV_FORMAL {rtl.name}; {PARAM}; hierarchy -top picorv32; proc -noopt; flatten; memory_collect; "
            f"write_json {out.name}", rtl.parent)
    made = rtl.parent / out.name
    if not made.exists():
        raise RuntimeError(p.stdout[-600:] + p.stderr[-600:])
    d = json.loads(made.read_text(encoding="utf-8"))["modules"]["picorv32"]
    made.unlink()
    return d


def design(rtl, top):
    """Word-level netlist of any design file."""
    rtl = Path(rtl)
    p = run(f"read_verilog -sv {rtl.name}; hierarchy -top {top}; proc -noopt; flatten; memory_collect; write_json net.json", rtl.parent)
    f = rtl.parent / "net.json"
    if not f.exists():
        raise RuntimeError("no netlist: " + (re.findall(r"ERROR: .*", p.stdout + p.stderr) or [p.stderr[-300:]])[0])
    d = json.loads(f.read_text(encoding="utf-8"))["modules"][top]
    f.unlink()
    return d


def prove(golden, fixed, workdir):
    """Is every register and output of the fixed CPU the same function as in the original? Works for any input, not only for
    the programs that were simulated. Returns {"proven": bool, "points": n, "unproven": [signal names]}."""
    w = Path(workdir)
    for name, f in (("gold", golden), ("gate", fixed)):
        (w / f"{name}.v").write_text(Path(f).read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    one = "read_verilog -sv {0}.v; " + PARAM + "; hierarchy -top picorv32; proc; flatten; memory_map; opt_clean; rename picorv32 {0}; design -stash {0}; "
    p = run(one.format("gold") + one.format("gate") + "design -copy-from gold -as gold gold; design -copy-from gate -as gate gate; "
            "equiv_make gold gate equiv; hierarchy -top equiv; opt_clean; equiv_simple -undef; equiv_status", w)
    m = re.search(r"Of those cells (\d+) are proven and (\d+) are unproven", p.stdout)
    if not m:
        raise RuntimeError(p.stdout[-600:] + p.stderr[-600:])
    names = sorted({re.sub(r"_gold$", "", n) for n in re.findall(r"Unproven \$equiv \S+: \\(\S+)", p.stdout)})
    return {"proven": m[2] == "0", "points": int(m[1]) + int(m[2]), "unproven": names}
