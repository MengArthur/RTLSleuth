"""tiny-gpu (github.com/adam-maj/tiny-gpu) as a debugging target. Nothing is injected here: the design is tested as published.

tiny-gpu: 2 cores x 4 threads, 8-bit data, 11 instructions, all threads of a block run in lock step. The repository has no licence, so its files
are not part of this project; `python gpu.py fetch` downloads them (commit in COMMIT).

Tests are random kernels. Only documented behaviour is used: no division by zero, comparisons only of values where signed and unsigned order agree,
all threads of a block take the same branch, and every address is written by one thread only. What is compared are the writes to data memory.
"""
import random
import re
import sys
import tempfile
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import cpu
import shrink

SRC = cpu.HERE / "third_party" / "tiny-gpu"
COMMIT = "02b6c2ce223f606051a6d3a35ca942fbb1dffde2"
FILES = ["gpu", "dispatch", "dcr", "controller", "core", "scheduler", "fetcher", "decoder", "registers", "alu", "lsu", "pc"]
TB = cpu.HERE / "tb" / "gpu_tb.v"


def fetch():
    SRC.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        if not (SRC / f"{f}.sv").exists():
            for attempt in range(8):
                try:
                    data = urllib.request.urlopen(f"https://raw.githubusercontent.com/adam-maj/tiny-gpu/{COMMIT}/src/{f}.sv", timeout=30).read()
                    (SRC / f"{f}.sv").write_bytes(data)
                    break
                except OSError as e:
                    if attempt == 7:
                        raise SystemExit(f"cannot download {f}.sv: {e}")


def convert(name, t):
    """Syntax only, line by line, so that Icarus Verilog and Yosys accept the files (the project itself uses the converter sv2v):
    unpacked port arrays become packed arrays, variables driven by an instance become wires, trailing commas go, `break` becomes a flag."""
    t = t.replace("\r", "")
    t = re.sub(r",(\s*(?://[^\n]*)?\n\s*\))", r"\1", t)                                              # trailing comma
    t = re.sub(r"\b(input|output) (reg|wire) (\[[^\]]+\]) (\w+)\s*(\[[^\]]+\])", r"\1 \2 \5\3 \4", t)
    t = re.sub(r"\binput reg\b", "input wire", t)
    if name in ("gpu", "core"):                                                                          # only instances drive these
        t = re.sub(r"^(\s*)(reg|wire) (\[[^\]]+\]) (\w+)\s*(\[[^\]]+\]);", r"\1\2 \5\3 \4;", t, flags=re.M)
        clocked = set(re.findall(r"^\s*(\w+)(?:\[\w+\])? <=", t, re.M))
        t = re.sub(r"^(\s*)reg ((?:\[[^\]]+\])* ?)(\w+);", lambda m: m[0] if m[3] in clocked else f"{m[1]}wire {m[2]}{m[3]};", t, flags=re.M)
        t = re.sub(r"\boutput reg\b", "output wire", t)
        for n, w in (("address", "DATA_MEM_ADDR_BITS"), ("data", "DATA_MEM_DATA_BITS")):                 # Yosys: no 2-D arrays inside a generate block
            t = re.sub(rf"(reg|wire) \[THREADS_PER_BLOCK-1:0\]\[{w}-1:0\] (core_lsu_\w+_{n});", rf"\1 [THREADS_PER_BLOCK*{w}-1:0] \2;", t)
            t = re.sub(rf"(core_lsu_\w+_{n})\[j\]", rf"\1[{w}*j +: {w}]", t)
    else:
        t = re.sub(r"^(\s*)reg (\[[^\]]+\]) (controller_state|current_consumer) (\[[^\]]+\]);", r"\1reg \4\2 \3;", t, flags=re.M)
    if name == "scheduler":
        t = t.replace("reg any_lsu_waiting = 1'b0;", "any_lsu_waiting = 1'b0;").replace("break;", "").replace("    always @(posedge clk) begin ", "    reg any_lsu_waiting; always @(posedge clk) begin ", 1)
    if name == "controller":
        t = t.replace("for (int j = 0; j < NUM_CONSUMERS; j = j + 1) begin ", "picked = 0; for (int j = 0; j < NUM_CONSUMERS; j = j + 1) if (!picked) begin ")
        t = t.replace("break;", "picked = 1;").replace("    always @(posedge clk) begin", "    reg picked; always @(posedge clk) begin", 1)
    return t


