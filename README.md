# py2rs

[![ci](https://github.com/SaiSkipper/py2rs/actions/workflows/ci.yml/badge.svg)](https://github.com/SaiSkipper/py2rs/actions/workflows/ci.yml)

Translate type-annotated Python into Rust that prints exactly what the Python prints. When a
line cannot be translated exactly, py2rs refuses it and names the line and the reason. It never
hands back Rust that quietly behaves differently.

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

Write Python on the left; the Rust appears on the right as you type. **Run both** runs your
Python and compiles and runs the Rust, then stamps the result:

- **Same**: identical output, error message and exit code.
- **Stopped**: the Rust program stopped where 64-bit numbers are not enough, after printing
  everything Python printed up to that point.
- **Different**: a py2rs bug. The first differing line is marked.

A refused line is marked in the editor, with the reason next to it. The runtime that gives Rust
Python's rules (`mod py`, about 1,100 to 2,000 lines) is folded away under your own code.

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
let counts: py::Dict<String, i64> = py::Dict::new(Vec::new());
for item1 in py::split_ws(&text.to_string(), -1).iter() {
    word = item1;
    let value2 = py::add(counts.get_or(&word, 0), 1);
    counts.set(word.clone(), value2);
}
let ranked: py::List<(String, i64)> = py::sorted_by_key(counts.items().collect::<Vec<_>>(), false, ...);
for item4 in ranked.slice(None, Some(5), None).iter() {
    ...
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

## What it translates

| | supported |
|---|---|
| values | `int` (64-bit, checked), `float`, `bool`, `str`, `list[T]`, `dict[K, V]`, `set[T]`, `tuple[...]`, and your own classes |
| functions | parameters and returns annotated; recursion (Python's limit of 1000 frames); default values; keyword arguments |
| classes | `@dataclass` or a plain `__init__`; methods; `__repr__`, `__str__`, `__eq__`; shared like Python objects |
| statements | `if`/`elif`/`else`, `while`, `for` over ranges, lists, strings, dicts, `enumerate`, `zip`; `break`/`continue`/loop `else`; `assert`; `raise` of built-in exceptions; module constants |
| expressions | all arithmetic and comparison operators with Python's rules, chained comparisons, `and`/`or` returning operands, conditional expressions, slices, list/dict/set comprehensions, generator expressions in `sum`/`min`/`max`/`any`/`all`, `lambda` as `key=` |
| text | f-strings with the format mini-language (`:>8`, `:,.2f`, `:05d`, `:x`, `:%`...), `print` with `sep`/`end`, `input()` |
| built-ins | `print len int float str repr bool abs round divmod pow chr ord input range enumerate zip reversed list set dict sorted sum min max any all` |
| methods | str: `split join strip replace find count startswith upper lower ljust zfill isdigit`... list: `append extend insert pop remove index count sort reverse copy clear`; dict: `get keys values items pop setdefault update`; set: `add remove discard union intersection`... |
| `math` | `sqrt floor ceil fabs isqrt isnan isinf isfinite pi e tau inf nan` |

Errors behave like Python's: an `IndexError`, `KeyError`, `ZeroDivisionError`, failed `assert`,
`ValueError` from `int("x")`, a list changed while sorting or a dict while looping over it, all
end the Rust program with Python's last traceback line and exit code 1.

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

- [`tests/difftest.py`](tests/difftest.py) runs 41 programs ([`tests/cases`](tests/cases) and the
  examples) under CPython and as compiled Rust, and requires identical standard output, exit
  code and last error line. Programs that must stop (`# expect: stop`) must print a prefix of
  Python's output and exit with 3.
- [`tests/fuzz.py`](tests/fuzz.py) generates random programs, 300 statements each, around the
  places where the two languages differ: floor division and modulo of negatives, mixed int/float
  comparisons, float printing, rounding, format specs, parsing, slicing, string methods, `sum` of
  floats. It found and fixed float repr ties, untyped integer literals and the Greek final-sigma
  rule in `lower()`.
- [`tests/test_refusals.py`](tests/test_refusals.py) checks that each unsupported construct is
  refused at its line with its reason, and the command's exit codes.
  [`tests/test_app.py`](tests/test_app.py) checks that the app's server answers only its own window.

CI runs all three on every push, with Python 3.12 to 3.14 and stable Rust.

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
| `python -m py2rs prog.py` | prints the Rust translation |
| `python -m py2rs prog.py -o prog.rs` | writes it to a file; build it with `rustc --edition 2024 -O prog.rs` |
| `python -m py2rs prog.py --run` | translates, compiles and runs it |
| `python -m py2rs --app` | opens the app in a window of its own (Edge on Windows) |
| `python -m py2rs --install-shortcut` | adds the app to the Windows Start Menu |

Exit codes: 0 translated, 1 refused, 2 a Python syntax error or a usage error. With `--run`,
the program's own exit code.

Tests:

```text
python -m unittest discover -s tests     # refusals, no Rust needed
python tests/difftest.py                 # Python vs Rust on every test program
python tests/fuzz.py --seeds 20          # 20 random programs
```

The app listens on 127.0.0.1 only and answers only its own window (a per-launch token and a
Host check), because it runs the code you type. It closes when its window closes.

## License

MIT
