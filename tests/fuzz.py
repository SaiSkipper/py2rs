"""Random differential testing.

Each seed generates one Python program with a few hundred random statements
about the places where Python and Rust differ: integer division and modulo,
true division of big ints, exact int/float comparison, float printing and
rounding, number parsing, string slicing and Unicode string methods. The
program runs in Python and as translated Rust; every printed line must match.

With --clean, only the lines that have a plain-Rust translation are kept
(each line stands alone, so this is decided line by line), and the program
must then come out as plain Rust and match Python too.

Run:  python tests/fuzz.py [--seeds 20] [--start 0] [--lines 300] [--clean]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import operator
import os
import random
import shutil
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import difftest  # noqa: E402

from py2rs import toolchain  # noqa: E402
from py2rs.clean import translate_clean  # noqa: E402

I64 = (-(2 ** 63), 2 ** 63 - 1)
OPS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv,
       "//": operator.floordiv, "%": operator.mod, "&": operator.and_, "|": operator.or_,
       "^": operator.xor, "<<": operator.lshift, ">>": operator.rshift}
EDGE_INTS = [0, 1, -1, 2, -2, 3, -3, 7, -7, 10, 2 ** 31, -(2 ** 31), 2 ** 53, 2 ** 53 + 1, -(2 ** 53) - 1,
             2 ** 62, -(2 ** 62), 2 ** 63 - 1, -(2 ** 63) + 1, 10 ** 18, -(10 ** 18)]
TEXT = ["", "a", "abc", "Hello, World", "  spaced  out  ", "ΣΑΣ ΟΔΟΣ", "Straße", "İı", "عالم عربي",
        "مرحبا\u00a0بك", "tab\there", "x\u2003y\u3000z", "e\u0301", "🌍🚀", "ǅǈ", "ﬁﬂ", "ÀÉÎ", "\x1c\x1dsep",
        "Ⅻ", "١٢٣", "½", "A1b2", "MiXeD CaSe", "ΣΑΣ.", "ὈΔΥΣΣΕΎΣ", "ß", "ŉ", "\u0130", "a\u0345Σ"]


def fits(v: int) -> bool:
    return I64[0] <= v <= I64[1]


def rand_int(r: random.Random) -> int:
    k = r.random()
    if k < 0.3:
        return r.choice(EDGE_INTS)
    if k < 0.6:
        return r.randint(-50, 50)
    if k < 0.8:
        return r.randint(-10 ** 9, 10 ** 9)
    return r.randint(I64[0] + 1, I64[1])


def rand_float(r: random.Random) -> float:
    k = r.random()
    if k < 0.25:
        while True:
            bits = r.getrandbits(64)
            x = struct.unpack("<d", struct.pack("<Q", bits))[0]
            if x == x and abs(x) != float("inf"):
                return x
    if k < 0.5:
        return round(r.uniform(-1000, 1000), r.randint(0, 6))
    if k < 0.65:
        return r.choice([0.0, -0.0, 0.5, 1.5, 2.5, -2.5, 0.125, 0.375, 1e16, 1e15, 1e-4, 1e-5, 5e-324,
                         1.7976931348623157e308, 2.2250738585072014e-308, 0.1, 0.2, 0.3, 1 / 3])
    if k < 0.8:
        return r.uniform(-1, 1) * 10 ** r.randint(-30, 30)
    return float(r.randint(-10 ** 6, 10 ** 6)) / r.choice([2, 4, 8, 10, 100, 1000, 3, 7])


def flit(x: float) -> str:
    """A float literal that reads back as exactly x."""
    s = repr(x)
    return f"({s})" if s.startswith("-") else s


def ilit(v: int) -> str:
    return f"({v})" if v < 0 else str(v)


def gen_int_op(r: random.Random) -> str | None:
    a, b = rand_int(r), rand_int(r)
    op = r.choice(["+", "-", "*", "//", "%", "&", "|", "^", "<<", ">>", "/"])
    if op in ("//", "%", "/") and b == 0:
        return None
    if op in ("<<", ">>"):
        b = r.randint(0, 70)
        if op == "<<" and not fits(a << b):
            return None
    try:
        v = OPS[op](a, b)
    except (OverflowError, ZeroDivisionError):
        return None
    if isinstance(v, int) and not fits(v):
        return None
    if op == "/" and v != v:
        return None
    return f"print({ilit(a)} {op} {ilit(b)})"


def gen_divmod(r: random.Random) -> str | None:
    a, b = rand_int(r), r.choice([rand_int(r), r.randint(-9, 9)])
    if b == 0 or (a == I64[0] and b == -1):
        return None
    return f"print(divmod({ilit(a)}, {ilit(b)}), {ilit(a)} // {ilit(b)}, {ilit(a)} % {ilit(b)})"


def gen_mixed_cmp(r: random.Random) -> str:
    a = rand_int(r)
    f = r.choice([float(a), float(a) + r.choice([-1.0, 0.5, 1.0, 2.0]), rand_float(r)])
    op = r.choice(["<", "<=", ">", ">=", "==", "!="])
    return f"print({ilit(a)} {op} {flit(f)}, {flit(f)} {op} {ilit(a)})"


def gen_float_op(r: random.Random) -> str | None:
    a, b = rand_float(r), rand_float(r)
    op = r.choice(["+", "-", "*", "/", "//", "%"])
    if op in ("/", "//", "%") and b == 0:
        return None
    try:
        OPS[op](a, b)
    except (OverflowError, ZeroDivisionError):
        return None
    return f"print({flit(a)} {op} {flit(b)})"


def gen_pow(r: random.Random) -> str | None:
    a = rand_float(r) if r.random() < 0.7 else float(r.randint(-5, 5))
    b = r.choice([0.5, 2.0, 3.0, -1.0, -2.0, 0.0, 1.0, float(r.randint(-10, 10)), r.uniform(-3, 3)])
    try:
        v = a ** b
    except (OverflowError, ZeroDivisionError):
        return None
    if isinstance(v, complex) or v in (float("inf"), float("-inf")):
        return None
    return f"print({flit(a)} ** {flit(b)})"


def gen_repr(r: random.Random) -> str:
    xs = [rand_float(r) for _ in range(4)]
    return "print(" + ", ".join(flit(x) for x in xs) + ")"


def gen_format(r: random.Random) -> str:
    x = rand_float(r)
    if abs(x) > 1e30:
        x = r.uniform(-1e6, 1e6)
    spec = r.choice([f".{r.randint(0, 17)}f", f"{r.randint(0, 25)}.{r.randint(0, 8)}f", ",.2f", "_.3f",
                     f"+.{r.randint(0, 5)}f", f".{r.randint(0, 4)}%", "", ",", f">{r.randint(1, 20)}",
                     f"0{r.randint(1, 20)}.{r.randint(0, 4)}f", f"^{r.randint(1, 20)}.1f", " .3f", "F", "010,.2f"])
    n = rand_int(r)
    ispec = r.choice([",", "_", "x", "o", "b", f"0{r.randint(1, 25)}", f"+{r.randint(1, 25)}", ".2f", "X",
                      f"0{r.randint(5, 30)},", f"<{r.randint(1, 25)}", "%"])
    return f'print(f"{{{flit(x)}:{spec}}}|{{{ilit(n)}:{ispec}}}")'


def gen_round(r: random.Random) -> str | None:
    x = rand_float(r)
    n = r.randint(-5, 12)
    parts = [f"round({flit(x)}, {ilit(n)})"]
    if abs(x) < 9e18:
        parts.append(f"round({flit(x)})")
        parts.append(f"int({flit(x)})")
    i = rand_int(r)
    if abs(i) < 10 ** 17:
        parts.append(f"round({ilit(i)}, {ilit(r.randint(-17, 2))})")
    return "print(" + ", ".join(parts) + ")"


def gen_parse(r: random.Random) -> str:
    x = rand_float(r)
    choices = [repr(x), f"{x:.{r.randint(0, 20)}e}", f"  {x!r}\t", str(r.randint(-999, 999)) + ".",
               "." + str(r.randint(0, 999)), f"{r.randint(1, 9)}_{r.randint(100, 999)}.5", "-inf", "Infinity",
               f"{r.randint(0, 99)}E{r.randint(-30, 30)}", "٣.٥", " -12_345 "]
    s = r.choice(choices)
    n = r.choice([str(rand_int(r)), f"  {rand_int(r)}  ", f"{r.randint(1, 99)}_{r.randint(100, 999)}", "+0", "٤٢"])
    return f"print(float({s!r}), int({n!r}))"


def gen_slice(r: random.Random) -> str:
    s = r.choice(TEXT)
    def b() -> str:
        return "" if r.random() < 0.3 else str(r.randint(-12, 12))
    step = r.choice(["", "", str(r.choice([1, 2, 3, -1, -2, -3]))])
    sl = f"{b()}:{b()}" + (f":{step}" if step else "")
    idx = r.randint(-len(s), len(s) - 1) if s else None
    extra = f", {s!r}[{idx}]" if idx is not None else ""
    return f"print(repr({s!r}[{sl}]), len({s!r}){extra})"


def gen_str_method(r: random.Random) -> str:
    s, t = r.choice(TEXT), r.choice(TEXT + ["a", " ", "Σ", "l"])
    calls = [f"{s!r}.upper()", f"{s!r}.lower()", f"{s!r}.strip()", f"{s!r}.split()", f"{s!r}.isalpha()",
             f"{s!r}.isdigit()", f"{s!r}.isupper()", f"{s!r}.islower()", f"{s!r}.isspace()",
             f"{s!r}.isalnum()", f"{s!r}.isnumeric()", f"{s!r}.isdecimal()", f"repr({s!r})",
             f"{s!r}.find({t!r})", f"{s!r}.count({t!r})", f"{s!r}.replace({t!r}, '-')",
             f"{s!r}.startswith({t!r})", f"{s!r} < {t!r}", f"{t!r} in {s!r}", f"{s!r}.center({r.randint(0, 20)}, '*')",
             f"{s!r}.zfill({r.randint(0, 12)})", f"{s!r}.rstrip()", f"{s!r}.lstrip()"]
    if t:
        calls.append(f"{s!r}.split({t!r})")
    picked = r.sample(calls, 3)
    return "print(" + ", ".join(picked) + ")"


def gen_sum(r: random.Random) -> str:
    xs = [rand_float(r) for _ in range(r.randint(1, 8))]
    if any(abs(x) > 1e300 for x in xs):
        xs = [x / 1e10 for x in xs]
    body = ", ".join(flit(x) for x in xs)
    return f"print(sum([{body}]), sorted([{body}]), max([{body}]), min([{body}]))"


def gen_truediv(r: random.Random) -> str | None:
    a = r.randint(I64[0] + 1, I64[1])
    b = r.choice([r.randint(-10 ** 6, 10 ** 6), rand_int(r), 3, 7, -9])
    if b == 0:
        return None
    return f"print({ilit(a)} / {ilit(b)})"


def items_and_key(r: random.Random) -> tuple[str, str, str]:
    """A list, the body of a key for its items (named w), and a value like them."""
    kind = r.choice(["int", "float", "str", "pair"])
    n = r.choice([1, 2, 5, 9])
    if kind == "int":
        xs = [str(r.randint(-20, 20)) for _ in range(n)]
        key = r.choice(["w", "-w", "abs(w)", "w % 7", "w // 3", "w * w", "(w % 3, -w)", "w > 2", "abs(w - 4)",
                        "w / 4", "10 // w", "(w > 0, w)", "w & 6", "-w if w > 3 else w"])
        return f"[{', '.join(xs)}]", key, str(r.randint(-5, 5))
    if kind == "float":
        xs = [repr(round(r.uniform(-9, 9), 1)) for _ in range(n)]
        key = r.choice(["w", "-w", "abs(w)", "w * -0.5", "w - 1.5", "w * w", "w > 0.0", "w + 1", "1.0 / w", "w % 2.0"])
        return f"[{', '.join(xs)}]", key, repr(round(r.uniform(-5, 5), 1))
    if kind == "str":
        xs = [repr("".join(r.choice("abAB z") for _ in range(r.randint(0, 5)))) for _ in range(n)]
        key = r.choice(["w", "len(w)", "-len(w)", "w.lower()", "(len(w), w)", "w[:2]", "w.strip()", "w.count('a')",
                        "w[0]", "w.startswith('a')", "(w.upper(), -len(w))"])
        return f"[{', '.join(xs)}]", key, repr("".join(r.choice("abAB") for _ in range(2)))
    xs = [f"({r.randint(0, 4)}, {''.join(r.choice('ab') for _ in range(2))!r})" for _ in range(n)]
    key = r.choice(["w", "w[0]", "w[1]", "-w[0]", "(w[1], -w[0])", "len(w[1]) + w[0]", "w[0] % 2"])
    return f"[{', '.join(xs)}]", key, "(9, 'z')"


def gen_key(r: random.Random) -> str | None:
    items, key, default = items_and_key(r)
    try:
        eval(f"sorted({items}, key=lambda w: {key})")
    except (ZeroDivisionError, IndexError):
        return None
    key_arg = r.choice(["", f", key=lambda w: {key}", f", key=lambda w: {key}"])
    if r.random() < 0.5:
        return f"print(sorted({items}{key_arg}{r.choice(['', ', reverse=True'])}))"
    end = r.choice(["", f", default={default}"])
    if end and r.random() < 0.4:
        items = f"[w for w in {items} if w != w]"
    return f"print({r.choice(['min', 'max'])}({items}{key_arg}{end}))"


def gen_condition(r: random.Random, depth: int = 0) -> str:
    def cond(d: int) -> str:
        if d == 0 or r.random() < 0.3:
            return r.choice(["0", "3", "-1", "0.0", "2.5", "''", "'x'", "' '", "[1]", "1 < 2", "2 == 3.0", "True",
                             "False", "len('ab')", "5 % 5", "'a' in 'cat'"])
        if r.random() < 0.25:
            return f"not ({cond(d - 1)})"
        return f"({cond(d - 1)} {r.choice(['and', 'or'])} {cond(d - 1)})"

    c = cond(3)
    return r.choice([f"print(bool({c}))", f"print('yes' if {c} else 'no')", f"print(not {c})",
                     f"print([n for n in range(3) if n or {c}])"])


GENERATORS = [gen_int_op, gen_int_op, gen_divmod, gen_mixed_cmp, gen_float_op, gen_float_op, gen_pow, gen_repr,
              gen_format, gen_format, gen_round, gen_parse, gen_slice, gen_str_method, gen_str_method, gen_sum,
              gen_truediv, gen_key, gen_key, gen_key, gen_condition]


def program(seed: int, lines: int) -> str:
    r = random.Random(seed)
    out = [f"# fuzz seed {seed}"]
    while len(out) <= lines:
        stmt = r.choice(GENERATORS)(r)
        if stmt is not None:
            out.append(stmt)
    return "\n".join(out) + "\n"


def plain_lines(src: str) -> tuple[str, int]:
    """The program with only the lines that translate to plain Rust, and
    how many lines were dropped."""
    lines = src.splitlines()
    kept = [lines[0]] + [line for line in lines[1:] if translate_clean(line + "\n", "line.py").clean]
    return "\n".join(kept) + "\n", len(lines) - len(kept)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--lines", type=int, default=300)
    ap.add_argument("-j", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--clean", action="store_true", help="test the plain-Rust translation on its own subset")
    args = ap.parse_args()
    tc = toolchain.find()
    work = Path(tempfile.mkdtemp(prefix="py2rs-fuzz-"))

    dropped = []

    def one(seed: int) -> difftest.Outcome:
        src = program(seed, args.lines)
        if args.clean:
            src, n = plain_lines(src)
            dropped.append(n)
        path = work / f"fuzz_{seed}.py"
        path.write_text(src, encoding="utf-8")
        o = difftest.check_source(path.name, src, "", path, tc, work)
        if args.clean and o.ok and o.clean:
            o = difftest.Outcome(o.name, False, "not plain Rust as a whole: " + o.clean)
        if o.ok:  # keep only what failed: each build is several MB
            shutil.rmtree(work / path.stem, ignore_errors=True)
            path.unlink()
        return o

    seeds = range(args.start, args.start + args.seeds)
    with concurrent.futures.ThreadPoolExecutor(args.j) as pool:
        outcomes = list(pool.map(one, seeds))
    failed = [o for o in outcomes if not o.ok]
    for o in failed:
        print(f"--- {o.name} (kept in {work})\n{o.detail}\n")
    if not failed:
        shutil.rmtree(work, ignore_errors=True)
    total = args.seeds * args.lines - sum(dropped)
    print(f"{len(outcomes) - len(failed)} of {len(outcomes)} random programs match "
          f"({total} random statements{', as plain Rust' if args.clean else ''})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
