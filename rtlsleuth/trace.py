"""Why does this signal have this value in this cycle?  A back-trace over a simulated run.

The netlist (from Yosys) says which logic drives every signal and on which source line. The waveform says which value each
signal had. Together they give the *active* driver: at a multiplexer only the input that was selected is followed, and at a
register the trace steps one clock cycle back.  Cycle n = the values after the n-th rising clock edge.
"""
import re
import sys
from bisect import bisect_right
from collections import defaultdict
from heapq import heappop, heappush

sys.setrecursionlimit(100000)              # the multiplier is a long chain of small adders
MASK = lambda n: (1 << n) - 1


def read_vcd(path, drop=2):
    """{signal name relative to the design: ([times in ns], [bit strings])}; drop = how many scopes are above its signals (tb.cpu: 2)"""
    names, scope, hist = defaultdict(list), [], {}
    with open(path) as f:
        head = f.read(4000)
        m = re.search(r"\$timescale\s+(\d+)\s*(s|ms|us|ns|ps|fs)\b", head)
        ns = 1 / (int(m[1]) * {"s": 1e9, "ms": 1e6, "us": 1e3, "ns": 1, "ps": 1e-3, "fs": 1e-6}[m[2]])          # time steps per ns
        f.seek(0)
        for line in f:
            w = line.split()
            if not w:
                continue
            if w[0] == "$scope":
                scope.append(w[2])
            elif w[0] == "$upscope":
                scope.pop()
            elif w[0] == "$var":
                names[w[3]].append((".".join(scope[drop:] + [w[4]]), int(w[2])))      # drop "tb.cpu"
            elif w[0] == "$enddefinitions":
                break
        t, wid = 0, {k: v[0][1] for k, v in names.items()}
        for line in f:
            c = line[0]
            if c == "#":
                t = int(line[1:]) / ns
            elif c in "01xzXZ":
                k, v = line[1:].strip(), c.lower()
            elif c == "b":
                v, k = line[1:].split()
            else:
                continue
            if c in "01xzXZb":
                h = hist.setdefault(k, ([], []))
                n = wid[k]
                v = (("0" if v[0] == "1" else v[0]) * (n - len(v)) + v).replace("z", "x")
                if h[0] and h[0][-1] == t:
                    h[1][-1] = v
                else:
                    h[0].append(t)
                    h[1].append(v)
    return {n: hist[k] for k, v in names.items() if k in hist for n, _ in v}


def show(v):
    if len(v) <= 8 and "x" in v:
        return v
    if "x" in v:
        return "x" if set(v) == {"x"} else "0b" + v
    return hex(int(v, 2)) if len(v) > 1 else v


def constant(text, width):
    """"4'd6;" -> 6, cut to the width of the signal; None for everything that is not one plain number"""
    m = re.match(r"\s*(?:#\s*[\w.]+\s*)?(?:(\d*)\s*'([bodhBODH])\s*([0-9a-fA-F_]+)|(\d[\d_]*))\s*;", text)
    if not m:
        return None
    n = int(m[4].replace("_", "")) if m[4] else int(m[3].replace("_", ""), {"b": 2, "o": 8, "d": 10, "h": 16}[m[2].lower()])
    return n % (1 << min(width, int(m[1] or width)))


def skipped(source):
    """Line numbers that the preprocessor removes. A macro that may come from a tool or an include file is unknown: both branches count as used."""
    known, stack, out, other = {}, [], set(), "`include" in source           # known: {macro: True (`define) or False (`undef)}
    code = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m[0]), source, flags=re.S)

    def value(m):
        return known[m] if m in known else None if other or m in OUTSIDE else False
    for i, l in enumerate(code.splitlines(), 1):
        l = l.split("//")[0]
        for w, m in re.findall(r"`(ifdef|ifndef|elsif|else|endif|define|undef)\b[ \t]*(\w*)", l):
            if w in ("ifdef", "ifndef"):
                v = value(m)
                v = v if v is None or w == "ifdef" else not v
                stack.append([v, v])                                         # [this branch is used, an earlier or this branch was used]
            elif w == "elsif" and stack:
                v, done = value(m), stack[-1][1]
                stack[-1] = [False if done or v is False else None if done is None or v is None else True, True if done or v else None if done is None or v is None else False]
            elif w == "else" and stack:
                stack[-1] = [None if stack[-1][1] is None else not stack[-1][1], True]
            elif w == "endif" and stack:
                stack.pop()
            elif w in ("define", "undef") and all(b[0] is not False for b in stack):
                known[m] = None if any(b[0] is None for b in stack) else w == "define"
        if any(b[0] is False for b in stack):
            out.add(i)
    return out


