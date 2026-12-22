"""The desktop app: a local web server and a browser window in app mode.

The server listens on 127.0.0.1 only. Every API call must carry a token that
only the app's own page knows, and the Host header must be the server's own
address, so other web pages (or DNS rebinding) cannot reach /api/run, which
runs code. The server exits a few seconds after its window is closed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .. import __version__, clean_helpers, toolchain
from ..errors import Unsupported
from ..clean import HELPERS_MARK, translate_clean

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
EXAMPLES = HERE.parent / "examples"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
         ".ico": "image/x-icon", ".png": "image/png"}
RUN_TIMEOUT = 15.0
IDLE_LIMIT = 150.0  # seconds without a heartbeat (browsers slow timers in hidden windows)
BYE_GRACE = 4.0  # a reload says goodbye and then pings again

EXAMPLE_ORDER = ["word_count", "bank", "primes", "python_semantics", "overflow", "refused"]
EXAMPLE_TITLES = {
    "python_semantics": "Python's own rules",
    "word_count": "Word count",
    "bank": "Bank accounts",
    "primes": "Prime sieve",
    "overflow": "Overflow stops cleanly",
    "refused": "A refusal",
}
EXAMPLE_NOTES = {
    "word_count": "A dict of counts becomes a HashMap.",
    "bank": "A class becomes a struct with methods.",
    "primes": "Small helpers where the two languages differ.",
    "python_semantics": "Rounding, floor division, characters and shared lists. Uses the exact runtime.",
    "overflow": "A number outgrows 64 bits and Rust stops with a message.",
    "refused": "Something py2rs does not translate, and why.",
}


def examples() -> list[dict[str, str]]:
    out = []
    for name in EXAMPLE_ORDER:
        path = EXAMPLES / f"{name}.py"
        if path.exists():
            out.append({"name": name, "title": EXAMPLE_TITLES[name], "note": EXAMPLE_NOTES[name],
                        "source": path.read_text(encoding="utf-8")})
    return out


def do_translate(source: str) -> dict:
    try:
        tr = translate_clean(source, "program.py")
    except SyntaxError as e:
        return {"error": {"kind": "syntax", "line": e.lineno or 0, "column": e.offset or 0,
                          "message": e.msg, "text": f"program.py:{e.lineno}: Python syntax error: {e.msg}"}}
    except Unsupported as e:
        return {"error": {"kind": "unsupported", "line": e.line, "column": e.column(source),
                          "message": e.message, "text": e.render(source, "program.py")}}
    why = None if tr.clean else {"line": tr.line, "reason": tr.reason}
    notes = {}
    if tr.clean:
        mine, _, helpers = tr.rust.partition(HELPERS_MARK)
        for name in clean_helpers.HELPERS:
            defined = re.search(rf"^(fn|trait|struct) {name}\b", helpers, re.M)
            if defined and re.search(rf"(?<!\w)(?<![^.]\.){name}\(", mine):
                notes[name] = clean_helpers.note(name)
    return {"rust": tr.rust, "plain": tr.clean, "why": why, "origins": tr.origins, "notes": notes}


# What the app remembers between launches: the theme and the code last on screen.
SETTING_KEYS = {"theme": ("", "light", "dark"), "source": None, "example": None, "file": None}
SOURCE_LIMIT = 500_000


def settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "py2rs" / "settings.json"


def read_settings(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in SETTING_KEYS and isinstance(v, str)} if isinstance(data, dict) else {}


def write_settings(path: Path, update: dict) -> dict:
    data = read_settings(path)
    for key, value in update.items():
        allowed = SETTING_KEYS.get(key, ())
        if key not in SETTING_KEYS or not isinstance(value, str) or len(value) > SOURCE_LIMIT:
            continue
        if allowed is not None and value not in allowed:
            continue
        data[key] = value
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass  # remembering is a convenience; the app works without it
    return data


def _unfinished(r: toolchain.Result) -> str:
    if r.timed_out:
        return f"stopped after {RUN_TIMEOUT:.0f} seconds"
    if r.cut:
        return f"stopped after printing {toolchain.OUTPUT_LIMIT // 1_000_000} MB"
    return ""


def run_python(source: str, stdin: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="py2rs-") as d:
        path = Path(d) / "program.py"
        path.write_text(source, encoding="utf-8")
        start = time.perf_counter()
        # -I: isolated (no PYTHON* variables, no user site), -X utf8: UTF-8
        # input and output, -u: unbuffered like Rust's line-buffered stdout, so
        # a program stopped for time still shows what it printed.
        r = toolchain.run_capped([sys.executable, "-I", "-u", "-X", "utf8", str(path)], stdin.encode("utf-8"),
                                 RUN_TIMEOUT, cwd=d)
        ms = round((time.perf_counter() - start) * 1000)
    unfinished = _unfinished(r)
    return {"stdout": r.stdout, "stderr": unfinished or _last_line(r.stderr), "code": r.code, "ms": ms,
            "unfinished": bool(unfinished)}


def run_linux_python(source: str, stdin: str) -> dict | None:
    """The same program under Python in WSL, when the Rust program runs there."""
    with tempfile.TemporaryDirectory(prefix="py2rs-") as d:
        path = Path(d) / "program.py"
        path.write_text(source, encoding="utf-8")
        r = _find_toolchain().linux_python(path, stdin, RUN_TIMEOUT)
    if r is None:
        return None
    return {"stdout": r.stdout, "stderr": _last_line(r.stderr), "code": r.code, "unfinished": bool(_unfinished(r))}


_toolchain: toolchain.Toolchain | None = None
_toolchain_lock = threading.Lock()
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_toolchain() -> toolchain.Toolchain:
    global _toolchain
    with _toolchain_lock:
        if _toolchain is None:
            _toolchain = toolchain.find()
        return _toolchain


def run_rust(rust: str, stdin: str, checks: bool = False) -> dict:
    try:
        tc = _find_toolchain()
    except toolchain.NoRust as e:
        return {"error": str(e)}
    with tempfile.TemporaryDirectory(prefix="py2rs-") as d:
        start = time.perf_counter()
        try:
            exe = tc.compile(rust, Path(d), opt=False, checks=checks)
        except RuntimeError as e:
            return {"error": str(e)}
        compile_ms = round((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        r = tc.run(exe, stdin, timeout=RUN_TIMEOUT)
        ms = round((time.perf_counter() - start) * 1000)
    unfinished = _unfinished(r)
    return {"stdout": r.stdout, "stderr": unfinished or _rust_error(r.stderr), "code": r.code, "ms": ms,
            "compile_ms": compile_ms, "unfinished": bool(unfinished)}


def _rust_error(stderr: str) -> str:
    """A panic prints `thread 'main' panicked at main.rs:4:5:`, the message,
    and a note about backtraces: keep the message."""
    lines = stderr.strip().splitlines()
    for i, line in enumerate(lines):
        if "panicked at" in line:
            msg = [ln for ln in lines[i + 1:] if not ln.startswith("note: run with `RUST_BACKTRACE")]
            return " ".join(ln.strip() for ln in msg if ln.strip()) or line
    return _last_line(stderr)


def _last_line(stderr: str) -> str:
    """Python's traceback is long; the last line names the error, which is what Rust prints."""
    lines = [ln for ln in stderr.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def do_run(source: str, stdin: str) -> dict:
    translated = do_translate(source)
    if "error" in translated:
        return translated
    out: dict = {}
    t = threading.Thread(target=lambda: out.__setitem__("python", run_python(source, stdin)))
    t.start()
    plain = translated["plain"]
    out["rust"] = run_rust(translated["rust"], stdin, checks=plain)
    t.join()
    py, rs = out["python"], out["rust"]
    verdict = compare(py, rs, plain)
    if verdict == "different" and (linux := run_linux_python(source, stdin)) \
            and compare(linux, rs, plain) in ("same", "stopped"):
        verdict = "linux"
    return {"python": py, "rust": rs, "verdict": verdict}


def compare(py: dict, rs: dict, plain: bool) -> str:
    if "error" in rs:
        verdict = "no-rust"
    elif py.get("unfinished") or rs.get("unfinished"):
        verdict = "unfinished"  # nothing whole to compare
    elif plain:
        verdict = plain_verdict(py, rs)
    elif rs.get("code") == 3 and rs["stderr"].startswith("py2rs: stopped"):
        verdict = "stopped" if py["stdout"].startswith(rs["stdout"]) else "different"
    elif (py["stdout"], py["code"], py["stderr"]) == (rs["stdout"], rs["code"], rs["stderr"]):
        verdict = "same"
    else:
        verdict = "different"
    return verdict


def plain_verdict(py: dict, rs: dict) -> str:
    """Plain Rust stops with a panic (exit code 101) where Python raises an
    error, and where an int would need more than 64 bits."""
    if py["stdout"] == rs["stdout"] and (py["code"] == 0) == (rs["code"] == 0):
        return "same"
    overflow = "with overflow" in rs["stderr"] or rs["stderr"].startswith("py2rs: stopped")
    if py["code"] == 0 and rs["code"] != 0 and overflow and py["stdout"].startswith(rs["stdout"]):
        return "stopped"
    return "different"


class App:
    def __init__(self, settings: Path | None = None) -> None:
        self.settings = settings or settings_path()
        self.token = secrets.token_urlsafe(24)
        self.last_seen = time.monotonic()
        self.seen_page = False
        self.bye_at: float | None = None
        self.server: ThreadingHTTPServer | None = None
        self.port = 0


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"py2rs/{__version__}"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            pass

        def _host_ok(self) -> bool:
            host = self.headers.get("Host", "")
            return host in (f"127.0.0.1:{app.port}", f"localhost:{app.port}")

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self'; script-src 'self'; "
                             "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: dict, code: int = 200) -> None:
            self._send(code, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            path = self.path.split("?", 1)[0]
            if path == "/":
                html = (STATIC / "index.html").read_text(encoding="utf-8")
                theme = read_settings(app.settings).get("theme", "")
                html = html.replace("{{TOKEN}}", app.token).replace("{{VERSION}}", __version__)
                html = html.replace("{{THEME}}", theme)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            name = path.lstrip("/")
            file = (STATIC / name).resolve()
            if file.parent == STATIC and file.suffix in TYPES and file.is_file():
                return self._send(200, file.read_bytes(), TYPES[file.suffix])
            self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self._send(415, b"json only", "text/plain")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, b"bad length", "text/plain")
            if not 0 <= length <= 2_000_000:
                return self._send(413, b"too large", "text/plain")
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._send(400, b"bad json", "text/plain")
            # The window's goodbye is a beacon, which cannot set headers: its token is in the body.
            token = body.get("token") if self.path == "/api/bye" else self.headers.get("X-Py2rs-Token")
            if not isinstance(token, str) or not secrets.compare_digest(token, app.token):
                return self._send(403, b"forbidden", "text/plain")
            if self.path == "/api/bye":
                app.bye_at = time.monotonic()
                return self._json({"ok": True})
            app.last_seen = time.monotonic()
            app.seen_page = True
            app.bye_at = None
            source = str(body.get("source", ""))
            if self.path == "/api/ping":
                return self._json(toolchain_status())
            if self.path == "/api/examples":
                return self._json({"examples": examples()})
            if self.path == "/api/settings":
                update = body.get("set")
                if isinstance(update, dict):
                    return self._json(write_settings(app.settings, update))
                return self._json(read_settings(app.settings))
            if self.path == "/api/translate":
                return self._json(do_translate(source))
            if self.path == "/api/run":
                return self._json(do_run(source, str(body.get("stdin", ""))))
            self._send(404, b"not found", "text/plain")

    return Handler


def find_edge() -> str | None:
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return shutil.which("msedge")


def open_window(url: str) -> None:
    """A window with no browser toolbar where possible, else a normal tab."""
    edge = find_edge() if sys.platform == "win32" else None
    if edge:
        profile = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "py2rs" / "window"
        profile.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1440,920",
                          "--no-first-run", "--no-default-browser-check"],
                         creationflags=_NO_WINDOW)
        return
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        exe = shutil.which(name)
        if exe:
            subprocess.Popen([exe, f"--app={url}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    webbrowser.open(url)


def main(open_browser: bool = True, port: int = 0) -> int:
    app = App()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    server.daemon_threads = True
    app.server, app.port = server, server.server_address[1]
    url = f"http://127.0.0.1:{app.port}/"

    def watchdog() -> None:
        while True:
            time.sleep(2)
            now = time.monotonic()
            limit = IDLE_LIMIT if app.seen_page else 120.0
            said_bye = app.bye_at is not None and now - app.bye_at > BYE_GRACE
            if said_bye or now - app.last_seen > limit:
                server.shutdown()
                return

    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=_find_toolchain_quietly, daemon=True).start()
    if sys.stdout:  # None under pythonw
        print(f"py2rs app at {url}  (closes with its window)", flush=True)
    if open_browser:
        open_window(url)
    server.serve_forever()
    return 0


_toolchain_missing = ""


def _find_toolchain_quietly() -> None:
    global _toolchain_missing
    try:
        _find_toolchain()
    except toolchain.NoRust as e:
        _toolchain_missing = str(e)


def toolchain_status() -> dict:
    if _toolchain is not None:
        return {"rust": "rustc in WSL" if _toolchain.wsl else "rustc"}
    if _toolchain_missing:
        return {"rust_missing": _toolchain_missing}
    return {}
