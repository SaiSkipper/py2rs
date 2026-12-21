"""Command line: python -m py2rs program.py [-o program.rs] [--run] | --app | --install-shortcut"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, toolchain
from .errors import Unsupported
from .clean import translate_clean
from .translator import translate


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="py2rs",
        description="Translate typed Python into Rust. The Rust is plain, hand-written style Rust "
                    "where that gives Python's results, and uses py2rs's exact runtime where it would "
                    "not. Anything that cannot be translated exactly is refused with the line and the reason.")
    ap.add_argument("file", nargs="?", help="Python file to translate ('-' for standard input)")
    ap.add_argument("-o", "--output", help="write the Rust code here instead of standard output")
    ap.add_argument("--run", action="store_true", help="also compile with rustc and run the program")
    ap.add_argument("--exact", action="store_true",
                    help="always use the exact runtime (mod py), even where plain Rust would do")
    ap.add_argument("--app", action="store_true", help="open the desktop app")
    ap.add_argument("--install-shortcut", action="store_true", help="add the app to the Windows Start Menu")
    ap.add_argument("--version", action="version", version=f"py2rs {__version__}")
    args = ap.parse_args(argv)

    if args.app:
        from .app import server
        return server.main()
    if args.install_shortcut:
        from .app import shortcut
        return shortcut.install()
    if not args.file:
        ap.print_usage(sys.stderr)
        return 2

    if args.file == "-":
        source, name = sys.stdin.read(), "<stdin>"
    else:
        path = Path(args.file)
        try:
            source = path.read_text(encoding="utf-8")
        except OSError as e:
            print(f"py2rs: cannot read {args.file}: {e.strerror}", file=sys.stderr)
            return 2
        name = str(path)

    plain = False
    try:
        if args.exact:
            rust = translate(source, name)
        else:
            tr = translate_clean(source, name)
            rust, plain = tr.rust, tr.clean
            if not plain:
                print(f"py2rs: {name}:{tr.line}: {tr.reason}; using the exact runtime", file=sys.stderr)
    except SyntaxError as e:
        print(f"{name}:{e.lineno}: Python syntax error: {e.msg}", file=sys.stderr)
        return 2
    except Unsupported as e:
        print(e.render(source, name), file=sys.stderr)
        return 1

    if args.output:
        Path(args.output).write_text(rust, encoding="utf-8")
        print(f"py2rs: wrote {args.output}", file=sys.stderr)
    elif not args.run:
        sys.stdout.write(rust)

    if args.run:
        sys.stdout.flush()
        try:
            return toolchain.compile_and_run_attached(rust, checks=plain)
        except toolchain.NoRust as e:
            print(f"py2rs: {e}", file=sys.stderr)
            return 2
        except RuntimeError as e:
            print(f"py2rs: {e}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
