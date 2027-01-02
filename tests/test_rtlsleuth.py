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


def test_platform_recognises_designs_and_replays_a_saved_run():
    import app
    assert app.detect(cpu.GOLDEN.read_text(encoding="utf-8")) == "cpu"
    assert app.detect("module something_else(input a); endmodule") is None
    folders = sorted((cpu.HERE / "demo").glob("*/said.json"))
    assert folders
    for f in folders:
        said, s, running = app.saved_run(f.parent, 0.5)
        assert running and s is None                                   # nothing of the future is visible
        said, s, running = app.saved_run(f.parent, json.loads(f.read_text(encoding="utf-8"))[1][0] + 30)
        assert running and s["steps"] and "grade" not in s and not s["patch"]
        said, s, running = app.saved_run(f.parent, 1e9)
        assert not running and s["grade"]["hidden"]["passed"] == s["grade"]["hidden"]["total"]


FAILS = ["ERROR a=0 y=2", "ERROR a=0", "ERROR: 0 expected, got 1", "Mismatch: 0 vs 1", "FAIL: 0/4 tests passed", "TEST_FAILED", "error_count = 4", "Test not passed", "Simulation OK=0",
         "15 of 20 tests passed", "Passed: 15/20", "test 15: BAD", "q does not match", "Clear test failed", "errors=3 tests=10"]
PASSES = ["Errors: 0", "Number of errors found so far = 0", "0 of 10 failed", "0 mismatches", "Passed 10, Failed 0", "Test 3: parity error detection ... PASS", "All tests passed", "20 of 20 tests passed"]


@pytest.mark.parametrize("line", FAILS)
def test_failing_testbench_output_is_never_a_pass(line):
    import custom
    custom.P = {"expected": {}, "texts": {}}
    assert custom.judge([(0.0, line, 0), (1.0, "simulation finished", 0)], 0, "tb")


@pytest.mark.parametrize("line", PASSES)
def test_passing_testbench_output_is_not_a_failure(line):
    import custom
    custom.P = {"expected": {}, "texts": {}}
    assert custom.judge([(0.0, "Testing error recovery", 0), (1.0, line, 0)], 0, "tb") is None and custom.is_good(line)


def test_uploaded_design_fails_and_its_patch_applies(tmp_path):
    """Two files with Windows line ends, no final newline and a testbench of their own."""
    import custom
    files = [{"name": "add.v", "text": "module add(input [3:0] a, b, output [4:0] y);\r\n  assign y = a - b;\r\nendmodule"},
             {"name": "top.v", "text": "module top(input clk, input [3:0] a, b, output reg [4:0] q);\n  wire [4:0] y;\n  add u(a, b, y);\n  always @(posedge clk) q <= y;\nendmodule\n"},
             {"name": "tb.v", "text": "module tb;\n  reg clk = 0; reg [3:0] a = 3, b = 2; wire [4:0] q;\n  top u(clk, a, b, q);\n  always #5 clk = ~clk;\n"
                                      "  initial begin\n    @(posedge clk); #1;\n    if (q !== 5) $display(\"ERROR q=%0d\", q); else $display(\"PASS\");\n    $finish;\n  end\nendmodule\n"}]
    assert [f["role"] for f in custom.inspect(files)] == ["design", "design", "testbench"]
    text = custom.save(tmp_path, files)
    custom.first_run(text)
    assert custom.check(custom.build(text, tmp_path), custom.generate(0))["got"] == "ERROR q=1"
    fixed = text.replace("a - b", "a + b")
    assert custom.check(custom.build(fixed, tmp_path), custom.generate(0)) is None
    p = custom.patch(text, fixed)
    assert "a/add.v" in p and "top.v" not in p and "\\ No newline at end of file" in p
    assert custom.restore("add.v", custom.split(fixed)["add.v"]) == files[0]["text"].replace("a - b", "a + b")


def session(folder, monkeypatch, design, bench):
    import custom
    text = custom.save(folder, [{"name": "top.v", "text": design}, {"name": "tb.v", "text": bench}])
    custom.first_run(text)
    (folder / "input.v").write_text(text, encoding="utf-8", newline="\n")
    monkeypatch.setattr(custom.target_session, "SESSIONS", folder)
    return custom.Session("design", "D", "test", target="custom", source=str(folder / "input.v"))


