"""The app's server answers its own page only, and serves translations and examples.

Run: python -m unittest discover -s tests   (needs no Rust compiler)
"""

from __future__ import annotations

import http.client
import json
import runpy
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from http.server import ThreadingHTTPServer  # noqa: E402

from py2rs.app import program, server  # noqa: E402


class AppServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = server.App(Path(cls.tmp.name) / "py2rs" / "settings.json")
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(cls.app))
        cls.app.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def request(self, method: str, path: str, body: dict | None = None, token: str | None = "own",
                host: str | None = None) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=10)
        headers = {"Host": host or f"127.0.0.1:{self.app.port}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-Py2rs-Token"] = self.app.token if token == "own" else token
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        out = (r.status, r.read())
        conn.close()
        return out

    def test_page_carries_the_token(self) -> None:
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(self.app.token.encode(), body)

    def test_static_files_only_from_the_static_folder(self) -> None:
        self.assertEqual(self.request("GET", "/app.js")[0], 200)
        self.assertEqual(self.request("GET", "/../server.py")[0], 404)
        self.assertEqual(self.request("GET", "/%2e%2e/server.py")[0], 404)

    def test_api_needs_the_token(self) -> None:
        self.assertEqual(self.request("POST", "/api/translate", {"source": "print(1)"}, token=None)[0], 403)
        self.assertEqual(self.request("POST", "/api/run", {"source": "print(1)"}, token="guess")[0], 403)

    def test_other_hosts_are_refused(self) -> None:
        # A page on another site that resolves to 127.0.0.1 (DNS rebinding) sends its own Host.
        self.assertEqual(self.request("GET", "/", host="evil.example:80")[0], 403)
        self.assertEqual(self.request("POST", "/api/ping", {}, host="evil.example")[0], 403)

    def test_translate(self) -> None:
        status, body = self.request("POST", "/api/translate", {"source": "print(-7 // 2)\n"})
        self.assertEqual(status, 200)
        res = json.loads(body)
        self.assertTrue(res["plain"])
        self.assertIn("div_euclid", res["rust"])
        self.assertNotIn("mod py", res["rust"])
        # A list shared by two names has no plain Rust form: the exact runtime, with the reason.
        shared = "a = [1]\nb = a\nb.append(2)\nprint(a)\n"
        res = json.loads(self.request("POST", "/api/translate", {"source": shared})[1])
        self.assertFalse(res["plain"])
        self.assertEqual(res["why"]["line"], 2)
        self.assertIn("mod py", res["rust"])
        status, body = self.request("POST", "/api/translate", {"source": "import os\n"})
        err = json.loads(body)["error"]
        self.assertEqual((err["kind"], err["line"]), ("unsupported", 1))

    def test_line_origins(self) -> None:
        # Each plain Rust line names the Python line it came from, so the app can link them.
        source = "def square(n: int) -> int:\n    return n * n\n\nfor i in range(3):\n    print(square(i))\n"
        res = json.loads(self.request("POST", "/api/translate", {"source": source})[1])
        rust = res["rust"].split("\n")
        self.assertEqual(len(res["origins"]), len(rust))
        found = {line.strip(): o for line, o in zip(rust, res["origins"])}
        self.assertEqual(found["fn square(n: i64) -> i64 {"], 1)
        self.assertEqual(found["n * n"], 2)
        self.assertEqual(found["for i in 0..3_i64 {"], 4)
        self.assertEqual(found['println!("{}", square(i));'], 5)
        self.assertEqual(res["origins"][0], 0)  # the header comment

    def test_helper_notes(self) -> None:
        # Plain Rust says why each helper it calls exists; a user function with a helper's name is not one.
        source = "def fixed(x: int) -> int:\n    return x\n\nprint(fixed(1), -7 // 2, 1 / 3)\n"
        res = json.loads(self.request("POST", "/api/translate", {"source": source})[1])
        self.assertTrue(res["plain"])
        self.assertEqual(sorted(res["notes"]), ["div_ints", "fmt_float"])
        self.assertIn("rounded once", res["notes"]["div_ints"])
        self.assertIn("fn fixed_(x: i64)", res["rust"])

    def test_settings_are_remembered(self) -> None:
        self.assertEqual(json.loads(self.request("POST", "/api/settings", {})[1]), {})
        saved = json.loads(self.request("POST", "/api/settings", {"set": {
            "theme": "dark", "source": "print(1)\n", "example": "", "file": "a.py",
            "theme_extra": "x", "token": "nope"}})[1])
        self.assertEqual(saved, {"theme": "dark", "source": "print(1)\n", "example": "", "file": "a.py"})
        # an unknown theme is ignored, and the page starts in the saved one
        self.request("POST", "/api/settings", {"set": {"theme": "purple"}})
        self.assertEqual(json.loads(self.request("POST", "/api/settings", {})[1])["theme"], "dark")
        self.assertIn(b'data-theme="dark"', self.request("GET", "/")[1])
        self.request("POST", "/api/settings", {"set": {"theme": ""}})
        self.assertIn(b'data-theme=""', self.request("GET", "/")[1])

    def test_plain_verdict(self) -> None:
        ok = {"stdout": "1\n", "stderr": "", "code": 0}
        self.assertEqual(server.plain_verdict(ok, dict(ok, code=0)), "same")
        failed = {"stdout": "1\n", "stderr": "IndexError: list index out of range", "code": 1}
        self.assertEqual(server.plain_verdict(failed, dict(failed, code=101)), "same")
        overflow = {"stdout": "1\n", "stderr": "attempt to multiply with overflow", "code": 101}
        self.assertEqual(server.plain_verdict(dict(ok, stdout="1\n2\n"), overflow), "stopped")
        self.assertEqual(server.plain_verdict(dict(ok, stdout="2\n"), overflow), "different")
        self.assertEqual(server._rust_error("thread 'main' (7) panicked at main.rs:4:5:\n"
                                            "ZeroDivisionError: division by zero\n"
                                            "note: run with `RUST_BACKTRACE=1` environment variable to "
                                            "display a backtrace\n"), "ZeroDivisionError: division by zero")

    def test_float_power_of_another_c_library_is_not_a_bug(self) -> None:
        # Windows and Linux round a few float powers differently; the Rust program follows its own system.
        there = {"stdout": "1.8\n", "stderr": "", "code": 0, "ms": 1}
        here = dict(there, stdout="1.5\n")
        for linux, verdict in ((there, "linux"), (here, "different"), (None, "different")):
            with mock.patch.object(server, "run_python", return_value=here), \
                    mock.patch.object(server, "run_rust", return_value=there), \
                    mock.patch.object(server, "run_linux_python", return_value=linux):
                self.assertEqual(server.do_run("print(1.5)\n", "")["verdict"], verdict)

    def test_bad_length_is_refused(self) -> None:
        for length in ("-5", "lots", "3000000"):
            conn = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=10)
            conn.putrequest("POST", "/api/ping", skip_host=True)
            conn.putheader("Host", f"127.0.0.1:{self.app.port}")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", length)
            conn.endheaders()
            status = conn.getresponse().status
            conn.close()
            self.assertIn(status, (400, 413), length)

    def test_runs_are_limited(self) -> None:
        """A program that never ends, or prints without end, is stopped and
        what it printed is kept; Python's run is limited the same way."""
        from py2rs import toolchain

        flood = [sys.executable, "-c", "while True: print('x' * 99)"]
        r = toolchain.run_capped(flood, b"", timeout=30, limit=100_000)
        self.assertTrue(r.cut)
        self.assertIsNone(r.code)
        self.assertTrue(90_000 < len(r.stdout) <= 100_000)  # "\r\n" is read as "\n" on Windows
        r = toolchain.run_capped([sys.executable, "-c", "while True: pass"], b"", timeout=1)
        self.assertTrue(r.timed_out)
        self.assertIsNone(r.code)
        # Input the program never reads does not block it.
        r = toolchain.run_capped([sys.executable, "-c", "print(2)"], b"x" * 3_000_000, timeout=30)
        self.assertEqual((r.stdout, r.code), ("2\n", 0))
        r = toolchain.run_capped([sys.executable, "-X", "utf8", "-c", "import sys; print(sys.stdin.read().upper())"],
                                 "h\u00e9 \u0645\n".encode(), timeout=30)
        self.assertEqual(r.stdout, "H\u00c9 \u0645\n\n")

    def test_unfinished_run_is_not_compared(self) -> None:
        source = "print(1)\nwhile True:\n    pass\n"
        old = server.RUN_TIMEOUT
        server.RUN_TIMEOUT = 1.0
        try:
            out = server.run_python(source, "")
        finally:
            server.RUN_TIMEOUT = old
        self.assertTrue(out["unfinished"])
        self.assertEqual(out["stderr"], "stopped after 1 seconds")

    def test_examples(self) -> None:
        status, body = self.request("POST", "/api/examples", {})
        names = [e["name"] for e in json.loads(body)["examples"]]
        self.assertEqual(names, server.EXAMPLE_ORDER)


