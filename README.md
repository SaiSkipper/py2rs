# py2rs

[![ci](https://github.com/SaiSkipper/py2rs/actions/workflows/ci.yml/badge.svg)](https://github.com/SaiSkipper/py2rs/actions/workflows/ci.yml)

Translate type-annotated Python into Rust that prints exactly what the Python prints. Where it
can, the Rust is the plain Rust a person would write: `println!`, `for i in 0..n`, `Vec`,
`HashMap`, structs with methods. When a line cannot be translated exactly, py2rs refuses it and
names the line and the reason. It never hands back Rust that quietly behaves differently.

That promise is narrower than "any Python", on purpose. Python and Rust disagree in many small
places, and a translator that guesses gets them wrong without telling anyone:

| Python | a naive Rust translation | py2rs |
|---|---|---|
| `-7 // 2` is `-4`, `-7 % 2` is `1` | `-3` and `-1` | `-4` and `1` |
| `round(2.5)` is `2` (half to even) | `3` | `2` |
| `print(0.1 + 0.2)` shows `0.30000000000000004` | `0.30000000000000004`, but `print(1e16)` shows `10000000000000000` | `1e+16`, like Python |
| `"naïve"[2]` is `ï` | a byte index, or a panic | `ï` |
| `b = a` shares one list | a copy, or a borrow error | one shared list |
| `2 ** 100` is a 31-digit int | a silent wrap-around | stops with a clear message |
| `{3, 1, 2}` prints in CPython's hash order | some other order | refused: print `sorted(...)` |

py2rs comes as a Windows app (it runs elsewhere in a browser window too) and as a command.

## The app

![py2rs app](docs/app.png)

Write Python on the left, open a `.py` file (or drop one on the editor), or pick a program
from **Examples**; the Rust appears on the right as you type. **Run both** runs your
Python and compiles and runs the Rust, then stamps the result:

- **Same**: identical output, and an error in both or in neither (with the exact runtime, the
  same error message and exit code too).
- **Stopped**: the Rust program stopped where 64-bit numbers are not enough, after printing
  everything Python printed up to that point.
  A few float powers (`112958.5 ** 3.0`) end in another digit on Windows than on Linux, because
  Python takes them from the system's C library. When Rust runs in WSL and gives what Python
  gives there, the window says so.
- **Different**: a py2rs bug. The first differing line is marked.
- **Unfinished**: a program ran for 15 seconds or printed 4 MB, and was stopped, so there is
  nothing whole to compare.

A refused line is marked in the editor, with the reason next to it. The helpers of plain Rust,
or the runtime of the exact translation, are folded away under your own code. When a program
cannot be plain Rust, a note above the code says which line and why.

In plain Rust, the Python line under the cursor and the Rust lines it became are marked
together; point at a Rust line to see the Python line it came from. Calls to the helpers are
underlined: point at one to read why Python and Rust differ there, and click it to read the
helper itself.

The app opens with the code you left in it, in light or dark (it follows Windows until you
choose). Keys: Ctrl+Enter runs both, Ctrl+O opens a file, Ctrl+S saves the Rust, and
Ctrl+Shift+C copies it.

## Examples

[`examples/word_count.py`](src/py2rs/examples/word_count.py):

```python
counts: dict[str, int] = {}
for word in text.split():
    counts[word] = counts.get(word, 0) + 1

ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
for word, n in ranked[:5]:
    print(f"{word:<8}{'#' * n} {n}")
```

becomes

```rust
let mut counts: HashMap<String, i64> = HashMap::new();
for word in TEXT.split_whitespace() {
    *counts.entry(word.to_string()).or_insert(0) += 1;
}
let mut ranked = counts.iter().map(|(k, v)| (k.clone(), *v)).collect::<Vec<(String, i64)>>();
ranked.sort_by_key(|kv| (-kv.1, kv.0.clone()));
for &(ref word, n) in ranked.iter().take(5) {
    println!("{word:<8}{} {n}", "#".repeat(n.max(0) as usize));
}
```

and both print

```text
the     #### 4
dog     ## 2
fox     ## 2
and     # 1
brown   # 1
```

A refusal:

```text
$ python -m py2rs src/py2rs/examples/refused.py
src/py2rs/examples/refused.py:3:11: not supported: parameter `prices` needs a type annotation
    def total(prices):
              ^
```

The other examples, all in [`src/py2rs/examples`](src/py2rs/examples), cover classes, prime
sieves, Python's arithmetic and formatting rules, and an overflow that stops cleanly.

## Plain Rust, or the exact runtime

py2rs first tries to write plain Rust: `i64`, `f64`, `String` and `&str`, `Vec<T>` passed as
`&[T]` or `&mut Vec<T>`, `HashMap`, `HashSet`, tuples, structs with `&self` and `&mut self`
methods, `+ - *` as they are. Where Python and Rust really differ, it calls a small helper,
written out at the end of the file, so the code still reads as Rust:

| helper | why Rust's own operator is not enough |
|---|---|
| `floor_div`, `py_mod` | `-7 / 2` is `-3` in Rust; Python's `//` and `%` round down (constant positive divisors use `div_euclid` and `rem_euclid`) |
| `fmt_float` | `println!("{}", 1e16)` prints `10000000000000000`; Python prints `1e+16`, and `0.1` as `0.1` |
| `fixed` | `{:.2}` gives the same digits as `:.2f`, but prints NaN as `NaN` |
| `round`, `round_to` | `f64::round` rounds halves away from zero; Python rounds them to even |
| `div`, `pow_f`, `to_int` | Rust gives `inf` or `NaN` where Python raises an error |
| `parse_int`, `parse_float` | Python also accepts `1_000`, spaces around the number and digits like `٣` |
| `index` | Python's `items[-1]` counts from the end |
| `repr_str`, `Repr` | Python's quotes and escapes when it prints a string inside a list |
| `sum_floats` | Python's `sum()` of floats carries each rounding error along |
| `enter` | Python's limit of 1000 nested calls |

Plain Rust is built with overflow checks (`rustc -C overflow-checks=on`), so an `i64` overflow
stops the program, as it must: Python's ints never overflow. An error stops it with a panic
(exit code 101) where Python raises.

Some Python has no plain Rust form that keeps Python's results, and then the whole program uses
the exact runtime instead (`mod py`, about 1,100 to 2,000 lines): two names sharing one list or
object (`b = a`, then changing `b`), printing a dict or set, looping over a dict without
`sorted()`, negative string indexes, `for ... else`, some format specs (`+`, `%`). The command
line and the app say which line made the difference. Upper and lower case come from Rust's
Unicode tables in plain Rust, which may be a newer Unicode version than your Python's.

## What it translates

| | supported |
|---|---|
| values | `int` (64-bit, checked), `float`, `bool`, `str`, `list[T]`, `dict[K, V]`, `set[T]`, `tuple[...]`, and your own classes |
| functions | parameters and returns annotated; recursion (Python's limit of 1000 frames); default values; keyword arguments |
| classes | `@dataclass` (with `field(default_factory=list)`, `dict` or `set`) or a plain `__init__`; methods; `__repr__`, `__str__`, `__eq__`; shared like Python objects |
| statements | `if`/`elif`/`else`, `while`, `for` over ranges, lists, strings, dicts, `enumerate`, `zip`; `break`/`continue`/loop `else`; `assert`; `raise` of built-in exceptions; module constants |
| expressions | all arithmetic and comparison operators with Python's rules, chained comparisons, `and`/`or` returning operands (of any types in a condition), conditional expressions, slices, list/dict/set comprehensions, generator expressions in `sum`/`min`/`max`/`any`/`all`, `lambda` as `key=`, `default=` in `min`/`max` |
| text | f-strings with the format mini-language (`:>8`, `:,.2f`, `:05d`, `:x`, `:%`...), `print` with `sep`/`end`, `input()` |
| built-ins | `print len int float str repr bool abs round divmod pow chr ord input range enumerate zip reversed list set dict sorted sum min max any all` |
| methods | str: `split join strip replace find count startswith upper lower ljust zfill isdigit`... list: `append extend insert pop remove index count sort reverse copy clear`; dict: `get keys values items pop setdefault update`; set: `add remove discard union intersection`... |
| `math` | `sqrt floor ceil fabs isqrt isnan isinf isfinite pi e tau inf nan` |

Errors behave like Python's: an `IndexError`, `KeyError`, `ZeroDivisionError`, failed `assert`,
`ValueError` from `int("x")`, a list changed while sorting or a dict while looping over it, all
end the Rust program with Python's last traceback line and exit code 1. The wording is that of
Python 3.14; older versions word a few messages differently, such as the one for `1 // 0`.

## What it refuses

Anything else, at the line where it appears: untyped parameters, `None` values, `try`/`except`,
`with`, generators, `global`, nested functions, inheritance, `*args`, `is`, `:=`, `match`, imports
other than `math`, `typing` and `dataclasses`, and anything whose result depends on CPython's
internal order (iterating or printing a set, `set.pop()`).

One thing is checked while the program runs instead: Python ints have no size limit, and
py2rs uses 64-bit ints. Where a result does not fit (`2 ** 100`, a factorial past 20!), the Rust
program stops with `py2rs: stopped: integer overflow ...` and exit code 3. It never prints a
wrapped-around number.

## How it is tested

Every claim above is checked by running both languages and comparing:

- [`tests/difftest.py`](tests/difftest.py) runs 58 programs ([`tests/cases`](tests/cases) and the
  examples) under CPython and as compiled Rust, and requires identical standard output, exit
  code and last error line. Programs that must stop (`# expect: stop`) must print a prefix of
  Python's output and exit with 3. Every program that has a plain Rust form (37 of the 58) is
  also compiled that way, and must print exactly what Python prints and fail where Python
  fails.
- [`tests/fuzz.py`](tests/fuzz.py) generates random programs, 300 statements each, around the
  places where the two languages differ: floor division and modulo of negatives, mixed int/float
  comparisons, float printing, rounding, format specs, parsing, slicing, string methods, `sum` of
  floats, `key=` functions and conditions. It found and fixed float repr ties, untyped integer literals and the Greek final-sigma
  rule in `lower()`. With `--clean` it keeps the statements that have a plain Rust form and
  checks that translation too; that found right shifts past 63 bits and `repr()` of emoji.
- [`tests/test_refusals.py`](tests/test_refusals.py) checks that each unsupported construct is
  refused at its line with its reason, and the command's exit codes.
  [`tests/test_app.py`](tests/test_app.py) checks that the app's server answers only its own
  window, refuses malformed requests, and stops runs that never end or print without end.

CI runs all three on every push, with Python 3.12 to 3.14 and stable Rust, and lints with
[ruff](https://docs.astral.sh/ruff/).

## Download for Windows

**[Download Py2rs-windows.zip](https://github.com/SaiSkipper/py2rs/releases/latest/download/Py2rs-windows.zip)**,
extract it and start `Py2rs.exe`. Python is not needed.
It translates, and runs the Python side, on its own. To run the Rust side too, it needs `rustc` in WSL (see below).

The program is built from this code by [GitHub Actions](.github/workflows/release.yml), but it is not signed with a
paid certificate. Windows may warn about it, and Smart App Control refuses to start it. If so, use Python as below.

## Install and run

You need Python 3.12 or newer, and `rustc` to run the translated programs (not to translate).

```text
git clone https://github.com/SaiSkipper/py2rs
cd py2rs
python -m pip install -e .
```

Rust: install it with [rustup](https://rustup.rs). On Windows, py2rs uses `rustc` inside WSL
when there is none on Windows itself (fresh unsigned programs can be blocked by Smart App
Control there): run `curl https://sh.rustup.rs -sSf | sh` in WSL. Set `PY2RS_RUSTC` to use a
particular `rustc`.

| command | what it does |
|---|---|
| `python -m py2rs prog.py` | prints the Rust translation (plain Rust where it can be) |
| `python -m py2rs prog.py -o prog.rs` | writes it to a file; build it with `rustc --edition 2024 -C overflow-checks=on prog.rs` |
| `python -m py2rs prog.py --run` | translates, compiles and runs it |
| `python -m py2rs prog.py --exact` | always uses the exact runtime |
| `python -m py2rs --app` | opens the app in a window of its own (Edge on Windows) |
| `python -m py2rs --install-shortcut` | adds the app to the Windows Start Menu |

Exit codes: 0 translated, 1 refused, 2 a Python syntax error or a usage error. With `--run`,
the program's own exit code (it reads and prints on your terminal), or 2 when there is no
`rustc` or it fails.

Tests:

```text
python -m unittest discover -s tests     # refusals, no Rust needed
python tests/difftest.py                 # Python vs Rust on every test program
python tests/fuzz.py --seeds 20          # 20 random programs
python tests/fuzz.py --clean --seeds 20  # the same, as plain Rust
```

The app listens on 127.0.0.1 only and answers only its own window (a per-launch token and a
Host check), because it runs the code you type. Each run gets a fresh temporary folder, 15
seconds and 4 MB of output. It closes when its window closes.

## License

MIT
