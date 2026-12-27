"""RV32IM in one file: assembler, disassembler, reference model and constrained-random program generator.

A program is a list of Ins. Branches point at another instruction (by uid), not at an address, so instructions can be
deleted (see shrink.py) and the program still assembles.
"""
import random
from dataclasses import dataclass, replace

M32 = 0xFFFFFFFF
R = {"add": (0, 0), "sub": (0, 32), "sll": (1, 0), "slt": (2, 0), "sltu": (3, 0), "xor": (4, 0), "srl": (5, 0), "sra": (5, 32),
     "or": (6, 0), "and": (7, 0), "mul": (0, 1), "mulh": (1, 1), "mulhsu": (2, 1), "mulhu": (3, 1), "div": (4, 1), "divu": (5, 1),
     "rem": (6, 1), "remu": (7, 1)}
I = {"addi": 0, "slti": 2, "sltiu": 3, "xori": 4, "ori": 6, "andi": 7}
SH = {"slli": (1, 0), "srli": (5, 0), "srai": (5, 32)}
LD = {"lb": 0, "lh": 1, "lw": 2, "lbu": 4, "lhu": 5}
ST = {"sb": 0, "sh": 1, "sw": 2}
BR = {"beq": 0, "bne": 1, "blt": 4, "bge": 5, "bltu": 6, "bgeu": 7}
DATA, DATA_WORDS = 0x1000, 64          # data area of the test programs
BASE, LINK, CTR = 31, 29, 30           # registers the generator keeps for itself


@dataclass(frozen=True)
class Ins:
    uid: int
    op: str
    rd: int = 0
    rs1: int = 0
    rs2: int = 0
    imm: int = 0
    to: int = -1        # uid of the branch / jump target
    rel: int = -1       # jalr only: uid of the auipc that made its base address


def s32(x):
    x &= M32
    return x - (1 << 32) if x >> 31 else x


def layout(prog):
    """uid -> address, for deleted uids the address of the next instruction that is still there."""
    addr, uids = {}, [p.uid for p in prog]
    top = max(uids, default=0) + 8
    nxt, k = 4 * len(prog), len(prog) - 1
    for u in range(top, -1, -1):
        while k >= 0 and uids[k] >= u:
            nxt = 4 * k
            k -= 1
        addr[u] = nxt
    return addr


def offset(p, i, addr):
    if p.to < 0:
        return p.imm
    return addr[p.to] - (addr[p.rel] if p.op == "jalr" else 4 * i)


def encode(p, imm):
    rd, f1, f2, u = p.rd << 7, p.rs1 << 15, p.rs2 << 20, imm & M32
    if p.op in R:
        f3, f7 = R[p.op]
        return f7 << 25 | f2 | f1 | f3 << 12 | rd | 0x33
    if p.op in I:
        return (u & 0xFFF) << 20 | f1 | I[p.op] << 12 | rd | 0x13
    if p.op in SH:
        f3, f7 = SH[p.op]
        return f7 << 25 | (u & 31) << 20 | f1 | f3 << 12 | rd | 0x13
    if p.op in LD:
        return (u & 0xFFF) << 20 | f1 | LD[p.op] << 12 | rd | 0x03
    if p.op in ST:
        return (u >> 5 & 127) << 25 | f2 | f1 | ST[p.op] << 12 | (u & 31) << 7 | 0x23
    if p.op in BR:
        return (u >> 12 & 1) << 31 | (u >> 5 & 63) << 25 | f2 | f1 | BR[p.op] << 12 | (u >> 1 & 15) << 8 | (u >> 11 & 1) << 7 | 0x63
    if p.op == "lui" or p.op == "auipc":
        return (u & 0xFFFFF) << 12 | rd | (0x37 if p.op == "lui" else 0x17)
    if p.op == "jal":
        return (u >> 20 & 1) << 31 | (u >> 1 & 1023) << 21 | (u >> 11 & 1) << 20 | (u >> 12 & 255) << 12 | rd | 0x6F
    if p.op == "jalr":
        return (u & 0xFFF) << 20 | f1 | rd | 0x67
    if p.op == "ebreak":
        return 0x00100073
    raise ValueError(p.op)


