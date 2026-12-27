"""npu/npu.v, our own 8x8 systolic array for int8 matrix products, as a debugging target. 18 bugs can be injected.

A test is a list of jobs (matrices A and B, bias, requantisation parameters). The jobs run back to back on one NPU without a reset, and every
output row is compared with the reference model below.     python npu.py check   prints how well tests, shrinking and proofs work.
"""
import random
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from itertools import chain, islice
from pathlib import Path

import cpu
import shrink
import yosys

GOLDEN = cpu.HERE / "npu" / "npu.v"
TB = cpu.HERE / "tb" / "npu_tb.v"
TOP, FILE = "npu", "npu.v"
BATCH = 32
SPEC = """An NPU for int8 matrix products (Verilog, all modules in the file npu.v): an output-stationary 8x8 systolic array.
One job multiplies A (8 rows, K columns) by B (K rows, 8 columns), K = 1 to 16, and turns the sums into int8:
  sum[r][c] = A[r][0]*B[0][c] + ... + A[r][K-1]*B[K-1][c] + bias[c]      A, B: int8; bias: int16, one value per output column; no overflow anywhere
  q[r][c]   = floor(sum * mult / 2^shift + 1/2)                          mult: unsigned 8 bits; shift: 0 to 20 (0: no rounding); the sign is kept
  out[r][c] = q + zp, limited to -128 ... 127, or to zp ... 127 if relu = 1        zp: int8. The limit is applied after zp was added.
Buffers are written while busy = 0 (wr_en, wr_sel, wr_addr, wr_data[63:0]). Byte i of a word is bits 8*i+7 : 8*i.
  wr_sel 0: A, word k = column k of A, byte r = row r.   wr_sel 1: B, word k = row k of B, byte c = column c.
  wr_sel 2: bias, word 0 = columns 0 to 3, word 1 = columns 4 to 7, 16 bits each, lowest column in the lowest bits.
  Words that the job does not use (k >= K) contain arbitrary values and must not have any influence.
start = 1 for one cycle starts a job. cfg_k, cfg_mult, cfg_shift, cfg_zp and cfg_relu are valid only in that cycle and change right after it.
busy is 1 from the next cycle until the result has left. The result is eight rows, row 0 first, each exactly once: out_valid = 1, out_row = r,
out_data byte c = out[r][c]. A job must not depend on earlier jobs. How many cycles a job takes is not specified, but it must end.
Timing of the array: A[r][k] and B[k][c] must reach PE (r, c) in the same cycle, so row r and column c enter r and c cycles late. When all sums are
complete they move up one row per cycle; the lane of column c takes them from row 0."""


class BadProgram(Exception):
    """Part of the interface of a target; every NPU test that generate() and smaller() make is valid."""


@dataclass(frozen=True)
class Job:
    a: tuple                        # 8 rows of K values
    b: tuple                        # K rows of 8 values
    bias: tuple
    mult: int
    shift: int
    zp: int
    relu: int

    @property
    def k(self):
        return len(self.b)


@dataclass(frozen=True)
class Test:
    jobs: tuple


# ---------------------------------------------------------------------------------------------- reference model
def sums(j):
    return [[sum(j.a[r][k] * j.b[k][c] for k in range(j.k)) + j.bias[c] for c in range(8)] for r in range(8)]


def reference(j):
    """The 8 x 8 result of one job."""
    half = 1 << j.shift >> 1
    low = j.zp if j.relu else -128
    return [[max(low, min(127, (s * j.mult + half >> j.shift) + j.zp)) for s in row] for row in sums(j)]


# ---------------------------------------------------------------------------------------------- random tests
def generate(seed):
    g = random.Random(f"npu/{seed}")
    return Test(tuple(_job(g) for _ in range(g.randrange(1, 5))))