@yosys
def test_long_run_keeps_the_waveform_before_the_failure(tmp_path, monkeypatch):
    """A big waveform is recorded again, only the last cycles; the trace starts at the output that is wrong, not at the first one."""
    import custom
    monkeypatch.setattr(custom, "BIG", 0)
    monkeypatch.setattr(custom, "WINDOW", 20)
    s = session(tmp_path, monkeypatch, "module top(input clk, rst, output reg [9:0] n, output reg odd);\n  always @(posedge clk) n <= rst ? 0 : n + 1;\n"
                                       "  always @(posedge clk) odd <= rst ? 0 : n == 249 ? odd : ~odd;\n  reg [3:0] cfg;\n  always @(posedge clk) if (rst) cfg <= 7;\nendmodule\n",
                "module tb;\n  reg clk = 0, rst = 1; wire [9:0] n; wire odd;\n  top u(clk, rst, n, odd);\n  always #5 clk = ~clk;\n  always @(negedge clk) if (!rst && odd !== n[0]) begin\n"
                "    $display(\"ERROR n=%0d odd=%b\", n, odd); $finish;\n  end\n  initial begin repeat (3) @(negedge clk); rst = 0; #5000 $display(\"PASS\"); $finish; end\nendmodule\n")
    d = s.c["diff"]
    assert "n=250" in d["got"] and d["start"] == d["cycle"] - 19 and f"the waveform starts at cycle {d['start']}" in s.call("case", {"reason": "test"})
    out = s.call("values", {"signals": ["n", "odd"], "start": d["cycle"] - 1, "end": d["cycle"], "reason": "test"})
    assert "0xfa" in out and "x" not in out.replace("0x", "")
    assert "written before the waveform starts" in s.call("why", {"signal": "cfg", "cycle": d["cycle"], "reason": "test"})


@yosys
def test_trace_starts_at_the_output_with_another_value(tmp_path, monkeypatch):
    import custom
    design = "module top(input clk, input [3:0] a, output reg [3:0] first, output reg [3:0] second);\n  always @(posedge clk) first <= a;\n  always @(posedge clk) second <= a - 1;\nendmodule\n"
    bench = ("module tb;\n  reg clk = 0; reg [3:0] a = 3; wire [3:0] first, second;\n  top u(clk, a, first, second);\n  always #5 clk = ~clk;\n"
             "  initial begin repeat (4) begin @(negedge clk); $display(\"first=%0d second=%0d\", first, second); a = a + 1; end $finish; end\nendmodule\n")
    files = [{"name": "top.v", "text": design}, {"name": "tb.v", "text": bench},
             {"name": "expected.txt", "text": "first=3 second=4\nfirst=4 second=5\nfirst=5 second=6\nfirst=6 second=7\n", "role": "expected"}]
    text = custom.save(tmp_path, files)
    custom.first_run(text)
    (tmp_path / "input.v").write_text(text, encoding="utf-8", newline="\n")
    monkeypatch.setattr(custom.target_session, "SESSIONS", tmp_path)
    s = custom.Session("design", "D", "test", target="custom", source=str(tmp_path / "input.v"))
    assert s.call("why", {"reason": "test"}).startswith("second = ")


def test_delays_in_specify_blocks_count(tmp_path):
    import custom
    files = [{"name": "top.v", "text": "`timescale 1ns/1ns\nmodule top(input a, output y);\n  buf (y, a);\n  specify (a => y) = 3; endspecify\nendmodule\n"},
             {"name": "tb.v", "text": "`timescale 1ns/1ns\nmodule tb;\n  reg a = 0; wire y;\n  top u(a, y);\n  initial begin #10 a = 1; #2 if (y !== 0) $display(\"ERROR too early\");\n"
                                      "    #2 if (y !== 1) $display(\"ERROR too late\"); else $display(\"PASS\"); $finish; end\nendmodule\n"}]
    text = custom.save(tmp_path, files)
    custom.first_run(text)
    assert custom.check(custom.build(text, tmp_path), custom.generate(0)) is None


@yosys
def test_trace_of_a_register_that_was_never_written(tmp_path, monkeypatch):
    """It took twice as long with every cycle, so the answer never came."""
    s = session(tmp_path, monkeypatch, "module top(input clk, rst_n, we, d, output reg q);\n  reg seen;\n  always @(posedge clk or negedge rst_n)\n    if (!rst_n) seen <= 0;\n"
                                       "    else if (we) seen <= d;\n  always @(posedge clk) q <= seen;\nendmodule\n",
                "module tb;\n  reg clk = 0, rst_n = 1, we = 0, d = 1; wire q;\n  top u(clk, rst_n, we, d, q);\n  always #5 clk = ~clk;\n"
                                      "  initial begin\n    #1 rst_n = 0; #1 rst_n = 1;\n    repeat (300) @(posedge clk);\n"
                                      "    #1 if (q !== 1) $display(\"ERROR q=%b\", q); else $display(\"PASS\");\n    $finish;\n  end\nendmodule\n")
    out = s.call("why", {"signal": "seen", "cycle": 299, "reason": "test"})
    assert "seen = 0 in cycle 299" in out and "not written by any clock edge" in out and out.count("seen =") == 1


