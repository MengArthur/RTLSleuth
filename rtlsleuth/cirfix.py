"""The CirFix benchmark (32 Verilog bugs in 11 designs, ASPLOS'22) as automatically graded debugging cases.

A repair has to pass two checks. run():   the benchmark's own testbench must print the same output as with the correct design.
prove(): Yosys must prove that every register and output of the repaired module is the same function as in the correct one, so a
repair that only fits the testbench is caught. Yosys ignores sensitivity lists, so a proof never replaces the simulation.

    python cirfix.py check [case ...]     verify the data: correct passes and is proven, buggy fails and is not proven
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yosys
from cpu import IVERILOG, VVP, sh

DATA = Path(__file__).resolve().parent / "cirfix"
CACHE = Path(tempfile.gettempdir()) / "rtldebug_cirfix"      # outputs of the correct designs; safe to delete

I2C = ["i2c_master_top.v", "wb_master_model.v", "i2c_slave_model.v", "i2c_master_byte_ctrl.v", "i2c_master_bit_ctrl.v"]
SHA3 = ["keccak.v", "padder.v", "f_permutation.v", "padder1.v", "rconst.v", "round.v"]
PAIRING = ["f32m.v", "f33m.v", "f36m.v", "f3m.v", "f3.v", "fun.v", "inc.v", "tate_pairing.v"]
RS = ["RS_dec.v", "BM_lamda.v", "GF_matrix_dec.v", "GF_matrix_ascending_binary.v", "input_syndromes.v", "lamda_roots.v",
      "transport_in2out.v", "DP_RAM.v", "out_stage.v", "error_correction.v", "Omega_Phy.v", "GF_mult_add_syndromes.v"]

# design: source files in compile order, changed file, module in that file, its instance in the testbench
DESIGNS = {
    "decoder": (["decoder_3_to_8.v"], "decoder_3_to_8.v", "decoder_3to8", "Test_decoder_3to8.DUT"),
    "counter": (["first_counter_overflow.v"], "first_counter_overflow.v", "first_counter", "first_counter_tb.U0"),
    "flip_flop": (["tff.v"], "tff.v", "tff", "tb.u0"),
    "fsm_full": (["fsm_full.v"], "fsm_full.v", "fsm_full", "fsm_full_tb.U_fsm_full"),
    "lshift_reg": (["lshift_reg.v"], "lshift_reg.v", "lshift_reg", "tb.u0"),
    "mux_4_1": (["mux_4_1.v"], "mux_4_1.v", "mux_4to1_case", "tb_4to1_mux.mux0"),
    "i2c_slave": (I2C, "i2c_slave_model.v", "i2c_slave_model", "tst_bench_top.i2c_slave"),
    "i2c_master": (I2C, "i2c_master_bit_ctrl.v", "i2c_master_bit_ctrl", "tst_bench_top.i2c_top.byte_controller.bit_controller"),
    "sha3_keccak": (SHA3, "keccak.v", "keccak", "test_keccak.uut"),
    "sha3_padder": (SHA3, "padder.v", "padder", "test_padder.uut"),
    "sha3_round": (SHA3, "round.v", "round", "test_keccak.uut.f_permutation_.round_"),
    "tate_pairing": (PAIRING, "tate_pairing.v", "duursma_lee_algo", "test_duursma_lee_algo.uut"),
    "reed_solomon_bm": (RS, "BM_lamda.v", "BM_lamda", "RS_dec_tb.DUT.BM_lamda_unit"),
    "reed_solomon_out": (RS, "out_stage.v", "out_stage", "RS_dec_tb.DUT.out_stage_unit"),
    "sdram_controller": (["sdram_controller.v"], "sdram_controller.v", "sdram_controller", "sdram_controller_tb.sdram_controlleri"),
}
# case id = name of the buggy file in the benchmark: (design, first changed line, what is wrong)
BUGS = {
    "decoder_3_to_8_wadden_buggy1": ("decoder", 17, "two wrong constants: a case label and the default output"),
    "decoder_3_to_8_wadden_buggy2": ("decoder", 15, "output constants with one digit missing (7 of 8 bits)"),
    "first_counter_overflow_wadden_buggy1": ("counter", 34, "always block without posedge"),
    "first_counter_overflow_wadden_buggy2": ("counter", 48, "overflow check moved into an else branch"),
    "first_counter_overflow_kgoliya_buggy1": ("counter", 39, "counter is not reset"),
    "tff_wadden_buggy1": ("flip_flop", 8, "reset polarity inverted"),
    "tff_wadden_buggy2": ("flip_flop", 7, "reset polarity inverted and branches swapped"),
    "fsm_full_wadden_buggy1": ("fsm_full", 104, "case branch GNT3 missing"),
    "fsm_full_wadden_buggy2": ("fsm_full", 41, "default assignment and default branches missing"),
    "fsm_full_ssscrazy_buggy1": ("fsm_full", 39, "state missing in the sensitivity list, no default assignment"),
    "fsm_full_ssscrazy_buggy2": ("fsm_full", 87, "blocking instead of non-blocking assignments"),
    "lshift_reg_wadden_buggy1": ("lshift_reg", 14, "blocking instead of non-blocking assignments"),
    "lshift_reg_wadden_buggy2": ("lshift_reg", 13, "reset polarity inverted"),
    "lshift_reg_kgoliya_buggy1": ("lshift_reg", 12, "negedge instead of posedge clock"),
    "mux_4_1_wadden_buggy1": ("mux_4_1", 13, "all case labels are 00"),
    "mux_4_1_wadden_buggy2": ("mux_4_1", 12, "case labels in hex instead of binary"),
    "mux_4_1_kgoliya_buggy1": ("mux_4_1", 6, "output is 1 bit instead of 4 bits wide"),
    "i2c_slave_model_wadden_buggy1": ("i2c_slave", 157, "start condition detected at the wrong edge"),
    "i2c_slave_model_wadden_buggy2": ("i2c_slave", 133, "address compared with 8 bits instead of 7"),
    "i2c_master_bit_ctrl_kgoliya_buggy1": ("i2c_master", 403, "command acknowledge is never cleared"),
    "keccak_wadden_buggy1": ("sha3_keccak", 75, "loop runs 8 times instead of 9"),
    "keccak_wadden_buggy2": ("sha3_keccak", 33, "out_ready is combinational instead of a register"),
    "padder_ssscrazy_buggy1": ("sha3_padder", 43, "buffer_full ignored in the update condition"),
    "round_ssscrazy_buggy1": ("sha3_round", 126, "logical instead of bitwise negation"),
    "tate_pairing_wadden_buggy1": ("tate_pairing", 85, "shift in the wrong direction"),
    "tate_pairing_wadden_buggy2": ("tate_pairing", 66, "input and output of an instance swapped"),
    "tate_pairing_kgoliya_buggy1": ("tate_pairing", 75, "comparison > instead of shift >>"),
    "BM_lamda_ssscrazy_buggy1": ("reed_solomon_bm", 315, "constant 500 cut to 8 bits"),
    "out_stage_ssscrazy_buggy1": ("reed_solomon_out", 74, "asynchronous reset missing in the sensitivity list"),
    "sdram_controller_wadden_buggy1": ("sdram_controller", 181, "data registers not reset"),
    "sdram_controller_wadden_buggy2": ("sdram_controller", 82, "wrong state constant"),
    "sdram_controller_kgoliya_buggy2": ("sdram_controller", 406, "default branch of the state machine missing"),
}
CASES = {c: {"design": d, "files": DESIGNS[d][0], "changed": DESIGNS[d][1], "top": DESIGNS[d][2], "scope": DESIGNS[d][3],
             "line": line, "note": note} for c, (d, line, note) in BUGS.items()}

# modules used inside the changed module: the proof cuts them open, so only their ports are needed
PARTS = {"keccak": ["padder.v", "f_permutation.v"], "padder": ["padder1.v"], "duursma_lee_algo": ["f3m.v", "f36m.v", "fun.v", "f3.v"]}
# not synthesizable (registers clocked by both edges of sda): instead of a proof, simulate again with another slave address
NO_PROOF = {"i2c_slave_model": "-Ptst_bench_top.SADR=105"}


def text(case, name="buggy.v"):
    return (DATA / case / name).read_text(encoding="utf-8")


def simulate(case, rtl, *plus, wave=None, flags=()):
    """(output rows of the testbench, how the run ended, messages of the compiler or simulator)"""
    c = CASES[case]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        for f in (DATA / case).iterdir():
            if f.name not in ("buggy.v", "correct.v"):
                shutil.copy(f, d)
        Path(d, c["changed"]).write_text(rtl, encoding="utf-8", newline="\n")
        try:
            p = sh([IVERILOG, "-g2012", "-gspecify", "-s", c["scope"].split(".")[0], "-s", "limit", *flags, "-o", "a.vvp", "tb.v",
                    *c["files"]], cwd=d, timeout=120)
            if p.returncode:
                return [], "COMPILE ERROR", "\n".join((p.stdout + p.stderr).splitlines()[:12])
            p = sh([VVP, "-n", "a.vvp", *plus], cwd=d, timeout=600)
        except subprocess.TimeoutExpired:
            return [], "TIMEOUT", "the simulation hangs or is too slow"
        if wave and Path(d, "wave.vcd").exists():
            shutil.move(Path(d, "wave.vcd"), wave)
        out = next(Path(d).glob("output_*.txt"), None)
        rows = [l.strip().lower() for l in out.read_text().splitlines() if l.strip()] if out else []
        end = "TIME LIMIT" if "TIME LIMIT" in p.stdout else "CRASH" if p.returncode else "FINISH"
        return rows, end, p.stdout + p.stderr


def reference(case, *flags):
    """Output rows of the correct design (simulated once, then kept in the temp folder)."""
    c = CASES[case]
    h = hashlib.sha1("\0".join([str(c["files"]), *flags] + [text(case, n) for n in sorted(os.listdir(DATA / case)) if n != "buggy.v"]).encode())
    f = CACHE / (h.hexdigest() + ".txt")
    if not f.exists():
        rows, end, msg = simulate(case, text(case, "correct.v"), flags=flags)
        if end != "FINISH" or len(rows) < 2:
            raise RuntimeError(f"{case}: the correct {c['changed']} does not simulate: {end} {msg[-300:]}")
        CACHE.mkdir(exist_ok=True)
        tmp = f.with_suffix(f".{os.getpid()}")
        tmp.write_text("\n".join(rows))
        tmp.replace(f)
    return f.read_text().split("\n")


def differences(want, got, limit=6):
    """[(time, signal, expected, got)] of the first wrong rows; time is in the unit of the testbench.
    Where the correct design prints x (before the reset, for example) every value is accepted."""
    cols, out = want[0].split(","), []
    for w, g in zip(want[1:], got[1:]):
        if w != g:
            w, g = w.split(","), g.split(",")
            if w[0] != g[0] or len(w) != len(g):
                return out + [(w[0], "time of the next output row", w[0], g[0])]
            out += [(w[0], n, a, b) for n, a, b in zip(cols, w, g) if a != b and a != "x"]
            if len(out) >= limit:
                return out
    if len(got) < len(want):
        out.append((want[max(1, len(got))].split(",")[0], "output row", "a row", "nothing"))
    elif len(got) > len(want):
        out.append((got[len(want)].split(",")[0], "output row", "end of the simulation", "more rows"))
    return out


def _run(case, rtl):
    rows, end, msg = simulate(case, rtl)
    if end == "COMPILE ERROR":
        return {"compiled": False, "passed": False, "log": msg, "end": end}, None
    diff = differences(reference(case), rows)
    passed = not diff and end == "FINISH"
    log = "\n".join(f"time {t}: {n} expected {w}, got {g}" for t, n, w, g in diff[:6])
    return {"compiled": True, "passed": passed, "log": log if diff or passed else msg[-300:], "end": end}, float(diff[0][0]) if diff else None


def run(case, rtl):
    """Simulate the changed file `rtl` (its text) in the case's testbench and compare with the correct design."""
    return _run(case, rtl)[0]


