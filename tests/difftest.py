"""Differential tests: every program in tests/cases runs under Python and, after
translation, as compiled Rust. Standard output, the exit code and the last
line of standard error (the exception) must be identical.

A case may declare what the Rust side must do instead, in a comment:

    # expect: stop        the Rust program stops (exit code 3) at a point where
                          Python goes on; output up to that point must match.

Input for a case goes in a file next to it with the extension .stdin.

Run:  python tests/difftest.py [-k NAME] [-j JOBS] [--keep DIR]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from py2rs import Unsupported, toolchain, translate  # noqa: E402
from py2rs.clean import translate_clean  # noqa: E402

CASES = ROOT / "tests" / "cases"
EXAMPLES = ROOT / "src" / "py2rs" / "examples"


@dataclass
class Outcome:
    name: str
    ok: bool
    detail: str = ""
    clean: str = ""  # why the plain-Rust translation was not used ("" when it was)


def last_line(text: str) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def run_python(path: Path, stdin: str) -> toolchain.Result:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-I", "-X", "utf8", str(path)], input=stdin, capture_output=True,
                       text=True, encoding="utf-8", env=env, timeout=120)
    return toolchain.Result(r.stdout, r.stderr, r.returncode)


def check_source(name: str, source: str, stdin: str, py_path: Path, tc: toolchain.Toolchain,
                 workdir: Path, expect_stop: bool = False) -> Outcome:
    outcome = compare(name, source, stdin, run_python(py_path, stdin), tc, workdir, expect_stop)
    if not outcome.ok and (linux := tc.linux_python(py_path, stdin, timeout=120)):
        # Python on Windows and the Rust program in WSL use different C libraries for float `**`.
        again = compare(name, source, stdin, linux, tc, workdir, expect_stop)
        if again.ok:
            return again
    return outcome


def compare(name: str, source: str, stdin: str, expected: toolchain.Result, tc: toolchain.Toolchain,
            workdir: Path, expect_stop: bool) -> Outcome:
    try:
        rust = translate(source, name)
    except Unsupported as e:
        return Outcome(name, False, "refused: " + e.render(source, name))
    d = workdir / Path(name).stem
    d.mkdir(parents=True, exist_ok=True)
    try:
        exe = tc.compile(rust, d, opt=False)
    except RuntimeError as e:
        return Outcome(name, False, str(e)[:4000])
    got = tc.run(exe, stdin, timeout=120)
    if expect_stop:
        if got.code != 3 or "py2rs: stopped" not in got.stderr:
            return Outcome(name, False, f"expected a py2rs stop, got exit {got.code}\n{got.stderr}")
        if not expected.stdout.startswith(got.stdout):
            return Outcome(name, False, diff("stdout before the stop", expected.stdout, got.stdout))
        return check_clean(name, source, stdin, expected, tc, d, expect_stop)
    if got.stdout != expected.stdout:
        return Outcome(name, False, diff("stdout", expected.stdout, got.stdout) + "\n" + got.stderr[-2000:])
    if got.code != expected.code:
        return Outcome(name, False, f"exit code: python {expected.code}, rust {got.code}\n"
                                    f"python stderr: {expected.stderr[-800:]}\nrust stderr: {got.stderr[-800:]}")
    if expected.code != 0 and last_line(expected.stderr) != last_line(got.stderr):
        return Outcome(name, False, f"error: python {last_line(expected.stderr)!r}\n"
                                    f"         rust   {last_line(got.stderr)!r}")
    return check_clean(name, source, stdin, expected, tc, d, expect_stop)


def check_clean(name: str, source: str, stdin: str, expected: toolchain.Result, tc: toolchain.Toolchain,
                d: Path, expect_stop: bool) -> Outcome:
    """The plain-Rust translation must print exactly what Python prints, and
    fail (panic) exactly where Python fails. It may only stop early (panic
    where Python goes on) in a case marked `# expect: stop`."""
    tr = translate_clean(source, name)
    if not tr.clean:
        return Outcome(name, True, clean=f"line {tr.line}: {tr.reason}")
    cd = d / "clean"
    cd.mkdir(exist_ok=True)
    try:
        exe = tc.compile(tr.rust, cd, opt=False, checks=True)
    except RuntimeError as e:
        return Outcome(name, False, "plain Rust: " + str(e)[:4000])
    got = tc.run(exe, stdin, timeout=120)
    if expected.code == 0 and got.code != 0:
        if expect_stop and expected.stdout.startswith(got.stdout):
            return Outcome(name, True)
        return Outcome(name, False, f"plain Rust failed where Python did not (exit {got.code})\n"
                                    + diff("stdout", expected.stdout, got.stdout) + "\n" + got.stderr[-1500:])
    if got.stdout != expected.stdout:
        return Outcome(name, False, "plain Rust: " + diff("stdout", expected.stdout, got.stdout)
                       + "\n" + got.stderr[-1500:])
    if (expected.code != 0) != (got.code != 0):
        return Outcome(name, False, f"plain Rust exit code {got.code}, python {expected.code}\n{got.stderr[-800:]}")
    return Outcome(name, True)


def diff(what: str, want: str, got: str) -> str:
    a, b = want.splitlines(), got.splitlines()
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return f"{what} differs at line {i + 1}:\n  python: {x!r}\n  rust:   {y!r}"
    return f"{what} differs in length: python {len(a)} lines, rust {len(b)} lines\n" \
           f"  python tail: {a[len(b):len(b) + 3]!r}\n  rust tail: {b[len(a):len(a) + 3]!r}"


def check_case(path: Path, tc: toolchain.Toolchain, workdir: Path) -> Outcome:
    source = path.read_text(encoding="utf-8")
    stdin_file = path.with_suffix(".stdin")
    stdin = stdin_file.read_text(encoding="utf-8") if stdin_file.exists() else ""
    expect_stop = "# expect: stop" in source
    return check_source(path.name, source, stdin, path, tc, workdir, expect_stop)


def run_all(cases: list[Path], jobs: int, keep: Path | None = None) -> list[Outcome]:
    tc = toolchain.find()
    holder = Path(keep) if keep else Path(tempfile.mkdtemp(prefix="py2rs-diff-"))
    holder.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        outcomes = list(pool.map(lambda p: check_case(p, tc, holder), cases))
    if not keep:
        if all(o.ok for o in outcomes):
            shutil.rmtree(holder, ignore_errors=True)
        else:
            print(f"build files kept in {holder}")
    return outcomes


def check_cli_run() -> str:
    """`python -m py2rs prog.py --run` runs the program on the command's own
    input and output, and returns its exit code. Empty when it does."""
    src = ROOT / "src"
    with tempfile.TemporaryDirectory() as d:
        prog = Path(d) / "greet.py"
        prog.write_text('name = input()\nprint("hi", name.upper(), -7 // 2)\nprint([1][len(name) - 3] + len(name))\n',
                        encoding="utf-8")
        for code, stdin, want in ((0, "ana\n", "hi ANA -4\n4\n"), (1, "x\n", "hi X -4\n")):
            r = subprocess.run([sys.executable, "-m", "py2rs", str(prog), "--run"], input=stdin, capture_output=True,
                               text=True, encoding="utf-8", env=dict(os.environ, PYTHONPATH=str(src)), timeout=300)
            if r.stdout != want or (r.returncode == 0) != (code == 0):
                return f"--run with input {stdin!r}: exit {r.returncode}, printed {r.stdout!r}\n{r.stderr[-800:]}"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", help="only cases whose name contains this")
    ap.add_argument("-j", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--keep", help="keep build files in this folder")
    args = ap.parse_args()
    # The examples shipped with the app are checked too (refused.py is meant to fail).
    examples = [p for p in sorted(EXAMPLES.glob("*.py")) if p.name != "refused.py"]
    cases = sorted(CASES.glob("*.py")) + examples
    if args.k:
        cases = [c for c in cases if args.k in c.name]
    outcomes = run_all(cases, args.j, Path(args.keep) if args.keep else None)
    failed = [o for o in outcomes if not o.ok]
    for o in outcomes:
        print(("PASS " if o.ok else "FAIL ") + o.name)
    for o in failed:
        print(f"\n--- {o.name}\n{o.detail}")
    clean = [o for o in outcomes if o.ok and not o.clean]
    for o in outcomes:
        if o.ok and o.clean:
            print(f"runtime  {o.name}: {o.clean}")
    print(f"\n{len(outcomes) - len(failed)} of {len(outcomes)} programs give identical results in Python and Rust")
    print(f"{len(clean)} of {len(outcomes)} are plain Rust; the others use the exact runtime")
    cli = "" if args.k else check_cli_run()
    if cli:
        print(f"\nFAIL python -m py2rs --run\n{cli}")
    return 1 if failed or cli else 0


if __name__ == "__main__":
    sys.exit(main())