class ProgramRunner(unittest.TestCase):
    """The Windows download runs the Python side inside itself: that must give what python.exe gives."""

    INPUT = "3\r\nنعم é\r\n".encode()

    def both(self, path: Path) -> None:
        start = (f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); "
                 "from py2rs.app import program; program.main(sys.argv[1])")
        real, ours = (
            subprocess.run([*command, str(path)], input=self.INPUT, capture_output=True, timeout=60)
            for command in ([sys.executable, "-I", "-u", "-X", "utf8"], [sys.executable, "-c", start]))
        last = [r.stderr.decode().strip().splitlines()[-1:] for r in (real, ours)]
        self.assertEqual((ours.stdout, ours.returncode, last[1]), (real.stdout, real.returncode, last[0]), path.name)

    def test_the_examples(self) -> None:
        for path in sorted((ROOT / "src" / "py2rs" / "examples").glob("*.py")):
            self.both(path)

    def test_input_letters_exits_and_errors(self) -> None:
        for source in ("n = int(input())\nprint(n, input(), '✓ ع')",
                       "import sys\nprint('a')\nsys.exit(3)", "raise SystemExit('سبب')",
                       "print('x')\nraise ValueError('ع')",
                       "def f(n: int) -> int:\n    return f(n + 1)\nf(0)", "x = (", "print(__name__)\nexit(-1)"):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "program.py"
                path.write_text(source, encoding="utf-8")
                self.both(path)

    def test_an_error_at_the_start_is_shown(self) -> None:
        start = runpy.run_path(str(ROOT / "scripts" / "launcher.py"))["main"]
        shown: list[Exception] = []
        with (mock.patch.object(sys, "argv", ["Py2rs.exe"]), mock.patch.dict(start.__globals__, show=shown.append),
              mock.patch.object(server, "main", side_effect=OSError("no port"))):
            self.assertEqual(start(), 1)
        self.assertEqual(str(shown[0]), "no port")

    def test_the_download_starts_itself(self) -> None:
        self.assertIn("-I", program.command("a.py"))
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(program.command("a.py"), [sys.executable, program.FLAG, "a.py"])


if __name__ == "__main__":
    unittest.main()
