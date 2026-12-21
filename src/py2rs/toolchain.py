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
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Result:
    stdout: str
    stderr: str
    code: int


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
        r = subprocess.run(self._cmd(args), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=_NO_WINDOW)
        if r.returncode != 0:
            raise RuntimeError("rustc failed:\n" + r.stderr)
        return exe

    def run(self, exe: Path, stdin: str = "", timeout: float = 30) -> Result:
        target = _wsl_path(exe) if self.wsl else str(exe)
        # Bytes, not text mode: on Windows text mode would turn each "\n" of the
        # input into "\r\n" before it reaches a Linux program running in WSL.
        r = subprocess.run(self._cmd([target]), input=stdin.encode("utf-8"), capture_output=True,
                           timeout=timeout, creationflags=_NO_WINDOW)
        return Result(_text(r.stdout), _text(r.stderr), r.returncode)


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
                           capture_output=True, text=True, creationflags=_NO_WINDOW)
        path = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        if r.returncode == 0 and path:
            return Toolchain(path, wsl=True)
    raise NoRust("rustc was not found. Install Rust from https://rustup.rs"
                 + (" inside WSL" if sys.platform == "win32" else ""))


def compile_and_run(rust_source: str, stdin: str = "", timeout: float = 30, checks: bool = False) -> Result:
    tc = find()
    base = Path(tempfile.gettempdir()) / "py2rs"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as d:
        exe = tc.compile(rust_source, Path(d), checks=checks)
        return tc.run(exe, stdin, timeout)