def assemble(prog):
    a = layout(prog)
    return [encode(p, offset(p, i, a)) for i, p in enumerate(prog)] + [0x00100073]


def text(p, i, addr):
    o = offset(p, i, addr)
    if p.op in R:
        return f"{p.op} x{p.rd}, x{p.rs1}, x{p.rs2}"
    if p.op in I or p.op in SH:
        return f"{p.op} x{p.rd}, x{p.rs1}, {o}"
    if p.op in LD:
        return f"{p.op} x{p.rd}, {o}(x{p.rs1})"
    if p.op in ST:
        return f"{p.op} x{p.rs2}, {o}(x{p.rs1})"
    if p.op in BR:
        return f"{p.op} x{p.rs1}, x{p.rs2}, 0x{(4 * i + o) & M32:x}"
    if p.op in ("lui", "auipc"):
        return f"{p.op} x{p.rd}, 0x{o & 0xFFFFF:x}"
    if p.op == "jal":
        return f"jal x{p.rd}, 0x{(4 * i + o) & M32:x}"
    return f"jalr x{p.rd}, {o}(x{p.rs1})" if p.op == "jalr" else p.op


def listing(prog):
    a = layout(prog)
    return [f"{4 * i:4x}: {text(p, i, a)}" for i, p in enumerate(prog)] + [f"{4 * len(prog):4x}: ebreak"]