def _job(g):
    k = g.choice([1, 2, 3, 8, 9, 16, g.randrange(1, 17), g.randrange(9, 17)])
    kind = g.choice(["any", "any", "corner", "small", "small", "extreme"])
    value = {"any": lambda: g.randrange(-128, 128), "corner": lambda: g.choice([-128, -127, -1, 0, 1, 126, 127, g.randrange(-128, 128)]),
             "small": lambda: g.choice([0, 0, 0, 1, -1, 2, -3]), "extreme": lambda: 0}[kind]
    a = [[value() for _ in range(k)] for _ in range(8)]
    b = [[value() for _ in range(8)] for _ in range(k)]
    if kind == "extreme":                                    # constant rows and columns: the largest sums
        rows, cols = ([g.choice([-128, 127, g.randrange(-128, 128)]) for _ in range(8)] for _ in range(2))
        a, b = [[v] * k for v in rows], [list(cols) for _ in range(k)]
    if kind == "small":
        bias = [g.randrange(-9, 10) for _ in range(8)]
    else:
        bias = [g.choice([0, -32768, 32767, g.randrange(-32768, 32768), g.randrange(-500, 500)]) for _ in range(8)]
    mult = g.choice([1, 2, 3, 5] if kind == "small" and g.random() < .7 else [1, 127, 128, 255, g.randrange(1, 256), g.randrange(128, 256)])
    zp = g.choice([0, 1, -1, -128, 127] + [g.randrange(-50, 51) for _ in range(10)])
    j = Job(tuple(map(tuple, a)), tuple(map(tuple, b)), tuple(bias), mult, 0, zp, int(g.random() < .4))
    peak, limit = max(abs(s) for row in sums(j) for s in row) * mult, g.choice([60, 100, 130, 200, 400])
    return replace(j, shift=next((s for s in range(20) if peak >> s <= limit), 20))        # most results fit into int8, some do not


# ---------------------------------------------------------------------------------------------- simulation
def build(text, d):
    """Compile the design (one text). Returns the program to run."""
    f, out = Path(d, FILE), Path(d, "npu.vvp")
    f.write_text(text, encoding="utf-8", newline="\n")
    p = cpu.sh([cpu.IVERILOG, "-g2012", "-o", str(out), str(TB), str(f)], timeout=60)
    if p.returncode:
        raise cpu.CompileError("\n".join((p.stdout + p.stderr).replace(str(f), FILE).splitlines()[:12]))
    return out


def commands(t, seed):
    """The command file of the testbench: {operation, address, 64 bits of data} per line."""
    g = random.Random(seed)
    pack = lambda values, bits: sum((v & (1 << bits) - 1) << bits * i for i, v in enumerate(values))
    out = [(4, 0, seed)]
    out += [(op, i, g.getrandbits(64)) for op, n in ((0, 16), (1, 16), (2, 2)) for i in range(n)]       # unknown contents after power-up
    for j in t.jobs:
        out += [(0, k, pack([row[k] for row in j.a], 8)) for k in range(j.k)]
        out += [(1, k, pack(j.b[k], 8)) for k in range(j.k)]
        out += [(2, i, pack(j.bias[4 * i:4 * i + 4], 16)) for i in range(2)]
        out.append((3, 0, j.k << 22 | j.mult << 14 | j.shift << 9 | (j.zp & 255) << 1 | j.relu))
    return "".join(f"{op:x}{i:x}{data:016x}\n" for op, i, data in out + [(5, 0, 0)])


def check(vvp, t, seed=1, vcd=None):
    """First difference to the reference, or None."""
    return check_many(vvp, [t], [seed], vcd)[0]


