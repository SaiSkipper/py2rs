"""What Py2rs.exe runs: the app, or, with --check FOLDER, a quick try-out of the packed program.

The release workflow runs the check before it publishes, because a packed program can miss a file
that is there when the same code runs from its folder.
"""

import sys
import traceback
from pathlib import Path


def check(folder: Path) -> None:
    import shutil
    import subprocess

    from py2rs.app import server

    for example in server.examples():
        name, source = example["name"], example["source"]
        translated = server.do_translate(source)
        if ("error" in translated) != (name == "refused"):
            raise RuntimeError(f"{name} was not translated as it should be: {translated}")
        ours = server.run_python(source, "")
        if python := shutil.which("python"):  # the packed Python has to print what a normal one prints
            program = folder / f"{name}.py"
            program.write_text(source, encoding="utf-8")
            real = subprocess.run([python, "-I", "-X", "utf8", str(program)], capture_output=True, encoding="utf-8")
            if (ours["stdout"], ours["code"]) != (real.stdout, real.returncode):
                raise RuntimeError(f"{name} ran differently: {ours} instead of {real}")
        elif ours["code"] not in (0, 1):
            raise RuntimeError(f"{name} did not run: {ours}")
    if not server.STATIC.joinpath("index.html").is_file():
        raise RuntimeError("the page is not packed")


def show(error: Exception) -> None:
    """Say why the app could not start: it has no console to print to, and its window is a web page."""
    if sys.stderr:
        traceback.print_exception(error)
    if sys.platform == "win32":
        import ctypes

        text = f"py2rs could not start because of an unexpected error:\n\n{type(error).__name__}: {error}"
        ctypes.windll.user32.MessageBoxW(None, text, "py2rs", 0x10)  # 0x10: the error picture


def main() -> int:
    if sys.argv[1:2] == ["--run-program"]:  # a Python program that the app wants to run (py2rs/app/program.py)
        from py2rs.app import program

        program.main(sys.argv[2])
    if sys.argv[1:2] != ["--check"]:
        try:
            from py2rs.app import server

            return server.main()
        except Exception as error:
            show(error)
            return 1
    folder = Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=True)
    try:
        check(folder)
    except BaseException:  # a packed window has no console, so the reason goes to a file
        (folder / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        return 1
    (folder / "ok.txt").write_text("ok", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