def original():
    """All files in one text; a comment line before each file keeps its name."""
    return "".join(f"// ==== {f}.sv ====\n{convert(f, (SRC / f'{f}.sv').read_text(encoding='utf-8')).rstrip()}\n" for f in FILES)


# ---------------------------------------------------------------------------------------------- instruction set
OPS = {"NOP": 0, "BR": 1, "CMP": 2, "ADD": 3, "SUB": 4, "MUL": 5, "DIV": 6, "LDR": 7, "STR": 8, "CONST": 9, "RET": 15}
BLOCK, DIM, THREAD = 13, 14, 15
NAMES = {13: "%blockIdx", 14: "%blockDim", 15: "%threadIdx"}
READ_ONLY = 64                      # data memory 0..63 is input, results go above


@dataclass(frozen=True)
class Ins:
    uid: int
    op: str
    rd: int = 0
    rs: int = 0
    rt: int = 0
    imm: int = 0
    to: int = -1
    nzp: int = 0                    # 4 = n, 2 = z, 1 = p


@dataclass(frozen=True)
class Test:
    prog: tuple
    data: tuple
    threads: int


def address(prog, uid):
    return next((i for i, p in enumerate(prog) if p.uid >= uid), len(prog))


def assemble(prog):
    out = []
    for p in prog:
        w = OPS[p.op] << 12
        w |= p.nzp << 9 | address(prog, p.to) if p.op == "BR" else p.rd << 8 | (p.imm if p.op == "CONST" else p.rs << 4 | p.rt)
        out.append(w)
    return out + [0xF000]


def listing(prog):
    r = lambda n: NAMES.get(n, f"R{n}")
    out = []
    for i, p in enumerate(prog):
        t = {"NOP": "NOP", "BR": f"BR{''.join(c for c, b in zip('nzp', (4, 2, 1)) if p.nzp & b)} {address(prog, p.to)}", "CMP": f"CMP {r(p.rs)}, {r(p.rt)}",
             "LDR": f"LDR {r(p.rd)}, {r(p.rs)}", "STR": f"STR {r(p.rs)}, {r(p.rt)}", "CONST": f"CONST {r(p.rd)}, #{p.imm}"}.get(p.op) or f"{p.op} {r(p.rd)}, {r(p.rs)}, {r(p.rt)}"
        out.append(f"{i:3d}: {t}")
    return out + [f"{len(prog):3d}: RET"]


class BadProgram(Exception):
    pass


