"""Put py2rs in the Windows Start Menu: python -m py2rs --install-shortcut"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ICON = Path(__file__).resolve().parent / "static" / "icon.ico"


def install() -> int:
    if sys.platform != "win32":
        print("py2rs: the Start Menu shortcut is for Windows; elsewhere run: python -m py2rs --app",
              file=sys.stderr)
        return 2
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pythonw = Path(sys.executable)
    programs = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    link = programs / "py2rs.lnk"
    # WScript.Shell writes .lnk files; values travel as environment variables, not inside the script.
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:PY2RS_LINK);"
        "$s.TargetPath = $env:PY2RS_TARGET;"
        "$s.Arguments = '-m py2rs --app';"
        "$s.WorkingDirectory = $env:USERPROFILE;"
        "$s.IconLocation = $env:PY2RS_ICON;"
        "$s.Description = 'Translate typed Python into Rust and compare both runs';"
        "$s.Save()"
    )
    env = {**os.environ, "PY2RS_LINK": str(link), "PY2RS_TARGET": str(pythonw), "PY2RS_ICON": str(ICON)}
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       env=env, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"py2rs: could not create the shortcut:\n{r.stderr}", file=sys.stderr)
        return 1
    print(f"py2rs: added to the Start Menu ({link})")
    return 0
