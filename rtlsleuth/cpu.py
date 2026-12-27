"""Build PicoRV32 with Icarus Verilog, run one program, compare every retired instruction with the reference model."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import rv32

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "third_party" / "picorv32" / "picorv32.v"
TB = HERE / "tb" / "tb.v"
_msys = Path("C:/msys64/mingw64/bin")
IVERILOG = shutil.which("iverilog") or str(_msys / "iverilog.exe")
VVP = shutil.which("vvp") or str(_msys / "vvp.exe")


def sh(cmd, **k):
    """subprocess.run that never opens a console window on Windows."""
    return subprocess.run(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, **k)


class CompileError(Exception):
    pass


def build(rtl, out):
    """Compile the CPU. Raises CompileError with the compiler's own messages."""
    p = sh([IVERILOG, "-g2005-sv", "-DRISCV_FORMAL", "-o", str(out), str(TB), str(rtl)], timeout=60)
    if p.returncode:
        raise CompileError("\n".join((p.stdout + p.stderr).replace(str(rtl), Path(rtl).name).splitlines()[:12]))
    return out


def simulate(vvp, prog, data, seed=1, vcd=None, most=100000):
    """List of retired records + how the run ended ('TRAP' is the normal end: the final ebreak)."""
    with tempfile.TemporaryDirectory() as d:
        words = rv32.assemble(prog)
        Path(d, "m.hex").write_text("\n".join(f"{w:08x}" for w in words) + f"\n@{rv32.DATA >> 2:x}\n" + "\n".join(f"{w:08x}" for w in data) + "\n")
        try:
            p = sh([VVP, "-n", str(vvp), "+hex=m.hex", f"+seed={seed}", f"+max={most}"] + (["+vcd"] if vcd else []), cwd=d, timeout=60)
        except subprocess.TimeoutExpired:
            return [], "TIMEOUT", 0
        if vcd:
            shutil.move(os.path.join(d, "wave.vcd"), vcd)
    rec, end, cyc = [], "NO END", 0
    for l in p.stdout.splitlines():
        f = l.split()
        if f and f[0] == "R":
            rec.append((int(f[1]), *f[2:]))
        elif f and f[0] in ("TRAP", "HANG", "LONG"):
            end, cyc = f[0], int(f[1])
    return rec, end, cyc


FIELDS = ("pc", "rd", "rd value", "store address", "store byte mask", "store data")


def compare(prog, rec, end, cyc, want):
    """First difference between the CPU and the reference, or None."""
    n = len(prog)
    lines, words = rv32.listing(prog), rv32.assemble(prog)
    for i, w in enumerate(want + [(4 * n, 0, 0, 0, 0, 0)]):
        if i >= len(rec):
            return {"index": i, "cycle": cyc, "field": "retire", "want": f"{w[0]:#x} to retire", "got": f"nothing ({end})", "insn": lines[w[0] >> 2],
                    "pc": w[0], "prev": lines[want[i - 1][0] >> 2] if i else ""}
        c, pc, insn, rd, val, ma, mm, md = rec[i]
        num = lambda s: int(s, 16) if set(s) <= set("0123456789abcdef") else s
        mask = num(mm)
        bits = sum(0xFF << 8 * k for k in range(4) if isinstance(mask, int) and mask >> k & 1)
        data = num(md)
        got = (num(pc), num(rd), num(val), num(ma) if mask else 0, mask, data & bits if isinstance(data, int) and mask else data if mask else 0)
        for name, a, b in zip(FIELDS, w, got):
            if a != b:
                h = lambda v: v if isinstance(v, str) else hex(v)
                ran = {} if num(insn) == words[w[0] >> 2] else {"executed": f"instruction word 0x{insn} instead of 0x{words[w[0] >> 2]:08x}"}
                return ran | {"index": i, "cycle": c, "field": name, "want": h(a), "got": h(b), "insn": lines[w[0] >> 2], "pc": w[0],
                        "prev": lines[want[i - 1][0] >> 2] if i else ""}
    return None


def check(vvp, prog, data, seed=1, vcd=None):
    want = rv32.run(prog, data)
    return compare(prog, *simulate(vvp, prog, data, seed, vcd, len(want) + 2), want)


if __name__ == "__main__":
    import sys
    import time
    from concurrent.futures import ThreadPoolExecutor
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    with tempfile.TemporaryDirectory() as d:
        v = build(sys.argv[2] if len(sys.argv) > 2 else GOLDEN, Path(d, "cpu.vvp"))
        t = time.time()
        with ThreadPoolExecutor(8) as ex:
            res = list(ex.map(lambda s: check(v, *rv32.generate(s), seed=s), range(n)))
        bad = [(s, r) for s, r in enumerate(res) if r]
        print(f"{n} programs, {len(bad)} mismatches, {time.time() - t:.1f}s")
        for s, r in bad[:5]:
            print(s, r)
