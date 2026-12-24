"""Runs a Python program the way `python -I -u -X utf8 program.py` does, inside this program.

The Windows download has no python.exe next to it: it starts itself once more to run the program (server.py).
"""

from __future__ import annotations

import builtins
import io
import os
import runpy
import sys
import traceback

FLAG = "--run-program"


def command(path: str) -> list[str]:
    """How to start a separate Python that runs this file."""
    if getattr(sys, "frozen", False):
        return [sys.executable, FLAG, path]
    return [sys.executable, "-I", "-u", "-X", "utf8", path]


def run(path: str) -> int:
    """Run the file and give its exit code. Errors end up on stderr as Python prints them."""
    # A program with a window starts without these three, although the pipes are there.
    newline = None if os.name == "nt" else "\n"  # only on Windows does Python read \r\n as one line end
    sys.stdin = io.TextIOWrapper(open(0, "rb", closefd=False), "utf-8", "surrogateescape", newline)
    sys.stdout = io.TextIOWrapper(open(1, "wb", 0, closefd=False), "utf-8", "surrogateescape", write_through=True)
    sys.stderr = io.TextIOWrapper(open(2, "wb", 0, closefd=False), "utf-8", "backslashreplace", write_through=True)
    sys.argv = [path]
    if not hasattr(builtins, "exit"):  # a packed program has no exit() and quit()
        builtins.exit = builtins.quit = sys.exit
    try:
        runpy.run_path(path, run_name="__main__")
    except SystemExit as stop:
        if stop.code is None or isinstance(stop.code, int):
            return stop.code or 0
        print(stop.code, file=sys.stderr)
        return 1
    except BaseException:
        traceback.print_exc()
        return 1
    return 0


def main(path: str) -> None:
    code = run(path)
    sys.stdout.flush()
    os._exit((code + 2**31) % 2**32 - 2**31)  # exit codes are 32 bits, and os._exit wants them signed