def test_included_design_file_other_encoding_and_name(tmp_path):
    """The repaired line is in an included file with a Chinese name and Big5 comments; the bytes around it stay the same."""
    import custom
    raw = "// \u8a08\u6578\u5668\r\nmodule inv(input [3:0] x, output [3:0] y);\n  assign y = -x; // \u53cd\u76f8\r\nendmodule\n".encode("cp950")
    files = [{"name": "\u53cd\u76f8.v", "text": raw.decode("latin-1"), "bytes": True},
             {"name": "top.v", "text": '`include "\u53cd\u76f8.v"\nmodule top(input [3:0] x, output [3:0] y);\n  inv u(x, y);\nendmodule\n'},
             {"name": "tb.v", "text": 'module tb;\n  reg [3:0] x = 5; wire [3:0] y;\n  top u(x, y);\n  initial begin #1 if (y !== 10) $display("FAIL"); else $display("PASS"); $finish; end\nendmodule\n'}]
    text = custom.save(tmp_path, files)
    custom.first_run(text)
    assert custom.check(custom.build(text, tmp_path), custom.generate(0))
    fixed = text.replace("= -x", "= ~x")
    assert custom.check(custom.build(fixed, tmp_path), custom.generate(0)) is None
    custom.deliver(tmp_path, fixed)
    assert (tmp_path / "fixed" / "\u53cd\u76f8.v").read_bytes() == raw.replace(b"= -x", b"= ~x")
    assert (tmp_path / "fixed" / "top.v").read_bytes() == files[1]["text"].encode("utf-8")
    assert b"top.v" not in custom.patch(text, fixed, raw=True)


def test_trace_ignores_lines_that_are_not_compiled():
    import trace
    text = "`define A\n`ifdef A\nx1\n`ifdef B\nx2\n`elsif A\nx3\n`else\nx4\n`endif\n`else\nx5\n`endif\n`ifndef B\nx6\n`else\nx7\n`endif\n// `ifdef B\nx8\n`ifdef SYNTHESIS\nx9\n`else\nx10\n`endif\n"
    lines, off = text.splitlines(), trace.skipped(text)
    assert [l for i, l in enumerate(lines, 1) if i in off and l[0] == "x"] == ["x2", "x4", "x5", "x7"]
    assert not trace.skipped('`include "a.vh"\n`ifdef B\nx\n`endif\n')
    cpu_text = cpu.GOLDEN.read_text(encoding="utf-8")
    bad = [i for i, l in enumerate(cpu_text.splitlines(), 1) if "rvfi_rd_addr <=" in l and "^ 1" in l]
    assert bad and set(bad) <= trace.skipped(cpu_text)


@yosys
def test_line_and_cycle_without_a_timescale(tmp_path, monkeypatch):
    """A constant in the other branch belongs to the other line. Without a timescale the unit is a second, and the large numbers are not exact."""
    design = ("module top(input clk, s, output reg [3:0] q, output reg r);\n  always @(posedge clk)\n    case (s)\n      1'b0: q <= 4'd5;\n      default: q <= 4'd6;\n    endcase\n"
              "  always @(posedge clk)\n    if (s)\n      r <= 1'b0;\n    else\n      r <= 1'b1;\nendmodule\n")
    bench = ("module tb;\n  reg clk = 0, s = 0; wire [3:0] q; wire r;\n  top u(clk, s, q, r);\n  always #5 clk = ~clk;\n  always @(negedge clk) s = ~s;\n"
             "  initial begin repeat (60) @(posedge clk); $display(\"ERROR\"); $finish; end\nendmodule\n")
    t = session(tmp_path, monkeypatch, design, bench).tracer()
    for c in range(2, 58):
        s = int(t.value("s", c - 1))
        assert int(t.value("q", c), 2) == 5 + s and t.step("q", c)["line"] == 4 + s
        assert int(t.value("r", c)) == 1 - s and t.step("r", c)["line"] == (9 if s else 11)


@yosys
@pytest.mark.parametrize("taken, decl", [("begin q[7:4] <= 4'd1; q[3:0] <= 4'd5; end", ""), ("for (i = 0; i < 8; i = i + 1) q[i] <= 1'b1;", "integer i;"),
                                         ("if (a) q <= 5; else q <= 6;", ""), ("case (a) 1'b0: q <= 5; default: q <= 6; endcase", ""), ("q <= 4'sb1000;", "")])
def test_constant_in_parts_or_with_others_on_its_line(tmp_path, monkeypatch, taken, decl):
    design = (f"module top(input clk, s, a, input [7:0] d, output reg [7:0] q);\n  {decl}\n  always @(posedge clk)\n    if (s)\n      {taken}\n    else\n      q <= d;\nendmodule\n")
    bench = ("module tb;\n  reg clk = 0, s = 0, a = 0; reg [7:0] d = 3; wire [7:0] q;\n  top u(clk, s, a, d, q);\n  always #5 clk = ~clk;\n  always @(negedge clk) {s, a} = {s, a} + 1;\n"
             "  initial begin repeat (20) @(posedge clk); $display(\"ERROR\"); $finish; end\nendmodule\n")
    t = session(tmp_path, monkeypatch, design, bench).tracer()
    for c in range(3, 18):
        assert t.step("q", c)["line"] == (5 if t.value("s", c - 1) == "1" else 7)


