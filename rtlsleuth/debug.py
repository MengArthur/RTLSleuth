"""Debug a design: run the regression, let the agent find and fix what is wrong, check the result.

  python debug.py fifo.v fifo_tb.v             your own design with its testbench (and, if needed, expected.txt, spec.md, include and data files)
  python debug.py my_cpu.v --design cpu        a version of PicoRV32 (same ports)
  python debug.py my_npu.v --design npu        a version of npu/npu.v
  python debug.py --sample cpu-a               an example with unknown problems (cpu-a, cpu-b, npu-a, gpu)

Nothing is known about the bugs in advance. Results are in runs/<name>/: patch.diff to review, fixed.v, report.md, and the session with every step.
"""
import argparse
import importlib
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cpu
import custom
import run
import rv32
import shrink
from target_session import TOOLS, check_all

RUNS = cpu.HERE / "runs"
REGRESSION, EXTRA = range(2000, 2100), range(5000, 6300)
SAMPLES = {"cpu-a": "Sample: RISC-V CPU, revision A", "cpu-b": "Sample: RISC-V CPU, revision B", "npu-a": "Sample: NPU, revision A", "gpu": "tiny-gpu, as published on GitHub"}
CONTENT = {"cpu-a": "lh-unsigned rem-sign branch-flush", "cpu-b": "imm-unsigned sh-data divu-signed lb-unsigned", "npu-a": "sum-18-bits skew-column-5 settle-short"}


def sample(name):
    """(design, source text) of an example."""
    if name == "gpu":
        import gpu
        gpu.fetch()
        return "gpu", gpu.original()
    design = name.split("-")[0]
    module = importlib.import_module("bugs" if design == "cpu" else "npu")
    return design, module.inject(*CONTENT[name].split())


def check(design, text, seeds):
    """(number of failing tests, number of tests)"""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        if design == "cpu":
            f = Path(d, "cpu.v")
            f.write_text(text, encoding="utf-8", newline="\n")
            v = cpu.build(f, Path(d, "cpu.vvp"))
            with ThreadPoolExecutor(shrink.WORKERS) as ex:
                res = list(ex.map(lambda s: cpu.check(v, *rv32.generate(s), seed=s), seeds))
        else:
            t = importlib.import_module(design)
            res = check_all(t, t.build(text, d), seeds)
    return sum(r is not None for r in res), len(res)


PROMPT = run.MORE.replace("A new RISC-V CPU fails many tests.", "A new design fails its testbench.")