def reference(t, limit=600, strict=True):
    """Each thread on its own: [(address, value, thread, pc)] in program order. Threads of a block must take the same branches."""
    writes, paths = [], {}
    for th in range(t.threads):
        x = [0] * 13 + [th // 4, 4, th % 4]
        pc, n, nzp, path = 0, 0, 0, []
        while pc < len(t.prog):
            p = t.prog[pc]
            n += 1
            if n > limit:
                raise BadProgram("endless")
            a, b, nxt, v = x[p.rs], x[p.rt], pc + 1, None
            if p.op == "BR":
                if nzp & p.nzp:
                    nxt = address(t.prog, p.to)
                path.append(nxt)
            elif p.op == "CMP":
                if a > 127 or b > 127:
                    raise BadProgram("signed or unsigned order")
                nzp = 4 if a < b else 2 if a == b else 1
            elif p.op == "DIV":
                if b == 0 or a > 127 or b > 127:
                    raise BadProgram("division")
                v = a // b
            elif p.op in ("ADD", "SUB", "MUL"):
                v = {"ADD": a + b, "SUB": a - b, "MUL": a * b}[p.op] & 255
            elif p.op == "CONST":
                v = p.imm
            elif p.op == "LDR":
                if strict and a >= READ_ONLY:
                    raise BadProgram("reads a result")
                v = t.data[a] if a < len(t.data) else 0
            elif p.op == "STR":
                if strict and a < READ_ONLY:
                    raise BadProgram("writes an input")
                writes.append((a, b, th, pc))
            if v is not None and p.rd < 13:
                x[p.rd] = v
            pc = nxt
        if paths.setdefault(th // 4, path) != path:
            raise BadProgram("threads take different branches")
    owner = {}
    for a, _, th, _ in writes:
        if owner.setdefault(a, th) != th:
            raise BadProgram("two threads write one address")
    return writes


def generate(seed, n=40):
    for k in range(200):
        t = _generate(random.Random(f"gpu/{seed}/{k}"), n)
        try:
            if reference(t):
                return t
        except BadProgram:
            pass
    raise RuntimeError("no usable kernel")


def _generate(g, n):
    out, slot = [], 0

    def put(op, **k):
        out.append(Ins(len(out), op, **k))

    # R0 = number of the thread, R12 = 1, R11 = scratch address, R10 = loop counter, R9 = loop end, R8 / R7 = compared values
    put("MUL", rd=0, rs=BLOCK, rt=DIM)
    put("ADD", rd=0, rs=0, rt=THREAD)
    put("CONST", rd=12, imm=1)
    for r in range(1, 5):
        put("CONST", rd=r, imm=g.choice([0, 1, 2, 127, 128, 255, g.randrange(256)]))
    reg = lambda: g.choice([0, 1, 2, 3, 4, 5, 6, BLOCK, THREAD])
    small = lambda: g.choice([1, 2, 3, 7, 126, 127, g.randrange(1, 128)])

    def store():
        nonlocal slot
        put("CONST", rd=11, imm=READ_ONLY + 16 * (slot % 12))
        put("ADD", rd=11, rs=11, rt=0)
        put("STR", rs=11, rt=reg())
        slot += 1

    def simple():
        k = g.random()
        if k < .5:
            put(g.choice(["ADD", "SUB", "MUL"]), rd=g.randrange(1, 7), rs=reg(), rt=reg())
        elif k < .6:
            put("CONST", rd=8, imm=g.randrange(128))
            put("CONST", rd=7, imm=small())
            put("DIV", rd=g.randrange(1, 7), rs=8, rt=7)
        elif k < .75:
            put("CONST", rd=11, imm=g.randrange(READ_ONLY - 16))
            put("ADD", rd=11, rs=11, rt=0)
            put("LDR", rd=g.randrange(1, 7), rs=11)
        elif k < .8:
            put("NOP")
        else:
            store()
    while len(out) < n:
        k = g.random()
        if k < .75:
            simple()
        elif k < .92:                                     # skip forward
            a = small()
            put("CONST", rd=8, imm=a)
            put("CONST", rd=7, imm=g.choice([a, small(), max(0, a - 1)]))
            put("CMP", rs=8, rt=7)
            at = len(out)
            put("BR", nzp=g.randrange(1, 8))
            for _ in range(g.randrange(1, 3)):
                simple()
            out[at] = replace(out[at], to=len(out))
        else:                                             # loop while R10 < R9
            put("CONST", rd=10, imm=0)
            put("CONST", rd=9, imm=g.randrange(2, 5))
            top = len(out)
            for _ in range(g.randrange(1, 3)):
                simple()
            put("ADD", rd=10, rs=10, rt=12)
            put("CMP", rs=10, rt=9)
            put("BR", nzp=4, to=top)
    store()
    return Test(tuple(out), tuple(g.randrange(128) for _ in range(READ_ONLY)), g.randrange(1, 17))


# ---------------------------------------------------------------------------------------------- simulation
def build(text, d):
    """Compile the design (one text). Returns the program to run."""
    f, out = Path(d, "gpu.sv"), Path(d, "gpu.vvp")
    f.write_text(text, encoding="utf-8", newline="\n")
    p = cpu.sh([cpu.IVERILOG, "-g2012", "-o", str(out), str(TB), str(f)], timeout=60)
    if p.returncode:
        raise cpu.CompileError("\n".join((p.stdout + p.stderr).replace(str(f), "gpu.sv").splitlines()[:12]))
    return out


def check(vvp, t, seed=1, vcd=None, strict=True):
    """First difference to the reference, or None."""
    want = reference(t, strict=strict)
    words = assemble(t.prog)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        Path(d, "p.hex").write_text("\n".join(f"{w:04x}" for w in words + [0xF000] * (256 - len(words))))
        Path(d, "d.hex").write_text("\n".join(f"{w:02x}" for w in list(t.data) + [0] * (256 - len(t.data))))
        p = cpu.sh([cpu.VVP, "-n", str(vvp), f"+threads={t.threads}", f"+seed={seed}"] + (["+vcd"] if vcd else []), cwd=d, timeout=120)
        if vcd:
            Path(d, "wave.vcd").replace(vcd)
    got, end, last = defaultdict(list), "NO END", 0
    for l in p.stdout.splitlines():
        f = l.split()
        if f and f[0] == "W":
            got[int(f[3], 16) if "x" not in f[3] else f[3]].append((int(f[1]), int(f[2]), f[4]))
        elif f and f[0] in ("DONE", "HANG"):
            end, last = f[0], int(f[1])
            state = f[2:]
    lines, exp, bad = listing(t.prog), defaultdict(list), []
    for a, v, th, pc in want:
        exp[a].append((v, th, pc))
    for a, vs in got.items():
        for i, (cyc, ch, val) in enumerate(vs):
            if a not in exp or i >= len(exp[a]):
                bad.append({"cycle": cyc, "channel": ch, "field": "store address", "want": "no such write", "got": f"mem[{a}] = {val}", "thread": None, "insn": ""})
                break
            v, th, pc = exp[a][i]
            if val != f"{v:02x}":
                bad.append({"cycle": cyc, "channel": ch, "field": "store data", "want": hex(v), "got": "0x" + val, "thread": th, "insn": lines[pc].strip(), "address": a})
                break
    if bad:
        return min(bad, key=lambda b: b["cycle"])
    if end != "DONE":
        return {"cycle": last, "channel": 0, "field": "hang", "want": "the kernel to finish", "got": f"no progress ({' '.join(state) if end == 'HANG' else end})", "thread": None, "insn": ""}
    for a, vs in exp.items():
        if len(got.get(a, [])) < len(vs):
            v, th, pc = vs[len(got.get(a, []))]
            return {"cycle": last, "channel": 0, "field": "missing store", "want": f"mem[{a}] = {v:#x}", "got": "nothing", "thread": th, "insn": lines[pc].strip()}
    return None


def size(t):
    return len(t.prog)


def smaller(t):
    """Candidates that are simpler than t, most promising first."""
    n = len(t.prog)
    k = max(1, n // 2)
    while k:
        yield from (replace(t, prog=t.prog[:i] + t.prog[i + k:]) for i in range(0, n, k))
        k //= 2
    yield from (replace(t, threads=x) for x in (1, 2, 4, t.threads - 1) if 0 < x < t.threads)
    for i, p in enumerate(t.prog):
        if p.op == "CONST" and p.rd not in (11,):
            yield from (replace(t, prog=t.prog[:i] + (replace(p, imm=v),) + t.prog[i + 1:]) for v in (0, 1) if v < p.imm)


def describe(t):
    used = sorted({a for a in range(READ_ONLY) if t.data[a]}) if any(p.op == "LDR" for p in t.prog) else []
    return [f"Kernel with {t.threads} threads ({len(t.prog)} instructions; blocks of 4 threads run on 2 cores; data memory 0 to 63 is input"
            + (", mem[i] = " + " ".join(str(v) for v in t.data) if used else "") + "):", *listing(t.prog)]


START = {"store data": lambda d: ("data_mem_write_data", 8 * d["channel"], 8 * d["channel"] + 7, d["cycle"]),
         "store address": lambda d: ("data_mem_write_address", 8 * d["channel"], 8 * d["channel"] + 7, d["cycle"]),
         "hang": lambda d: ("cores[0].core_instance.current_pc", 0, 7, d["cycle"]), "missing store": lambda d: ("dispatch_instance.done", 0, 0, d["cycle"])}
TOP, FILE = "gpu", "gpu.sv"
SPEC = ("tiny-gpu, an open-source GPU (SystemVerilog, all modules in the file gpu.sv): 2 cores, 4 threads per block, 8-bit registers R0 to R12 plus read-only "
        "%blockIdx, %blockDim, %threadIdx. The last block may have fewer than 4 threads. CMP rs, rt sets N if rs < rt, Z if equal, P if rs > rt; "
        "BRnzp jumps if one of the named flags is set; the instruction bits 11, 10, 9 are n, z, p. ADD, SUB, MUL, DIV, LDR rd = mem[rs], STR mem[rs] = rt, "
        "CONST, NOP, RET. All threads of a block take the same branches in these tests.")


if __name__ == "__main__":
    if sys.argv[1:] == ["fetch"]:
        fetch()
        sys.exit()
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, ThreadPoolExecutor(shrink.WORKERS) as ex:
        v = build(Path(sys.argv[2]).read_text(encoding="utf-8") if len(sys.argv) > 2 else original(), d)
        res = list(ex.map(lambda s: check(v, generate(s), s), range(n)))
        kinds = defaultdict(list)
        for s, r in enumerate(res):
            kinds[r["field"] if r else "pass"].append(s)
        for k, v in kinds.items():
            print(f"{len(v):4d} {k}   e.g. seed {v[0]}: {res[v[0]]}")