def test_plain_numbers():
    import trace
    assert [trace.constant(x, 4) for x in (" 4'd6;", "0;", " #1 1'b1;", "8'hF3;", "a + 1;", "{4{1'b0}};", "4'bx;", "4'sb1000;")] == [6, 0, 1, 3, None, None, None, None]


def test_agent_gets_the_whole_prompt_and_its_limits(tmp_path, monkeypatch):
    """Claude Code can be a claude.cmd (npm on Windows): an argument with a line end would cut off everything after it, also the tool limits."""
    import run
    (tmp_path / "fake.py").write_text("import json, pathlib, sys\npathlib.Path(__file__).with_name('got.json').write_text(json.dumps([sys.argv[1:], sys.stdin.buffer.read().decode('utf-8')]))\n")
    fake = tmp_path / ("claude.cmd" if os.name == "nt" else "claude")
    fake.write_text(f'@"{sys.executable}" "{tmp_path / "fake.py"}" %*\n' if os.name == "nt" else f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path / "fake.py"}" "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(fake))
    prompt = "first line\nsecond \u884c & \"quoted\" %PATH%\n"
    with pytest.raises(RuntimeError):                         # the fake one leaves no log
        run.agent({"id": "x"}, prompt, ["case", "why"], tmp_path / "log.json", "haiku", 60)
    args, text = json.loads((tmp_path / "got.json").read_text())
    assert text == prompt and "--strict-mcp-config" in args and args[args.index("--tools") + 1] == "" and args[args.index("--model") + 1] == "haiku"
    assert args[args.index("--allowedTools") + 1] == "mcp__rtl__case,mcp__rtl__why"
    monkeypatch.setenv("CLAUDE_BIN", str(tmp_path / "missing"))
    with pytest.raises(RuntimeError, match="Claude Code cannot be started"):
        run.agent({"id": "x"}, prompt, ["case"], tmp_path / "log.json", "haiku", 60)


def test_missing_simulator_is_named():
    with pytest.raises(RuntimeError, match="iverilog not found"):
        cpu.sh(["no_such_folder/iverilog", "-V"])


@yosys
def test_register_written_only_by_the_first_edge(tmp_path, monkeypatch):
    s = session(tmp_path, monkeypatch, "module top(input clk, load, input [3:0] d, output reg [3:0] cycle, output [3:0] y);\n  reg [3:0] cfg;\n  always @(posedge clk) if (load) cfg <= d + 1;\n"
                                       "  always @(posedge clk) cycle <= 0;\n  assign y = cfg;\nendmodule\n",
                "module tb;\n  reg clk = 0, load = 1; reg [3:0] d = 5; wire [3:0] cycle, y;\n  top u(clk, load, d, cycle, y);\n  always #5 clk = ~clk;\n"
                "  initial begin @(negedge clk) load = 0; repeat (20) @(negedge clk); if (y !== 5) $display(\"ERROR y=%0d\", y); $finish; end\nendmodule\n")
    out = s.call("why", {"signal": "cfg", "cycle": 15, "reason": "test"})
    assert "cfg = 0x6 in cycle 1, unchanged until cycle 15" in out and "cfg <= d + 1" in out and "d=0x5" in out


def test_compiler_message_is_the_real_one_and_no_inputs(tmp_path, monkeypatch):
    """A specify path that Icarus cannot use must not hide the mistake in the design; a design without inputs has no event to watch."""
    import custom
    bench = "module tb;\n  reg [1:0] a = 0; wire [1:0] y;\n  top u(a, y);\n  initial begin #10 $display(\"PASS\"); $finish; end\nendmodule\n"
    good = "`timescale 1ns/1ns\nmodule top(input [1:0] a, output [1:0] y);\n  assign y = a;\n  specify (a[0] => y[0]) = 1; (a[1] => y[1]) = 1; endspecify\nendmodule\n"
    text = custom.save(tmp_path, [{"name": "top.v", "text": good}, {"name": "tb.v", "text": bench}])
    custom.first_run(text)
    with pytest.raises(cpu.CompileError, match="nothere"):
        custom.build(text.replace("assign y = a;", "assign y = a + nothere;"), tmp_path)
    monkeypatch.setitem(custom.P, "where", {"tb": "tb.u"})
    monkeypatch.setattr(custom, "ports", lambda: ([["y", "output", 1]], None))
    assert "always" not in custom.watch("tb")