def alu(op, a, b):
    sa, sb = s32(a), s32(b)
    if op == "add": return a + b
    if op == "sub": return a - b
    if op == "sll": return a << (b & 31)
    if op == "slt": return int(sa < sb)
    if op == "sltu": return int(a < b)
    if op == "xor": return a ^ b
    if op == "srl": return a >> (b & 31)
    if op == "sra": return sa >> (b & 31)
    if op == "or": return a | b
    if op == "and": return a & b
    if op == "mul": return a * b
    if op == "mulh": return (sa * sb) >> 32
    if op == "mulhsu": return (sa * b) >> 32
    if op == "mulhu": return (a * b) >> 32
    if op == "divu": return a // b if b else M32
    if op == "remu": return a % b if b else a
    if op == "div":
        return M32 if b == 0 else (abs(sa) // abs(sb)) * (1 if (sa < 0) == (sb < 0) else -1)
    if op == "rem":
        return a if b == 0 else (abs(sa) % abs(sb)) * (-1 if sa < 0 else 1)
    raise ValueError(op)


class BadProgram(Exception):
    """The program leaves its own code or never ends: not a usable test."""


def run(prog, data, limit=3000):
    """Reference model. Returns one record per executed instruction:
    (pc, rd, rd value, store address, store byte mask, store data); fields that do not apply are 0."""
    x, mem, out = [0] * 32, dict(enumerate(data)), []
    addr = layout(prog)
    pc = 0
    while True:
        i = pc >> 2
        if pc & 3 or not 0 <= i <= len(prog) or len(out) > limit:
            raise BadProgram(hex(pc))
        if i == len(prog):
            return out
        p, npc, v, st = prog[i], pc + 4, None, (0, 0, 0)
        o = offset(p, i, addr)
        a, b = x[p.rs1], x[p.rs2]
        if p.op in R:
            v = alu(p.op, a, b)
        elif p.op in I or p.op in SH:
            v = alu({"addi": "add", "slti": "slt", "sltiu": "sltu", "xori": "xor", "ori": "or", "andi": "and", "slli": "sll",
                     "srli": "srl", "srai": "sra"}[p.op], a, o & M32)
        elif p.op == "lui":
            v = o << 12
        elif p.op == "auipc":
            v = pc + (o << 12)
        elif p.op == "jal":
            v, npc = pc + 4, pc + o
        elif p.op == "jalr":
            v, npc = pc + 4, (a + o) & M32 & ~1
        elif p.op in BR:
            sa, sb = s32(a), s32(b)
            if {"beq": a == b, "bne": a != b, "blt": sa < sb, "bge": sa >= sb, "bltu": a < b, "bgeu": a >= b}[p.op]:
                npc = pc + o
        elif p.op in LD or p.op in ST:
            ea = (a + o) & M32
            size = {"b": 1, "h": 2, "w": 4}[p.op[1]]
            w, sh = (ea - DATA) >> 2, 8 * (ea & 3)
            if ea % size or not 0 <= w < len(data):
                raise BadProgram(f"address {ea:#x}")
            if p.op in LD:
                v = mem[w] >> sh & ((1 << 8 * size) - 1)
                if p.op in ("lb", "lh") and v >> (8 * size - 1):
                    v -= 1 << 8 * size
            else:
                mask = ((1 << 8 * size) - 1) << sh
                mem[w] = mem[w] & ~mask | b << sh & mask
                st = (ea & ~3, ((1 << size) - 1) << (ea & 3), b << sh & mask)
        rd = p.rd if v is not None else 0
        if rd:
            x[rd] = v & M32
        out.append((pc, rd, x[rd], *st))
        pc = npc


CORNER = [0, 1, 2, 3, 0x7F, 0x80, 0xFF, 0x7FFF, 0x8000, 0xFFFF, 0x7FFFFFFF, 0x80000000, 0x80000001, M32, M32 - 1, 0xAAAAAAAA]


def generate(seed, n=120):
    """A constrained-random program that always ends, plus its initial data. (A branch can jump into a loop past its counter;
    such a program would run for ever, so it is thrown away and the next one is taken.)"""
    for k in range(50):
        prog, data = _generate(f"{seed}/{k}", n)
        try:
            run(prog, data)
            return prog, data
        except BadProgram:
            pass
    raise RuntimeError("no usable program")


def _generate(seed, n):
    g = random.Random(seed)
    out, uid = [], 0

    def put(op, **k):
        nonlocal uid
        out.append(Ins(uid, op, **k))
        uid += 1

    val = lambda: g.choice(CORNER) if g.random() < .5 else g.getrandbits(32)
    reg = lambda: g.randrange(0, 16)
    put("lui", rd=BASE, imm=DATA >> 12)
    for r in range(1, 16):
        v = val()
        put("lui", rd=r, imm=(v + 0x800) >> 12 & 0xFFFFF)
        put("addi", rd=r, rs1=r, imm=s32(v << 20) >> 20)
    start = uid
    while uid < start + n:
        k = g.random()
        if k < .30:
            put(g.choice(list(R)[:10]), rd=reg(), rs1=reg(), rs2=reg())
        elif k < .42:
            put(g.choice(list(R)[10:]), rd=reg(), rs1=reg(), rs2=reg())
        elif k < .56:
            put(g.choice(list(I)), rd=reg(), rs1=reg(), imm=g.choice([-2048, -1, 0, 1, 2047, g.randrange(-2048, 2048)]))
        elif k < .63:
            put(g.choice(list(SH)), rd=reg(), rs1=reg(), imm=g.randrange(32))
        elif k < .83:
            op = g.choice(list(LD) + list(ST) * 2)
            size = {"b": 1, "h": 2, "w": 4}[op[1]]
            imm = g.randrange(0, 32, size) if g.random() < .7 else g.randrange(0, 4 * DATA_WORDS, size)
            put(op, rs1=BASE, imm=imm, **({"rd": reg()} if op in LD else {"rs2": reg()}))
        elif k < .85:
            put(g.choice(["lui", "auipc"]), rd=reg(), imm=g.getrandbits(20))
        elif k < .94:
            put(g.choice(list(BR)), rs1=reg(), rs2=reg(), to=uid + g.randrange(2, 7))
        elif k < .96:
            put("jal", rd=reg(), to=uid + g.randrange(2, 5))
        elif k < .98:
            put("auipc", rd=LINK, imm=0)
            put("jalr", rd=reg(), rs1=LINK, to=uid + g.randrange(2, 5), rel=uid - 1)
        else:
            put("addi", rd=CTR, imm=g.randrange(2, 5))
            top = uid
            for _ in range(g.randrange(2, 5)):
                put(g.choice(list(R)), rd=reg(), rs1=reg(), rs2=reg())
            put("addi", rd=CTR, rs1=CTR, imm=-1)
            put("bne", rs1=CTR, rs2=0, to=top)
    return out, [val() for _ in range(DATA_WORDS)]
