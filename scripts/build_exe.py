"""Build dist/Py2rs/Py2rs.exe with PyInstaller (pip install pyinstaller first).   python scripts/build_exe.py"""

import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parents[1]

PyInstaller.__main__.run([
    str(ROOT / "scripts" / "launcher.py"),
    "--name", "Py2rs",
    "--windowed",
    "--noconfirm",
    "--icon", str(ROOT / "src" / "py2rs" / "app" / "static" / "icon.ico"),
    "--recursive-copy-metadata", "py2rs",  # with the licences of the libraries inside
    "--paths", str(ROOT / "src"),
    "--add-data", f"{ROOT / 'src/py2rs/app/static'}:py2rs/app/static",
    "--add-data", f"{ROOT / 'src/py2rs/examples'}:py2rs/examples",
    "--add-data", f"{ROOT / 'src/py2rs/runtime.rs'}:py2rs",
    "--exclude-module", "tkinter",
    "--distpath", str(ROOT / "dist"),
    "--workpath", str(ROOT / "build" / "pyinstaller"),
    "--specpath", str(ROOT / "build"),
    *sys.argv[1:],
])
