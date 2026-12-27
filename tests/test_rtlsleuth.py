"""Checks of rtlsleuth/. Needs Icarus Verilog; the trace test also needs the yowasp-yosys package."""
import difflib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RD = Path(__file__).resolve().parents[1] / "rtlsleuth"
sys.path.insert(0, str(RD))
import cpu      # noqa: E402
import rv32     # noqa: E402
from bugs import BUGS, inject   # noqa: E402

sim = pytest.mark.skipif(not (shutil.which("iverilog") or Path(cpu.IVERILOG).exists()), reason="Icarus Verilog not installed")
yosys = pytest.mark.skipif(not importlib.util.find_spec("yowasp_yosys"), reason="yowasp-yosys not installed")


def test_reference_model_corner_cases():
    M = 0xFFFFFFFF
    a = lambda *x: rv32.alu(*x) & M
    assert a("div", 0x80000000, M) == 0x80000000 and a("rem", 0x80000000, M) == 0        # overflow, RISC-V spec table 7.1
    assert a("div", 5, 0) == M and a("rem", 5, 0) == 5
    assert a("div", -7 & M, 2) == -3 & M and a("rem", -7 & M, 2) == -1 & M                 # towards zero
    assert a("mulhsu", M, M) == M and a("mulhu", M, M) == M - 1 and a("mulh", M, M) == 0
    assert a("sra", 0x80000000, 31) == M and a("sll", 1, 33) == 2


@sim
def test_original_cpu_matches_reference(tmp_path):
    v = cpu.build(cpu.GOLDEN, tmp_path / "c.vvp")
    for s in range(10):
        assert cpu.check(v, *rv32.generate(s), seed=s) is None


@sim
@pytest.mark.parametrize("bug", ["lh-unsigned", "stale-alu-flag"])
def test_saved_case_fails_with_bug_only(bug, tmp_path):
    import cases
    c = cases.load(bug)
    (tmp_path / "b.v").write_text(inject(bug), encoding="utf-8")
    assert cpu.check(cpu.build(tmp_path / "b.v", tmp_path / "b.vvp"), c["short"], c["data"], c["seed"])
    assert cpu.check(cpu.build(cpu.GOLDEN, tmp_path / "g.vvp"), c["short"], c["data"], c["seed"]) is None


def test_every_bug_changes_the_reported_line():
    gold = cpu.GOLDEN.read_text(encoding="utf-8").splitlines()
    for b, d in BUGS.items():
        new = inject(b).splitlines()
        first = next(i for i, (x, y) in enumerate(zip(gold, new)) if x != y) + 1
        assert first == d["line"], b


def test_patch_round_trip():
    import run
    old = inject("mul-steps")
    new = cpu.GOLDEN.read_text(encoding="utf-8")
    p = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "a", "b", n=2))
    assert run.apply(old, p) == new


@sim
@yosys
def test_trace_reaches_the_faulty_line(tmp_path):
    import cases
    import trace
    import yosys as y
    c = cases.load("lh-unsigned")
    f = tmp_path / "picorv32.v"
    f.write_text(inject("lh-unsigned"), encoding="utf-8", newline="\n")
    r = cpu.check(cpu.build(f, tmp_path / "c.vvp"), c["short"], c["data"], c["seed"], vcd=str(tmp_path / "w.vcd"))
    T = trace.Trace(y.netlist(f, tmp_path), tmp_path / "w.vcd", f.read_text(encoding="utf-8"))
    assert BUGS["lh-unsigned"]["line"] in [s["line"] for s in T.back("rvfi_rd_wdata", r["cycle"], 4)]


def test_mcp_server_lists_the_tools_of_its_group():
    env = dict(os.environ, RTLDEBUG_SESSION=json.dumps({"bug": "lh-unsigned", "group": "A", "id": "_pytest"}))
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "edit", "arguments": {"old": "alu_eq", "new": "$display(1)", "reason": ""}}}]
    try:
        p = subprocess.run([sys.executable, "-X", "utf8", str(RD / "server.py")], input="\n".join(map(json.dumps, msgs)) + "\n", env=env,
                           capture_output=True, text=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = [json.loads(l) for l in p.stdout.splitlines()]
        assert [t["name"] for t in out[1]["result"]["tools"]] == ["case", "search", "read", "edit", "finish"]
        assert out[2]["result"]["isError"]                                                  # printing "TEST PASSED" is not a fix
    finally:
        (RD / "sessions" / "_pytest.json").unlink(missing_ok=True)


def test_gpu_reference_model():
    import gpu
    I = gpu.Ins
    prog = (I(0, "CONST", rd=1, imm=64), I(1, "ADD", rd=1, rs=1, rt=gpu.THREAD), I(2, "CONST", rd=2, imm=3), I(3, "CMP", rs=2, rt=2), I(4, "BR", nzp=2, to=6),
            I(5, "CONST", rd=2, imm=9), I(6, "SUB", rd=3, rs=2, rt=1), I(7, "STR", rs=1, rt=3))
    assert [(a, v) for a, v, _, _ in gpu.reference(gpu.Test(prog, (0,) * 64, 3))] == [(64 + i, (3 - 64 - i) & 255) for i in range(3)]


@sim
def test_gpu_published_design_hangs_with_one_thread(tmp_path):
    import gpu
    if not (gpu.SRC / "gpu.sv").exists():
        pytest.skip("tiny-gpu not downloaded")
    t = gpu.Test((gpu.Ins(0, "NOP"),), (0,) * 64, 1)
    assert gpu.check(gpu.build(gpu.original(), tmp_path), t)["field"] == "hang"
    fixed = gpu.original().replace("next_pc[THREADS_PER_BLOCK-1]", "next_pc[0]")
    assert gpu.check(gpu.build(fixed, tmp_path), t) is None


@sim
def test_npu_matches_reference_and_shows_a_bug(tmp_path):
    import npu
    v = npu.build(npu.original(), tmp_path)
    assert all(npu.check(v, npu.generate(s), s) is None for s in range(6))
    v = npu.build(npu.inject(npu.BUGS[0]["id"]), tmp_path)
    assert any(npu.check(v, npu.generate(s), s) for s in range(60))


@sim
def test_debug_says_nothing_about_a_clean_design(tmp_path, monkeypatch):
    import debug
    monkeypatch.setattr(debug, "RUNS", tmp_path)
    monkeypatch.setattr(debug, "REGRESSION", range(2000, 2006))
    said = []
    assert debug.debug("cpu", cpu.GOLDEN.read_text(encoding="utf-8"), "clean", say=said.append) is None
    assert "Nothing to debug" in said[-1]