def debug(design, text, name, model="haiku", say=print, files=None, owner=None):
    """Returns the session log, or None if the regression finds nothing. files: the design and testbench files of its owner (design "custom").
    owner: name and original text of the file of a built-in design, for the patch."""
    folder = RUNS / name
    folder.mkdir(parents=True, exist_ok=True)
    regression, extra = REGRESSION, EXTRA
    if files:
        text = custom.save(folder, files)
    source, f = folder / "input.v", folder / f"{name}.json"
    source.write_text(text, encoding="utf-8", newline="\n")
    say("Compiling the design and running its testbench ..." if files else "Running the regression ...")
    if files:
        custom.first_run(text)
        regression = range(custom.P["seeds"])
        extra = range(4000, 4000 + 3 * len(regression)) if custom.P["seed"] else regression
    bad, n = check(design, text, regression)
    kind = "" if files else "random "
    if not bad:
        say(f"Regression clean: all {n} {kind}tests pass. Nothing to debug." if n > 1 else "Regression clean: the testbench passes. Nothing to debug.")
        return None
    say(f"Regression: {bad} of {n} {kind}tests fail. The agent is looking for the causes ...")
    skill = (cpu.HERE / "skills" / "rtl-debug" / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[2]
    log = run.agent({"kind": "design", "design": design, "source": str(source), "folder": str(folder), "id": name, "model": model}, (PROMPT if files else run.MORE) + "\nWrite in English.\n\n" + skill,
                    TOOLS["D"], f, model, 5400)
    fixed = run.apply(text, log["patch"])
    new = not files or bool(custom.P["seed"])
    say(f"Checking the fixed design with {len(extra)} new tests ..." if new else "Running the testbench on the fixed design ...")
    try:
        bad, n = check(design, fixed, extra)
        log["grade"] = {"compiled": True, "hidden": {"passed": n - bad, "total": n}, "proof": None}
    except cpu.CompileError:
        log["grade"] = {"compiled": False, "hidden": {"passed": 0, "total": len(extra)}, "proof": None}
    log["grade"]["new_tests"] = new
    if owner and not files:
        custom.P = {"files": [owner], "file": owner["name"]}
        if log.get("finish"):
            log["finish"]["file"] = owner["own"]
    diff = log["patch"].encode("utf-8")
    if files or owner:
        log["patch"], diff = custom.patch(text, fixed), custom.patch(text, fixed, raw=True)
        custom.deliver(folder, fixed)
    f.write_text(json.dumps(log, indent=1), encoding="utf-8", newline="\n")
    (folder / "fixed.v").write_text(fixed, encoding="utf-8", newline="\n")
    (folder / "patch.diff").write_bytes(diff)
    (folder / "report.md").write_text(report(log), encoding="utf-8", newline="\n")
    g = log["grade"]["hidden"]
    say(f"Done: {g['passed']} of {g['total']} {'new ' if new else ''}tests pass." if log["grade"]["compiled"] else "Done: the changed design does not compile.")
    return log


def report(log):
    """What an engineer needs to review the fix."""
    g = log["grade"]["hidden"]
    ok = log["grade"]["compiled"] and g["passed"] == g["total"]
    first = next((x["result"] for x in log["steps"] if x["tool"] == "case"), "")
    o = [f"# Debug report: {log['id']}", "", f"**Status:** {'fixed, all new tests pass' if ok else 'NOT fixed'}", "", "## First failure, shortened", "", "```", first.strip(), "```", "", "## What the agent changed, in order", ""]
    tests = iter([x["result"].split("\n")[0] for x in log["steps"] if x["tool"] == "test"])
    for x in log["steps"]:
        if x["tool"] == "edit" and x["ok"]:
            o.append(f"- {x['say']}")
        elif x["tool"] == "test":
            o.append(f"  - test: {next(tests)}")
    u = log.get("usage", {})
    return "\n".join(o + ["", "## All changes", "", "```diff", log["patch"].rstrip() or "(none)", "```", "", "## Verification", "", f"{g['passed']} of {g['total']} " + ("random tests that the agent never saw pass." if log["grade"].get("new_tests", True) else "runs of the testbench pass. The testbench has no random seed, so there are no new tests: "
                                                                                      "check that the change is right in general, not only for this test."),
                          "", f"{u.get('model', log['model'])}, {len(log['steps'])} tool calls, {u.get('seconds', '?')} s, ${u.get('cost_usd') or 0:.3f}. Review the diff before you merge it.", ""])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="*")
    ap.add_argument("--design", choices=["cpu", "npu", "gpu"])
    ap.add_argument("--sample", choices=list(SAMPLES))
    ap.add_argument("--model", default="haiku")
    a = ap.parse_args()
    if bool(a.file) == bool(a.sample):
        ap.error("give your files, or --sample")
    files = [custom.read(x) for x in a.file] if a.file and not a.design else None
    design, text = sample(a.sample) if a.sample else (a.design or "custom", "\n".join(custom.normal(custom.read(x)["text"]) for x in a.file))
    name = f"{a.sample or Path(a.file[0]).stem}_{int(time.time())}"
    owner = custom.inspect([custom.read(a.file[0])])[0] if a.design and len(a.file) == 1 else None
    try:
        log = debug(design, text, name, a.model, files=files, owner=owner)
    except custom.Problem as e:
        sys.exit(str(e))
    except cpu.CompileError as e:
        sys.exit(f"the design does not compile:\n{e}")
    except RuntimeError as e:                              # a missing program, or the agent could not run
        sys.exit(str(e))
    if log:
        print(f"{RUNS / name}: patch.diff, fixed.v, report.md")