def vcd(case, rtl, path, stop=None):
    """Write a waveform of all signals up to shortly after the first wrong output (everything if nothing is wrong), at
    most 300 MB. `stop` = another end time, useful for tate_pairing, whose testbench prints only one row at the very end."""
    first = stop or _run(case, rtl)[1]
    end = simulate(case, rtl, "+vcd", *([f"+stop={int(first * 1.02) + 20 if stop is None else stop}"] if first is not None else []), wave=path)[1]
    if not Path(path).exists():
        raise RuntimeError(f"no waveform: {end}")


def prove(case, rtl, timeout=600):
    """Is the repaired module the same function as the correct one, for any input? Submodules are cut open: their inputs become
    outputs to compare. Clocks and asynchronous resets become normal signals (clk2fflogic), so a wrong clock edge is seen too."""
    top = CASES[case]["top"]
    no = lambda proven, why, names=(): {"proven": proven, "unproven": list(names), "why": why}
    if top in NO_PROOF:
        rows, end, _ = simulate(case, rtl, flags=[NO_PROOF[top]])
        if end != "FINISH" or differences(reference(case, NO_PROOF[top]), rows):
            return no(False, "wrong output when the testbench uses another slave address")
        return no(None, "not synthesizable, only simulation decides (also passed with another slave address)")
    parts = PARTS.get(top, [])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        for f in (DATA / case).glob("*.v"):
            shutil.copy(f, d)
        Path(d, "gold.v").write_text(text(case, "correct.v"), encoding="utf-8", newline="\n")
        Path(d, "gate.v").write_text(rtl, encoding="utf-8", newline="\n")
        one = "log == {0}; " + (f"read_verilog -sv -lib {' '.join(parts)}; " if parts else "") + (
              "read_verilog -sv {0}.v; hierarchy -top " + top + "; proc; opt_clean; memory_map; expose -evert; clk2fflogic; opt_clean; "
              "rename " + top + " {0}; design -stash {0}; ")
        steps = "equiv_simple" if top == "round" else "equiv_simple -undef -seq 2; equiv_induct -undef -seq 3"      # round has no registers
        try:
            p = yosys.run(one.format("gold") + one.format("gate") + "log == equiv; design -copy-from gold -as gold gold; design -copy-from gate -as "
                          f"gate gate; equiv_make gold gate equiv; hierarchy -top equiv; opt_clean; {steps}; equiv_status", d, timeout)
        except subprocess.TimeoutExpired:
            return no(None, "Yosys took too long")
    part = re.split(r"^== (?:gold|gate|equiv) *$", p.stdout, flags=re.M)
    error = (re.findall(r"ERROR: .*", p.stdout + p.stderr) or ["Yosys stopped without a result"])[0]
    if len(part) < 4:
        return no(None, "Yosys cannot read the file: " + error)
    m = re.search(r"Of those cells (\d+) are proven and (\d+) are unproven", part[3])
    if not m:
        return no(False, "the ports or instances differ: " + error) if "match" in error else no(None, error)
    latch = [set(re.findall(r"Latch inferred for signal `\\\w+\.\\(\S+)'", x)) for x in part[1:3]]
    if latch[1] - latch[0]:                     # equal only for states that are reached after a reset, and not a clean repair
        return no(False, "the repair has latches that the correct design does not have", sorted(latch[1] - latch[0]))
    names = sorted({re.sub(r"_gold$", "", n) for n in re.findall(r"Unproven \$equiv \S+: \\(\S+)", part[3])})
    return no(m[2] == "0", f"{m[1]} of {int(m[1]) + int(m[2])} compared bits proven equal", names)


def check(cases):
    """Correct: passes twice, proven. Buggy: fails, not proven."""
    bad = 0
    for c in cases:
        good, buggy = text(c, "correct.v"), text(c)
        reference(c)
        a, b, pa, pb = run(c, good), run(c, buggy), prove(c, good), prove(c, buggy)
        ok = a["passed"] and not b["passed"] and (pa["proven"] or CASES[c]["top"] in NO_PROOF and pa["proven"] is None) and pb["proven"] is False
        bad += not ok
        show = {True: "proven", False: "not proven", None: "no proof"}
        why = b["log"].splitlines()[0] if b["log"] else ""
        print(f"{'ok ' if ok else 'BAD'} {c:38} correct: {'pass' if a['passed'] else 'FAIL'}, {show[pa['proven']]} | buggy: "
              f"{'PASS' if b['passed'] else 'fail'} ({b['end']}; {why}), {show[pb['proven']]} {pb['unproven'][:3] or pb['why']}", flush=True)
    print(f"{len(cases) - bad} of {len(cases)} cases are right")
    return bad


if __name__ == "__main__":
    if sys.argv[1:2] != ["check"]:
        sys.exit(__doc__)
    sys.exit(check(sys.argv[2:] or list(CASES)) > 0)
