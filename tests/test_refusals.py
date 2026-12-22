"""Everything outside the subset is refused, at the right line, with a reason.

Run: python -m unittest discover -s tests   (needs no Rust compiler)
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from py2rs import Unsupported, translate  # noqa: E402

# (source, line of the refusal, words the message must contain)
REFUSED: dict[str, tuple[str, int, str]] = {
    "untyped parameter": ("def f(x):\n    return x\n", 1, "needs a type annotation"),
    "global": ("n = 0\ndef f() -> None:\n    global n\n    n = 1\n", 3, "`global` is not supported"),
    "lambda as a value": ("f = lambda x: x\n", 1, "lambda is only supported as key="),
    "try/except": ("try:\n    x = 1\nexcept ValueError:\n    pass\n", 1, "try/except"),
    "with": ("with open('a') as f:\n    pass\n", 1, "`with`"),
    "import os": ("import os\n", 1, "only math, typing and dataclasses"),
    "generator": ("def g() -> int:\n    yield 1\n", 2, "generators"),
    "set iteration": ("s = {1, 2}\nfor x in s:\n    print(x)\n", 2, "order of a set"),
    "printing a set": ("print({1, 2})\n", 1, "printing a set"),
    "mixed list": ("a = [1, 'x']\n", 1, "should be int but is str"),
    "None value": ("x = None\n", 1, "None values"),
    "inheritance": ("class A:\n    pass\nclass B(A):\n    pass\n", 3, "inheritance"),
    "*args": ("def f(*a: int) -> None:\n    pass\n", 1, "*args"),
    "is": ("a = [1]\nprint(a is a)\n", 2, "`is` is not supported"),
    "walrus": ("if (n := 3) > 2:\n    print(n)\n", 1, "walrus"),
    "async": ("async def f() -> None:\n    pass\n", 1, "async"),
    "type change": ("x = 1\nx = 'a'\n", 2, "should be int but is str"),
    "int over 64 bits": ("x = 100000000000000000000000\n", 1, "does not fit in 64 bits"),
    "nested function": ("def f() -> int:\n    def g() -> int:\n        return 1\n    return g()\n", 2,
                        "nested functions"),
    "match": ("match 1:\n    case 1:\n        pass\n", 1, "`match`"),
    "int default for a float field": ("from dataclasses import dataclass\n@dataclass\nclass A:\n    x: float = 1\n", 4,
                                      "write 1.0"),
    "int default for a float parameter": ("def f(x: float = 2) -> float:\n    return x\n", 1, "write 2.0"),
    "wrong container factory": ("from dataclasses import dataclass, field\n@dataclass\nclass A:\n"
                                "    x: list[int] = field(default_factory=dict)\n", 4, "makes a dict"),
    "other field() options": ("from dataclasses import dataclass, field\n@dataclass\nclass A:\n"
                              "    x: int = field(default=1, repr=False)\n", 4, "field() is only supported"),
    "own default factory": ("from dataclasses import dataclass, field\ndef make() -> list[int]:\n    return [1]\n"
                            "@dataclass\nclass A:\n    x: list[int] = field(default_factory=make)\n", 6,
                            "must be list, dict or set"),
    "default= of another type": ("a = [1]\nprint(max(a, default='x'))\n", 2, "but the items are int"),
    "default= with several values": ("print(max(1, 2, default=3))\n", 1, "takes no default="),
    "and/or value of mixed types": ("a = [1]\nx = a and 2\n", 2, "must have the same type"),
    "printing an object that holds a set": ("from dataclasses import dataclass\n@dataclass\nclass A:\n    s: set[int]\n"
                                            "print(A({1}))\n", 5, "printing a set"),
    "int into float list": ("a: list[float] = [1.0]\na.append(2)\n", 2, "float"),
}


class Refusals(unittest.TestCase):
    def test_each_construct_is_refused_at_its_line(self) -> None:
        for name, (source, line, words) in REFUSED.items():
            with self.subTest(name):
                with self.assertRaises(Unsupported) as caught:
                    translate(source, "t.py")
                self.assertEqual(caught.exception.line, line)
                self.assertIn(words, caught.exception.message)

    def test_render_points_at_the_column(self) -> None:
        source = "x: int = 1\ny = x is x\n"
        with self.assertRaises(Unsupported) as caught:
            translate(source, "t.py")
        text = caught.exception.render(source, "t.py")
        first, code, caret = text.splitlines()
        self.assertTrue(first.startswith("t.py:2:5: not supported:"), first)
        self.assertEqual(code.strip(), "y = x is x")
        self.assertEqual(caret.index("^"), code.index("x is"))

    def test_column_counts_characters_not_bytes(self) -> None:
        source = "s = 'ééé' + str(1 is 1)\n"
        with self.assertRaises(Unsupported) as caught:
            translate(source, "t.py")
        self.assertEqual(caught.exception.column(source), source.index("1 is") + 1)

    def test_supported_program_translates(self) -> None:
        rust = translate("def f(n: int) -> int:\n    return n // 2\n\nprint(f(-7))\n", "t.py")
        self.assertIn("fn f(", rust)
        self.assertIn("mod py", rust)


class Cli(unittest.TestCase):
    def run_cli(self, source: str, tmp: Path) -> subprocess.CompletedProcess[str]:
        path = tmp / "prog.py"
        path.write_text(source, encoding="utf-8")
        env_path = str(ROOT / "src")
        return subprocess.run(
            [sys.executable, "-m", "py2rs", str(path)],
            capture_output=True, text=True, encoding="utf-8",
            env={**__import__("os").environ, "PYTHONPATH": env_path},
        )

    def test_exit_codes(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            ok = self.run_cli("print(1 + 2)\n", tmp)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("fn main()", ok.stdout)

            refused = self.run_cli("import os\n", tmp)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("prog.py:1:1: not supported:", refused.stderr)
            self.assertEqual(refused.stdout, "")

            broken = self.run_cli("def (:\n", tmp)
            self.assertEqual(broken.returncode, 2)


if __name__ == "__main__":
    unittest.main()