OUTSIDE = {"RISCV_FORMAL", "FORMAL", "SYNTHESIS", "YOSYS", "__ICARUS__", "SIMULATION", "SIM"}


class Trace:
    def __init__(self, net, vcd, source, split=False, drop=2):
        """split: follow single bit ranges of wide signals, e.g. one of many lanes packed into one vector (GPU, NPU)."""
        self.split = split
        self.src, self.off = source.splitlines(), skipped(source)
        self.wave = read_vcd(vcd, drop)
        self.cells = net["cells"]
        self.drv, self.name, self.nets, self.alias = {}, {}, {}, defaultdict(set)
        for c, d in self.cells.items():
            for p, bits in d["connections"].items():
                if d["port_directions"][p] == "output":
                    for i, b in enumerate(bits):
                        self.drv[b] = (c, p, i)
        for n, d in net["netnames"].items():
            if n.startswith("$") or n not in self.wave:
                continue
            self.nets[n] = d["bits"]
            if split:
                for b in d["bits"]:
                    self.alias[b].add(n.split(".")[-1])
            for i, b in enumerate(d["bits"]):
                if isinstance(b, int) and (b not in self.name or self._rank(n) < self._rank(self.name[b][0])):
                    self.name[b] = (n, i)
        self.memo = {}
        self.begin = 0                            # first cycle of the waveform; later than 0 if only the end of a long run was recorded

    @staticmethod
    def _rank(n):                 # one wire can have several names: prefer the CPU's own signal over a submodule port
        return (n.startswith(("rvfi_", "dbg_")), n.count("."), len(n))

    # ------------------------------------------------------------------ values
    def part(self, name):
        """"acc[47:24]" -> ("acc", 24, 47); a whole signal -> (name, None, None)"""
        m = None if name in self.wave else re.fullmatch(r"(.+)\[(\d+):(\d+)\]", name)
        return (m[1], int(m[3]), int(m[2])) if m else (name, None, None)

    def value(self, name, cycle):
        name, lo, hi = self.part(name)
        if lo is not None:
            v = self.value(name, cycle)
            return v[len(v) - 1 - hi:len(v) - lo]
        t, v = self.wave[name]
        i = bisect_right(t, 10 * cycle) - 1
        return v[i] if i >= 0 else "x" * len(v[0])

    def bit(self, b, cycle):
        if isinstance(b, str):
            return b if b in "01" else "x"
        if b in self.name:
            n, i = self.name[b]
            v = self.value(n, cycle)
            return v[len(v) - 1 - i]
        if b not in self.drv:
            return "x"
        c, p, i = self.drv[b]
        v = self.cell(c, p, cycle)
        return v[len(v) - 1 - i]

    def bits(self, bits, cycle):
        return "".join(self.bit(b, cycle) for b in reversed(bits))

    def cell(self, c, port, cycle):
        k = (c, port, cycle)
        if k not in self.memo:
            self.memo[k] = self._cell(self.cells[c], port, cycle)
        return self.memo[k]

    def _cell(self, d, port, cy):
        t, C, n = d["type"], d["connections"], len(d["connections"][port])
        if t in ("$shift", "$shiftx"):                     # reading some bits of a vector at a computed position
            b = self.bits(C["B"], cy)
            if "x" in b:
                return "x" * n
            b = int(b, 2) - (1 << len(b) if int(d["parameters"].get("B_SIGNED", "0"), 2) and b[0] == "1" else 0)
            return "".join(self.bit(C["A"][i + b], cy) if 0 <= i + b < len(C["A"]) else "x" if t == "$shiftx" else "0" for i in reversed(range(n)))
        if t == "$dff":
            return self.bits(C["D"], cy - 1) if cy > 0 else "x" * n
        if t == "$mem_v2":
            return "x" * n                      # only read through named signals, which have a waveform
        if t == "$mux":
            s = self.bit(C["S"][0], cy)
            return "x" * n if s == "x" else self.bits(C["B" if s == "1" else "A"], cy)
        if t == "$pmux":
            s = self.bits(C["S"], cy)[::-1]
            if "1" in s:
                i = s.index("1")
                return self.bits(C["B"][i * n:(i + 1) * n], cy)
            return "x" * n if "x" in s else self.bits(C["A"], cy)
        a = self.bits(C["A"], cy)
        b = self.bits(C["B"], cy) if "B" in C else None
        P = d["parameters"]
        flag = lambda name: int(P.get(name, "0"), 2)
        one = lambda x: "0" * (n - 1) + x
        truth = lambda v: "1" if "1" in v else "x" if "x" in v else "0"
        if t in ("$reduce_or", "$reduce_bool"):
            return one(truth(a))
        if t == "$logic_not":
            return one({"1": "0", "0": "1", "x": "x"}[truth(a)])
        if t == "$logic_and":
            r = {truth(a), truth(b)}
            return one("0" if "0" in r else "x" if "x" in r else "1")
        if t == "$logic_or":
            r = {truth(a), truth(b)}
            return one("1" if "1" in r else "x" if "x" in r else "0")
        if t == "$reduce_and":
            return one("0" if "0" in a else "x" if "x" in a else "1")
        ext = lambda v, s, m: ((v[0] if s else "0") * (m - len(v)) + v)[-m:]
        if t in ("$and", "$or", "$xor", "$not"):
            x = ext(a, flag("A_SIGNED"), n)
            if t == "$not":
                return "".join({"0": "1", "1": "0", "x": "x"}[q] for q in x)
            y = ext(b, flag("B_SIGNED"), n)
            f = {"$and": lambda p, q: "0" if "0" in (p, q) else "x" if "x" in (p, q) else "1",
                 "$or": lambda p, q: "1" if "1" in (p, q) else "x" if "x" in (p, q) else "0",
                 "$xor": lambda p, q: "x" if "x" in (p, q) else str(int(p != q))}[t]
            return "".join(map(f, x, y))
        if t in ("$eqx", "$nex"):
            m = max(len(a), len(b))
            return one(str(int((ext(a, flag("A_SIGNED"), m) == ext(b, flag("B_SIGNED"), m)) == (t == "$eqx"))))
        if t == "$reduce_xor":
            return one("x" if "x" in a else str(a.count("1") % 2))
        if "x" in a or b and "x" in b:
            if t in ("$eq", "$ne") and any(p != q and "x" not in (p, q) for p, q in zip(a[::-1], b[::-1])):
                return one("0" if t == "$eq" else "1")
            return ext(a, flag("A_SIGNED"), n) if t == "$pos" else "x" * n
        num = lambda v, s: int(v, 2) - (1 << len(v) if s and v[0] == "1" else 0)
        x = num(a, flag("A_SIGNED"))
        y = num(b, flag("B_SIGNED")) if b else 0
        if t in ("$div", "$mod") and y == 0:
            return "x" * n
        r = {"$mul": lambda: x * y, "$div": lambda: (abs(x) // abs(y)) * (1 if (x < 0) == (y < 0) else -1), "$mod": lambda: (abs(x) % abs(y)) * (-1 if x < 0 else 1),
             "$add": lambda: x + y, "$sub": lambda: x - y, "$neg": lambda: -x, "$pos": lambda: x, "$shl": lambda: x << y,
             "$shr": lambda: (x & MASK(max(n, len(a)))) >> y, "$sshr": lambda: x >> y, "$sshl": lambda: x << y,
             "$eq": lambda: x == y, "$ne": lambda: x != y, "$lt": lambda: x < y, "$le": lambda: x <= y, "$gt": lambda: x > y,
             "$ge": lambda: x >= y}[t]()
        return format(int(r) & MASK(n), f"0{n}b")

    # ------------------------------------------------------------------ explanation
    def lines_of(self, c):
        return [int(m) for m in re.findall(r":(\d+)\.\d+-", self.cells[c].get("attributes", {}).get("src", ""))]

    def step(self, name, cycle):
        """One step back: which source line set this signal, under which conditions, from which values."""
        r, alias = self._edge(name, cycle)
        if r["reg"] and self._kept(r):            # the register only kept its value: go to the edge that wrote it
            for c in range(cycle - 1, self.begin, -1):
                q, other = self._edge(name, c)
                if not self._kept(q):
                    r, alias = q, other
                    r["held"] = cycle
                    break
            else:
                r["start"] = True                 # no recorded clock edge wrote it so far
        r["line"] = self._assignment(name, r, alias)
        return r

    def _edge(self, name, cycle):
        """The logic in front of this signal in this one cycle, and the other names of the signal"""
        base, lo, hi = self.part(name)
        bits = [b for b in (self.nets[base] if lo is None else self.nets[base][lo:hi + 1]) if isinstance(b, int)]
        r = {"signal": name, "cycle": cycle, "value": self.value(name, cycle), "lines": [], "cond": {}, "data": {}, "reg": False, "op": False, "win": [], "_seen": set()}
        groups = []
        for b in bits:
            c = self.drv.get(b, (None,))[0]
            if c not in groups:
                groups.append(c)
        for c in groups[:4]:
            if c is None:
                r["input"] = True
            else:
                self._walk(c, name, cycle, r, 0, sel=self._sel(bits, c))
        r.pop("_seen", None)
        return r, self.alias[bits[0]] if self.split and bits else ()

    def _kept(self, s):           # a register that was not written: its next value is its old value (maybe under another name of the same wire), with no logic in between
        if not s["reg"] or s["op"] or len(s["data"]) != 1:
            return False
        (name, cycle), = s["data"]
        return cycle == s["cycle"] - 1 and (name == s["signal"] or self._wires(name) == self._wires(s["signal"]))

    def _wires(self, name):
        name, lo, hi = self.part(name)
        return self.nets[name] if lo is None else self.nets[name][lo:hi + 1]

    def _place(self, c):
        """(line, column) after which a case branch starts, and the last line of the whole case / if."""
        m = re.findall(r":(\d+)\.(\d+)-(\d+)\.(\d+)", self.cells[c]["attributes"].get("src", ""))
        return ((int(m[0][2]), int(m[0][3])), int(m[-1][2])) if m else None

    def _after(self, at):
        """First line after a position (Yosys marks a branch by the end of the branch before it)."""
        line, col = at
        return line if self.src[line - 1][col:].split("//")[0].strip() else line + 1

    def _label(self, b, whole):
        """Where the case branch with select bit b starts. Normally Yosys says so; if the label is a plain signal, look for it."""
        if b in self.drv and "$procmux" in self.drv[b][0]:
            return self._place(self.drv[b][0])
        if b in self.name and whole:
            first = whole[1]
            while first > 1 and not re.search(r"\bcase[xz]?\b", self.src[first - 1]):
                first -= 1
            pat = re.compile(rf"\b{re.escape(self.name[b][0].split('.')[-1])}\b[^?]*:")
            for l in range(first, whole[1] + 1):
                if pat.search(self.src[l - 1]):
                    return (l, 0), whole[1]
        return None

    def _sel(self, bits, c):
        return sorted({self.drv[b][2] for b in bits if isinstance(b, int) and self.drv.get(b, (None,))[0] == c}) if self.split else None

    def _operand(self, bits, cy, r, where, depth):
        """Follow a group of bits to named signals (stop there) or through unnamed logic (go on)."""
        cells = []
        if self.split:
            used = {}
            for b in bits:
                if b in self.name:
                    used.setdefault(self.name[b][0], set()).add(self.name[b][1])
            for n, k in used.items():
                full = len(self.nets[n]) == len(k) or len(self.nets[n]) <= 8
                key = n if full else f"{n}[{max(k)}:{min(k)}]"
                r[where].setdefault((key, cy), self.value(key, cy))
            bits = [b for b in bits if b not in self.name]
        for b in bits:
            if isinstance(b, str):
                continue
            if b in self.name:
                r[where].setdefault((self.name[b][0], cy), self.value(self.name[b][0], cy))
            elif b in self.drv and self.drv[b][0] not in cells:
                cells.append(self.drv[b][0])
        for c in cells:
            self._walk(c, None, cy, r, depth + 1, where, self._sel(bits, c))

    def _walk(self, c, top, cy, r, depth, where="data", sel=None):
        """sel: only these output bits matter (split mode)"""
        seen = (c, cy, where) if sel is None else (c, cy, where, tuple(sel))
        if seen in r["_seen"]:
            return
        r["_seen"].add(seen)
        d = self.cells[c]
        t, C = d["type"], d["connections"]
        if sel is not None:                               # cells that work bit by bit: keep only the bits that matter
            n = len(next(b for p, b in C.items() if d["port_directions"][p] == "output"))
            pick = lambda b: [b[i] if i < len(b) else b[-1] for i in sel]
            if t in ("$dff", "$mux", "$and", "$or", "$xor", "$not", "$pos"):
                C = {p: b if p in ("CLK", "S") else pick(b) for p, b in C.items()}
            elif t == "$pmux":
                C = C | {"A": pick(C["A"]), "Y": sel, "B": [C["B"][k * n + i] for k in range(len(C["S"])) for i in sel]}
            elif t in ("$shift", "$shiftx"):
                b = self.bits(C["B"], cy)
                self._operand(C["B"], cy, r, "cond", depth)
                if "x" not in b:
                    b = int(b, 2) - (1 << len(b) if int(d["parameters"].get("B_SIGNED", "0"), 2) and b[0] == "1" else 0)
                    self._operand([C["A"][i + b] for i in sel if 0 <= i + b < len(C["A"])], cy, r, where, depth)
                return
        if self.split and "span" not in r and t != "$mem_v2":
            m = re.findall(r":(\d+)\.\d+-(\d+)", d["attributes"].get("src", ""))
            r["span"] = (int(m[-1][0]), int(m[-1][1])) if m else None
        if t == "$dff":
            r["reg"] = True
            self._operand(C["D"], cy - 1, r, where, depth)
        elif t == "$mux":
            s = self.bit(C["S"][0], cy)
            self._operand(C["S"], cy, r, "cond", depth)
            if where == "data":
                w = self._place(c)
                if s == "1" and w:
                    r["win"].append((w[0][0], w[1]))
            if s != "x":
                self._operand(C["B" if s == "1" else "A"], cy, r, where, depth)
        elif t == "$pmux":
            s, n = self.bits(C["S"], cy)[::-1], len(C["Y"])
            i = s.find("1")
            self._operand(C["S"] if i < 0 else [C["S"][i]], cy, r, "cond", depth)
            if i >= 0 and where == "data":
                at = [self._label(b, self._place(c)) for b in C["S"]]
                if at[i]:
                    later = [p[0] for p in at if p and p[0] > at[i][0]]
                    r["win"].append((self._after(at[i][0]), min(later)[0] if later else at[i][1]))
            if "x" not in s or i >= 0:
                self._operand(C["A"] if i < 0 else C["B"][i * n:(i + 1) * n], cy, r, where, depth)
        elif t == "$mem_v2":
            r["mem"] = self._memory(C, cy, r) if sel is None else self._memory_split(c, C, sel, cy, r)
        else:
            if where == "data":
                r["op"] = True
                r["lines"] += self.lines_of(c)
            for p in ("A", "B"):
                if p in C:
                    self._operand(C[p], cy, r, where, depth)

    def _memory_split(self, c, C, sel, cy, r):
        """The same for any memory: the read port is known from the bits that are used; the last write to that address counts."""
        P = {k: int(v, 2) for k, v in self.cells[c]["parameters"].items() if k in ("ABITS", "WIDTH", "WR_PORTS")}
        ab, dw, port = P["ABITS"], P["WIDTH"], sel[0] // P["WIDTH"]
        addr = self.bits(C["RD_ADDR"][port * ab:(port + 1) * ab], cy)
        self._operand(C["RD_ADDR"][port * ab:(port + 1) * ab], cy, r, "cond", 0)
        name = f"{c.split('.')[-1]}[{int(addr, 2) if 'x' not in addr else addr}]"
        bit = [i % dw for i in sel]
        for k in range(cy - 1, 0, -1):
            for q in reversed(range(P["WR_PORTS"])):
                if self.bit(C["WR_EN"][q * dw + bit[0]], k) == "1" and self.bits(C["WR_ADDR"][q * ab:(q + 1) * ab], k) == addr:
                    self._operand([C["WR_DATA"][q * dw + i] for i in bit], k, r, "data", 0)
                    return f"{name}, written by the clock edge after cycle {k}"
        return f"{name}, " + (f"written before the waveform starts at cycle {self.begin}, or never" if self.begin else "never written")

    def _memory(self, C, cy, r):
        """A register-file read: find the write that put the value there."""
        ab = len(C["WR_ADDR"]) // max(1, len(C["WR_CLK"]))
        dw = len(C["WR_DATA"]) // max(1, len(C["WR_CLK"]))
        for p in range(len(C["RD_CLK"])):
            addr = self.bits(C["RD_ADDR"][p * ab:(p + 1) * ab], cy)
            want = r["value"]
            for k in range(cy - 1, 0, -1):
                for q in range(len(C["WR_CLK"])):
                    if self.bit(C["WR_EN"][q * dw], k) == "1" and self.bits(C["WR_ADDR"][q * ab:(q + 1) * ab], k) == addr \
                            and self.bits(C["WR_DATA"][q * dw:(q + 1) * dw], k) == want:
                        self._operand(C["WR_DATA"][q * dw:(q + 1) * dw], k, r, "data", 0)
                        return f"x{int(addr, 2)}, written in cycle {k}" if "x" not in addr else "?"
        return "never written"

    def _assignment(self, name, r, alias=()):
        """Source line of the assignment that was active: look inside the innermost branch that was taken, then further out."""
        short = self.part(name)[0].split(".")[-1]
        names = "|".join(re.escape(n) for n in sorted({short, *alias}, key=len, reverse=True))
        pat = re.compile(rf"(?<![\w.])(?:{names})\s*(\[[^\]]*\])?\s*(<=|=)(?!=)")
        cand = [i + 1 for i, l in enumerate(self.src) if pat.search(l.split("//")[0]) and not re.match(r"\s*(if|for|while)\b[^;]*$", l)
                and "`debug" not in l]
        cand = [l for l in cand if l not in self.off] or cand         # not a line in an `ifdef branch that is not compiled
        if self.split and r.get("span"):                  # the always block or expression the value comes from: it is in the right module
            cand = [l for l in cand if r["span"][0] <= l <= r["span"][1]] or cand
        words = {self.part(n)[0].split(".")[-1] for n, _ in r["data"]}
        if not r["data"] and not r["op"] and name in self.wave and self.part(name)[1] is None and "x" not in r["value"]:
            def differs(l):                       # a constant was written: not by a line whose only assignment gives the whole signal another constant
                text = self.src[l - 1].split("//")[0]
                m = list(pat.finditer(text))
                v = constant(text[m[0].end():], len(r["value"])) if len(m) == 1 and not m[0][1] and re.match(rf"{re.escape(short)}\s*(<=|=)", m[0][0]) else None
                return v is not None and v != int(r["value"], 2)
            cand = [l for l in cand if not differs(l)] or cand

        def match(l):                             # how many of the values that were used does this line mention?
            text = pat.split(self.src[l - 1].split("//")[0], maxsplit=1)[-1]
            return sum(bool(re.search(rf"\b{re.escape(w)}\b", text)) for w in words)
        for a, b in reversed(r["win"]):
            inside = [l for l in cand if a <= l <= b]
            if inside:
                return max(inside, key=lambda l: (match(l), -l))
        return max(cand, key=lambda l: (l in r["lines"], match(l), -l)) if cand else r["lines"][0] if r["lines"] else None

    def back(self, name, cycle, depth=6, width=3):
        """A chain of steps, following the data (not the conditions)."""
        if isinstance(name, tuple):                       # (signal, low bit, high bit)
            n, lo, hi = name
            name = n if hi - lo + 1 >= len(self.nets[n]) else f"{n}[{hi}:{lo}]"
        out, seen, todo = [], set(), [(name, cycle, 0)]
        while todo:
            n, c, d = todo.pop(0)
            if (n, c) in seen or c <= self.begin:
                continue
            seen.add((n, c))
            s = self.step(n, c)
            s["depth"] = d
            out.append(s)
            if d < depth and not s.get("start"):
                todo += [(m, k, d + 1) for (m, k) in list(s["data"])[:width]]
        return out

    def suspects(self, name, cycle, limit=40):
        """Source lines ordered by distance from the wrong value: a data step costs 1, a step to a condition costs 2, other
        lines touched on the way (operators, case labels) come 1 later. The RVFI / debug code only observes and is left out."""
        heap, seen, out = [(0, 0, name, cycle)], set(), {}
        while heap and len(out) < limit:
            cost, _, n, c = heappop(heap)
            if (n, c) in seen or c <= self.begin:
                continue
            s = self.step(n, c)
            seen |= {(n, c), (n, s["cycle"])}
            if not n.startswith(("rvfi_", "dbg_")):
                for l, extra in ([(s["line"], 0)] if s["line"] else []) + [(l, 1) for l in s["lines"]]:
                    out[l] = min(out.get(l, (99,)), (cost + extra, n, s["cycle"]))
            for d, w in (("data", 1), ("cond", 2)):
                for m, k in s[d]:
                    if (m, k) not in seen and m not in ("resetn", "clk"):
                        heappush(heap, (cost + w, len(seen), m, k))
        return dict(sorted(out.items(), key=lambda x: x[1][0]))

    def text(self, s):
        t = f"{s['signal']} = {show(s['value'])} in cycle {s['cycle']}"
        if s.get("input"):
            return t + f"   (input of the {'design' if self.split else 'CPU'})"
        if s.get("held"):
            t += f", unchanged until cycle {s['held']}"
        if s.get("start"):
            if self.begin:
                return t + f"   (register, written before the waveform starts at cycle {self.begin}, or never)"
            return t + "   (register, not written by any clock edge up to here: it still has its value from the start or an asynchronous reset)"
        if s["reg"]:
            t += f"   (register, set by the clock edge after cycle {s['cycle'] - 1})"
        if s["line"]:
            t += f"\n    line {s['line']}: {self.src[s['line'] - 1].strip()}"
        if s.get("mem"):
            t += f"\n    {'memory' if self.split else 'register file entry'} {s['mem']}"
        f = lambda d: ", ".join(f"{n}={show(v)}" + (f" (cycle {k})" if k != s["cycle"] else "") for (n, k), v in list(d.items())[:14])
        if s["cond"]:
            t += "\n    selected by: " + f(s["cond"])
        if s["data"]:
            t += "\n    from: " + f(s["data"])
        return t


START = {"rd value": "rvfi_rd_wdata", "rd": "rvfi_rd_addr", "pc": "rvfi_pc_rdata", "store address": "rvfi_mem_addr",
         "store byte mask": "rvfi_mem_wmask", "store data": "rvfi_mem_wdata", "retire": "cpu_state"}