def check_many(vvp, tests, seeds, vcd=None):
    """The same for up to BATCH tests in one simulation: starting the simulator takes longer than running a test."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        Path(d, "c.hex").write_text("".join(map(commands, tests, seeds)) + "f" * 18)
        p = cpu.sh([cpu.VVP, "-n", str(vvp)] + (["+vcd"] if vcd else []), cwd=d, timeout=120)
        if vcd:
            Path(d, "wave.vcd").replace(vcd)
    return [compare(t, out) for t, out in zip(tests, p.stdout.split("TEST\n")[1:], strict=True)]


def compare(t, out):
    want = [(n, r, row) for n, j in enumerate(t.jobs) for r, row in enumerate(reference(j))]
    got, end, last = [], "NO END", 0
    for f in map(str.split, out.splitlines()):
        if f and f[0] == "O":
            got.append(f[1:])
        elif f and f[0] in ("DONE", "HANG"):
            end, last = f[0], int(f[1])
    show = lambda v: f"{v} (0x{v & 255:02x})"
    for i, (cyc, n, r, data) in enumerate(got):
        diff = {"cycle": int(cyc), "job": int(n)}
        if i >= len(want) or want[i][0] != int(n):
            return diff | {"field": "output order", "want": "no more rows", "got": f"row {r}", "row": None, "column": None, "k": t.jobs[int(n)].k}
        _, row, values = want[i]
        diff |= {"row": row, "k": t.jobs[int(n)].k}
        if r != str(row):
            return diff | {"field": "output order", "want": f"row {row}", "got": f"row {r}", "column": None}
        for c, v in enumerate(values):
            h = data[14 - 2 * c:16 - 2 * c]
            if h != f"{v & 255:02x}":
                return diff | {"field": "output", "want": show(v), "column": c,
                               "got": "0x" + h if set(h) & set("xz") else show((int(h, 16) ^ 128) - 128)}
    if end != "DONE" or len(got) < len(want):
        n, row, _ = want[min(len(got), len(want) - 1)]
        return {"cycle": last, "field": "hang", "want": "the job to finish", "got": f"{len(got) - 8 * n} of 8 rows, busy or waiting for 300 cycles ({end})",
                "job": n, "row": row, "column": None, "k": t.jobs[n].k}
    return None


# ---------------------------------------------------------------------------------------------- shrinking
def size(t):
    return len(t.jobs) + sum(v != 0 for j in t.jobs for m in (j.a, j.b) for row in m for v in row)


def chunks(items):
    """All items, then halves, quarters, ... single items."""
    items = list(items)
    n = len(items)
    while n:
        yield from (items[i:i + n] for i in range(0, len(items), n))
        n //= 2


def smaller(t):
    """Candidates that are simpler than t, most promising first."""
    for gone in chunks(range(len(t.jobs))):
        if len(gone) < len(t.jobs):
            yield Test(tuple(j for i, j in enumerate(t.jobs) if i not in gone))
    for n, j in enumerate(t.jobs):
        for new in _simpler(j):
            yield Test(t.jobs[:n] + (new,) + t.jobs[n + 1:])


def _simpler(j):
    for gone in chunks(range(j.k)):
        if len(gone) < j.k:
            keep = [k for k in range(j.k) if k not in gone]
            yield replace(j, a=tuple(tuple(row[k] for k in keep) for row in j.a), b=tuple(j.b[k] for k in keep))
    put = lambda m, f: tuple(tuple(f(y, x, v) for x, v in enumerate(row)) for y, row in enumerate(m))
    for gone in chunks(r for r in range(8) if any(j.a[r])):
        yield replace(j, a=put(j.a, lambda y, x, v: 0 if y in gone else v))
    for gone in chunks(c for c in range(8) if any(row[c] for row in j.b)):
        yield replace(j, b=put(j.b, lambda y, x, v: 0 if x in gone else v))
    for name in "ab":
        m = getattr(j, name)
        for gone in chunks((y, x) for y, row in enumerate(m) for x, v in enumerate(row) if v):
            yield replace(j, **{name: put(m, lambda y, x, v: 0 if (y, x) in gone else v)})
    if any(j.bias):
        yield replace(j, bias=(0,) * 8)
        yield from (replace(j, bias=j.bias[:c] + (0,) + j.bias[c + 1:]) for c in range(8) if j.bias[c])
    yield from (replace(j, **{f: v}) for f, v in (("mult", 1), ("shift", 0), ("zp", 0), ("relu", 0)) if getattr(j, f) != v)
    for name in "ab":
        m = getattr(j, name)
        for at in [(y, x) for y, row in enumerate(m) for x, v in enumerate(row) if v not in (0, 1)]:
            yield replace(j, **{name: put(m, lambda y, x, v: 1 if (y, x) == at else v)})


def minimise(target, vvp, t, seed, budget=500):
    """Repeat: take the first simpler test that still fails in the same way. Works for every target module with check() and smaller(); a test that is not valid
    any more raises target.BadProgram there. If the target has check_many(), a worker runs several candidates in one simulation.
    Returns (test, first difference, candidates tried)."""
    many, used = getattr(target, "check_many", None), 0
    batch = 8 if many else 1

    def run(tests):
        try:
            return many(vvp, tests, [seed] * len(tests)) if many else [target.check(vvp, tests[0], seed)]
        except target.BadProgram:
            return [None]
    diff = run([t])[0]
    if not diff:
        raise ValueError("the test does not fail")
    with ThreadPoolExecutor(shrink.WORKERS) as ex:
        found = True
        while found and used < budget:
            found, todo = False, iter(target.smaller(t))
            while not found and used < budget and (group := list(islice(todo, batch * shrink.WORKERS))):
                parts = [group[i:i + batch] for i in range(0, len(group), batch)]
                for x, r in zip(group, chain.from_iterable(ex.map(run, parts))):
                    used += 1
                    if r and r["field"] == diff["field"]:                 # another kind of failure can be another bug
                        t, diff, found = x, r, True
                        break
    return t, diff, used


# ---------------------------------------------------------------------------------------------- explanation
def _table(name, rows):
    """Matrix rows with their number; rows of zeros are only counted."""
    rows = list(rows)
    out = [f"    {name}[{i}] = " + " ".join(f"{v:4d}" for v in row) for i, row in enumerate(rows) if any(row)]
    return out + ([f"    {'other' if out else 'all'} rows of {name} are 0"] if len(out) < len(rows) else [])


def describe(t):
    out = [f"{f'{len(t.jobs)} jobs, one after the other without reset' if len(t.jobs) > 1 else 'One job'}. A[r] = row r (k = 0, 1, ...), B[k] = row k (column 0 to 7)."]
    for n, j in enumerate(t.jobs):
        out.append(f"Job {n}: K = {j.k}, mult = {j.mult}, shift = {j.shift}, zp = {j.zp}, relu = {j.relu}")
        out += _table("A", j.a) + _table("B", j.b)
        out.append("    bias = " + " ".join(map(str, j.bias)))
        same = {}
        for r, row in enumerate(reference(j)):
            same.setdefault(tuple(row), []).append(r)
        out += [f"    expected row {', '.join(map(str, r))}: " + " ".join(f"{v:4d}" for v in row) for row, r in same.items()]
    return out


START = {"output": lambda d: (f"lane[{d['column']}].out_byte", 0, 7, d["cycle"]), "output order": lambda d: ("out_row", 0, 2, d["cycle"]),
         "hang": lambda d: ("busy", 0, 0, d["cycle"])}


# ---------------------------------------------------------------------------------------------- injected bugs
_BUGS = [  # id, unit, level, cause, old text, new text
    ("acc-not-cleared", "PE", 1, "a new job adds to the sums of the job before", "first_in ? {ACC{1'b0}} : acc;", "acc;"),
    ("product-zero-ext", "PE", 1, "the product is extended with zeros instead of its sign", "{{(ACC-16){product[15]}}, product}", "{{(ACC-16){1'b0}}, product}"),
    ("skew-column-5", "skew lanes", 2, "column 5 of B enters the array one cycle early", ".DEPTH(c + 1)", ".DEPTH(c == 5 ? 5 : c + 1)"),
    ("feed-extra", "controller", 2, "one buffer word too many is fed", "last = count + 1 == job_k;", "last = count == job_k;"),
    ("settle-short", "controller", 3, "the sums start to move out one cycle early, PE (7, 7) loses its last product", "count == SETTLE_CYCLES - 1", "count == SETTLE_CYCLES - 2"),
    ("bias-zero-ext", "requantisation", 1, "the bias is treated as unsigned", "biased   <= acc + bias;", "biased   <= acc + $signed({1'b0, bias});"),
    ("bias-wrong-column", "requantisation", 1, "the lanes take the bias values in reverse order", ".bias(bias[16*c +: 16])", ".bias(bias[16*(7-c) +: 16])"),
    ("round-shift-1", "requantisation", 2, "no rounding if shift is 1", "half = shift == 0 ?", "half = shift <= 1 ?"),
    ("shift-logical", "requantisation", 1, "the shift fills with zeros instead of the sign", "with_half >>> shift", "with_half >> shift"),
    ("clamp-128", "requantisation", 3, "the value 128 is not limited to 127 and becomes -128", "too_high = moved > 127;", "too_high = moved > 128;"),
    ("relu-zero", "requantisation", 2, "relu limits at 0 instead of the zero point", "lowest = relu ? zp :", "lowest = relu ? 8'sd0 :"),
    ("zp-after-limit", "requantisation", 2, "the lower limit is checked before the zero point is added", "too_low = moved < lowest;", "too_low = rounded < lowest;"),
    ("mult-signed", "requantisation", 1, "the multiplier is treated as signed", "factor = {1'b0, mult};", "factor = $signed(mult);"),
    ("shift-not-latched", "configuration", 2, "the lanes use the shift input instead of the value stored at start", ".shift(job_shift)", ".shift(cfg_shift)"),
    ("k-4-bits", "controller", 2, "K is stored in 4 bits, so 16 becomes 0 and the job never ends", "reg [4:0] job_k;", "reg [3:0] job_k;"),
    ("address-3-bits", "controller", 2, "the buffer address has 3 bits, words 8 to 15 are never read", "feed_addr  = count[3:0];", "feed_addr  = count[2:0];"),
    ("sum-18-bits", "PE", 3, "the sums have 18 bits and overflow for large values and K > 7", "localparam ACC = 20;", "localparam ACC = 18;"),
    ("row-early", "output", 1, "the row number is taken one pipeline stage too early", "out_row   = row_pipe[11:9];", "out_row   = row_pipe[8:6];"),
]


def original():
    return GOLDEN.read_text(encoding="utf-8")


BUGS = [{"id": i, "unit": unit, "level": level, "cause": cause, "line": original().split(old)[0].count("\n") + 1, "old": old, "new": new}
        for i, unit, level, cause, old, new in _BUGS]


def inject(*ids):
    """The design with these bugs. Any combination is possible: no two bugs change the same text."""
    assert set(ids) <= {b["id"] for b in BUGS}, ids
    text = original()
    for b in BUGS:
        if b["id"] in ids:
            assert text.count(b["old"]) == 1, b["id"]
            text = text.replace(b["old"], b["new"])
    return text


# ---------------------------------------------------------------------------------------------- Yosys
def prove(text, d):
    """Is every register and output the same function as in npu/npu.v? Same kind of answer as yosys.prove."""
    for name, t in (("gold", original()), ("gate", text)):
        Path(d, f"{name}.v").write_text(t, encoding="utf-8", newline="\n")
    one = f"read_verilog -sv {{0}}.v; hierarchy -top {TOP}; proc; flatten; memory_map; opt_clean; rename {TOP} {{0}}; design -stash {{0}}; "
    p = yosys.run(one.format("gold") + one.format("gate") + "design -copy-from gold -as gold gold; design -copy-from gate -as gate gate; "
                  "equiv_make gold gate equiv; hierarchy -top equiv; opt_clean; equiv_simple -undef; equiv_status", d, timeout=3600)
    m = re.search(r"Of those cells (\d+) are proven and (\d+) are unproven", p.stdout)
    if not m:
        raise RuntimeError(p.stdout[-600:] + p.stderr[-600:])
    names = sorted({re.sub(r"_gold$", "", n) for n in re.findall(r"Unproven \$equiv \S+: \\(\S+)", p.stdout)})
    return {"proven": m[2] == "0", "points": int(m[1]) + int(m[2]), "unproven": names}


# ---------------------------------------------------------------------------------------------- self-test
def failures(text, seeds, d):
    """[(seed, difference)] of the random tests that fail."""
    v = build(text, d)
    parts = [seeds[i:i + BATCH] for i in range(0, len(seeds), BATCH)]
    with ThreadPoolExecutor(shrink.WORKERS) as ex:
        return [(s, r) for s, r in zip(seeds, chain.from_iterable(ex.map(lambda p: check_many(v, list(map(generate, p)), p), parts))) if r]


def selftest(ids, n=200):
    from trace import Trace                                  # our trace.py
    inject(*(b["id"] for b in BUGS))                         # all bugs together must be possible
    print(f"{'bug':18} {'line':>4} {'caught':>7} {'field':12} {'size':>9} {'tried':>5} {'s':>5}  {'proof':>10} {'s':>4}  trace")
    for b in BUGS:
        if b["id"] not in ids:
            continue
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            text, vvp = inject(b["id"]), Path(d, "npu.vvp")
            bad = failures(text, range(n), d)
            if not bad:
                print(f"{b['id']:18} {b['line']:4d} NOT CAUGHT")
                continue
            seed, first, t0 = bad[0][0], generate(bad[0][0]), time.time()
            t, diff, used = minimise(sys.modules[__name__], vvp, first, seed)
            t1 = time.time()
            check(vvp, t, seed, Path(d, "wave.vcd"))
            signal, _, _, cycle = START[diff["field"]](diff)
            lines = list(Trace(yosys.design(Path(d, FILE), TOP), Path(d, "wave.vcd"), text, split=True).suspects(signal, cycle))
            place = f"bug line is suspect {lines.index(b['line']) + 1} of {len(lines)}" if b["line"] in lines else f"bug line not among {len(lines)} suspects"
            t2 = time.time()
            e = prove(text, d)
            print(f"{b['id']:18} {b['line']:4d} {len(bad):3d}/{n} {diff['field']:12} {size(first):4d}>{size(t):4d} {used:5d} {t1 - t0:5.0f}  "
                  f"{'PROVEN?!' if e['proven'] else str(len(e['unproven'])) + ' differ':>10} {time.time() - t2:4.0f}  {place}")


if __name__ == "__main__":
    if sys.argv[1:2] != ["check"]:
        sys.exit("usage: python npu.py check [bug ids]")
    if not sys.argv[2:]:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            t0 = time.time()
            bad = failures(original(), range(300), d)
            print(f"original: {len(bad)} of 300 random tests fail, {time.time() - t0:.0f} s", *bad[:2])
            t0 = time.time()
            e = prove(original(), d)
            print(f"original: proven = {e['proven']}, {e['points']} points, {time.time() - t0:.0f} s")
    selftest(sys.argv[2:] or [b["id"] for b in BUGS])
