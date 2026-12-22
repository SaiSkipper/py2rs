"""Find rustc, compile a translated program and run it.

On Linux and macOS this uses rustc from PATH (or ~/.cargo/bin). On Windows
it uses rustc inside WSL when there is no native one: Windows' Smart App
Control can refuse to start freshly built, unsigned programs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

COMPILE_TIMEOUT = 300.0  # seconds; rustc on a few thousand lines takes well under a minute
OUTPUT_LIMIT = 4_000_000  # bytes of output kept from a run; past it the program is stopped


@dataclass
class Result:
    stdout: str
    stderr: str
    code: int | None  # None when the program was stopped (timed_out or cut)
    timed_out: bool = False
    cut: bool = False  # printed more than OUTPUT_LIMIT and was stopped


class NoRust(Exception):
    pass


# Keep wsl.exe from flashing a console window when called from the windowed app.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _wsl_path(p: Path) -> str:
    drive, rest = os.path.splitdrive(str(p.resolve()))
    return "/mnt/" + drive[0].lower() + rest.replace("\\", "/")


@dataclass
class Toolchain:
    rustc: str
    wsl: bool = False

    def _cmd(self, args: list[str]) -> list[str]:
        if not self.wsl:
            return args
        script = " ".join("'" + a.replace("'", "'\\''") + "'" for a in args)
        return ["wsl.exe", "-e", "bash", "-c", script]

    def compile(self, rust_source: str, workdir: Path, opt: bool = True, checks: bool = False) -> Path:
        """checks: build with overflow checks (the plain-Rust translation relies
        on them to stop at an i64 overflow, as Python's ints never overflow)."""
        src = workdir / "main.rs"
        exe = workdir / "main"
        src.write_text(rust_source, encoding="utf-8")
        p = lambda x: _wsl_path(x) if self.wsl else str(x)  # noqa: E731
        args = [self.rustc, "--edition", "2024", "-o", p(exe), p(src)]
        if opt:
            args.insert(1, "-O")
        if checks:
            args[1:1] = ["-C", "overflow-checks=on", "-A", "arithmetic_overflow"]
        try:
            # stdin=DEVNULL: wsl.exe would otherwise read away the input meant for the program.
            r = subprocess.run(self._cmd(args), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=COMPILE_TIMEOUT, creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"rustc failed:\nit did not finish in {COMPILE_TIMEOUT:.0f} seconds") from None
        if r.returncode != 0:
            raise RuntimeError("rustc failed:\n" + r.stderr)
        return exe

    def run(self, exe: Path, stdin: str = "", timeout: float = 30, limit: int = OUTPUT_LIMIT) -> Result:
        """Run a compiled program, keeping at most `limit` bytes of its output."""
        target = _wsl_path(exe) if self.wsl else str(exe)
        # Bytes, not text mode: on Windows text mode would turn each "\n" of the
        # input into "\r\n" before it reaches a Linux program running in WSL.
        return run_capped(self._cmd([target]), stdin.encode("utf-8"), timeout, limit)

    def linux_python(self, script: Path, stdin: str = "", timeout: float = 30) -> Result | None:
        """Run the Python program on the system the Rust program runs on, when that is WSL.
        `x ** y` on floats comes from the system's C library, and Windows and Linux can
        differ in the last digit. None when it is the same system, or has no Python."""
        if not self.wsl:
            return None
        r = run_capped(self._cmd(["python3", "-I", "-u", "-X", "utf8", _wsl_path(script)]),
                       stdin.encode("utf-8"), timeout)
        return None if r.code in (126, 127) else r

    def run_attached(self, exe: Path) -> int:
        """Run a compiled program on this terminal: its own input and output."""
        target = _wsl_path(exe) if self.wsl else str(exe)
        if self.wsl and not sys.stdin.isatty():
            # Piped input on Windows ends its lines with "\r\n"; Python on
            # Windows reads that as "\n", a Linux program in WSL would keep the "\r".
            data = sys.stdin.buffer.read().replace(b"\r\n", b"\n")
            return subprocess.run(self._cmd([target]), input=data).returncode
        return subprocess.run(self._cmd([target])).returncode


def run_capped(cmd: list[str], stdin: bytes, timeout: float, limit: int = OUTPUT_LIMIT, **popen) -> Result:
    """subprocess.run with a time limit and an output limit: a program that
    prints forever, or never ends, is stopped and what it printed so far kept."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=_NO_WINDOW, **popen)
    bufs = [bytearray(), bytearray()]
    cut = threading.Event()

    def pump(stream, buf: bytearray) -> None:
        while chunk := stream.read1(65536):
            room = limit - len(buf)
            buf += chunk[:max(room, 0)]
            if len(chunk) > room and not cut.is_set():
                cut.set()
                p.kill()
        stream.close()

    def feed() -> None:
        try:
            if stdin:
                p.stdin.write(stdin)
        except OSError:
            pass  # the program ended without reading all of its input
        finally:
            try:
                p.stdin.close()
            except OSError:
                pass

    threads = [threading.Thread(target=pump, args=(p.stdout, bufs[0]), daemon=True),
               threading.Thread(target=pump, args=(p.stderr, bufs[1]), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for t in threads:
        t.start()
    timed_out = False
    try:
        code: int | None = p.wait(timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        p.kill()
        p.wait()
        code = None
    for t in threads:
        t.join(5)
    if cut.is_set():
        code = None
    return Result(_text(bytes(bufs[0])), _text(bytes(bufs[1])), code, timed_out, cut.is_set())


def _text(data: bytes) -> str:
    """What text mode would give: UTF-8, with Windows line endings read as "\n"."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


def find() -> Toolchain:
    env = os.environ.get("PY2RS_RUSTC")
    if env:
        return Toolchain(env)
    found = shutil.which("rustc")
    if found and sys.platform != "win32":
        return Toolchain(found)
    cargo = Path.home() / ".cargo" / "bin" / "rustc"
    if sys.platform != "win32" and cargo.exists():
        return Toolchain(str(cargo))
    if sys.platform == "win32" and shutil.which("wsl.exe"):
        r = subprocess.run(["wsl.exe", "-e", "bash", "-c",
                            'command -v rustc || ls "$HOME/.cargo/bin/rustc" 2>/dev/null'],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, creationflags=_NO_WINDOW)
        path = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        if r.returncode == 0 and path:
            return Toolchain(path, wsl=True)
    raise NoRust("rustc was not found. Install Rust from https://rustup.rs"
                 + (" inside WSL" if sys.platform == "win32" else ""))


def compile_and_run_attached(rust_source: str, checks: bool = False) -> int:
    """Compile, then run on this terminal (`python -m py2rs prog.py --run`).
    Raises RuntimeError when rustc fails."""
    tc = find()
    with tempfile.TemporaryDirectory(prefix="py2rs-") as d:
        exe = tc.compile(rust_source, Path(d), checks=checks)
        return tc.run_attached(exe)
