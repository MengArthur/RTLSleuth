"""Make a failing program as short as possible while the CPU still disagrees with the reference (delta debugging)."""
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import cpu
import rv32

WORKERS = int(os.environ.get("RTLDEBUG_WORKERS", max(1, (os.cpu_count() or 4) // 6)))       # simulations at the same time


def shrink(vvp, prog, data, seed, budget=600):
    """Returns (short program, first difference, simulations used)."""
    used = 0

    def fails(p):
        try:
            return cpu.check(vvp, p, data, seed)
        except rv32.BadProgram:              # the shorter program is not a valid test any more
            return None

    def try_all(cands):
        """First candidate (in order) that still fails; candidates run in parallel."""
        nonlocal used
        for k in range(0, len(cands), WORKERS):
            chunk = cands[k:k + WORKERS]
            used += len(chunk)
            for p, r in zip(chunk, ex.map(fails, chunk)):
                if r:
                    return p
        return None

    with ThreadPoolExecutor(WORKERS) as ex:
        first = fails(prog)
        if not first:
            raise ValueError("the program does not fail")
        # nothing after the first difference matters, unless a branch jumps there
        cut = prog[:(first["pc"] >> 2) + 2]
        if fails(cut):
            prog = cut
        size = max(1, len(prog) // 2)
        while used < budget:
            p = try_all([prog[:i] + prog[i + size:] for i in range(0, len(prog), size)])
            if p is not None:
                prog = p
                size = min(size, max(1, len(prog) // 2))
            elif size > 1:
                size //= 2
            else:                             # no single instruction can go: simplify constants
                p = try_all([prog[:i] + [replace(q, imm=v)] + prog[i + 1:] for i, q in enumerate(prog)
                             if q.op in ("lui", "addi") and q.imm for v in (0, 1) if q.imm != v])
                if p is None:
                    break
                prog = p
        return prog, fails(prog), used


def first_failure(vvp, seeds, n=120):
    """First seed whose random program fails."""
    with ThreadPoolExecutor(WORKERS) as ex:
        seeds = list(seeds)
        for k in range(0, len(seeds), WORKERS):
            chunk = seeds[k:k + WORKERS]
            progs = [rv32.generate(s, n) for s in chunk]
            for s, (p, d), r in zip(chunk, progs, ex.map(lambda a: cpu.check(vvp, *a[0], seed=a[1]), zip(progs, chunk))):
                if r:
                    return s, p, d, r
    return None
