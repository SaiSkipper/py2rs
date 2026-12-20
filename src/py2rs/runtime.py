"""Builds the `mod py` runtime appended to every translated program.

The runtime lives in runtime.rs, split into sections. Only the sections a
program uses are copied. Unicode tables come from the running Python's own
unicodedata, so the Rust program classifies characters exactly like the
Python that translated it.
"""

from __future__ import annotations

import functools
import sys
import unicodedata
from importlib import resources

SECTION_MARK = "//@ section "


@functools.cache
def _sections() -> dict[str, tuple[list[str], str]]:
    text = resources.files("py2rs").joinpath("runtime.rs").read_text(encoding="utf-8")
    sections: dict[str, tuple[list[str], str]] = {}
    name, requires, body = None, [], []
    for line in text.splitlines():
        if line.startswith(SECTION_MARK):
            if name:
                sections[name] = (requires, "\n".join(body).strip("\n"))
            words = line[len(SECTION_MARK):].split()
            name, requires, body = words[0], words[2:] if len(words) > 1 else [], []
        elif name:
            body.append(line)
    if name:
        sections[name] = (requires, "\n".join(body).strip("\n"))
    return sections


def closure(wanted: set[str]) -> list[str]:
    """The wanted sections plus everything they require, in file order."""
    sections = _sections()
    todo, seen = list(wanted | {"core"}), set()
    while todo:
        s = todo.pop()
        if s not in seen:
            seen.add(s)
            todo.extend(sections[s][0])
    return [s for s in sections if s in seen]


# ------------------------------------------------------------------ unicode

# These two are also asked about ASCII characters (by the final-sigma rule).
FROM_ZERO = {"cased", "case_ignorable"}


def _ranges(pred, first: int = 0x80) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    start = None
    for cp in range(first, sys.maxunicode + 1):
        ok = pred(chr(cp))
        if ok and start is None:
            start = cp
        elif not ok and start is not None:
            out.append((start, cp - 1))
            start = None
    if start is not None:
        out.append((start, sys.maxunicode))
    return out


def _cased(c: str) -> bool:
    return c.islower() or c.isupper() or unicodedata.category(c) == "Lt"


def _case_ignorable(c: str) -> bool:
    # Read the property back from CPython's own final-sigma rule.
    if _cased(c):
        return ("1" + c + "\u03a3").lower()[-1] == "\u03c3"
    return ("A" + c + "\u03a3").lower()[-1] == "\u03c2"


PREDICATES = {
    "printable": str.isprintable,
    "space": str.isspace,
    "alpha": str.isalpha,
    "digit": str.isdigit,
    "decimal": str.isdecimal,
    "numeric": str.isnumeric,
    "upper": str.isupper,
    "lower": str.islower,
    "title": lambda c: unicodedata.category(c) == "Lt",
    "cased": _cased,
    "case_ignorable": _case_ignorable,
}


@functools.cache
def _table(name: str) -> str:
    rows = _ranges(PREDICATES[name], 0 if name in FROM_ZERO else 0x80)
    body = ",".join(f"(0x{a:x},0x{b:x})" for a, b in rows)
    return f"    const {name.upper()}: &[(u32, u32)] = &[{body}];\n" \
           f"    pub fn {name}(c: char) -> bool {{ in_ranges({name.upper()}, c) }}\n"


@functools.cache
def _mapping(name: str) -> str:
    fn = str.upper if name == "to_upper" else str.lower
    rows = []
    for cp in range(0x80, sys.maxunicode + 1):
        c = chr(cp)
        if cp == 0x3A3 and name == "to_lower":
            continue  # handled by the final-sigma rule
        m = fn(c)
        if m != c:
            rows.append(f"(0x{cp:x},{_rust_str(m)})")
    table = name.upper() + "_MAP"
    return (f"    const {table}: &[(u32, &str)] = &[{','.join(rows)}];\n"
            f"    pub fn {name}(c: char) -> Option<&'static str> {{\n"
            f"        {table}.binary_search_by_key(&(c as u32), |e| e.0).ok().map(|i| {table}[i].1)\n"
            f"    }}\n")


@functools.cache
def _decimal_values() -> str:
    rows = []
    for cp in range(0x80, sys.maxunicode + 1):
        d = unicodedata.decimal(chr(cp), None)
        if d is not None:
            rows.append(f"(0x{cp:x},{d})")
    return ("    const DECIMAL_VALUE: &[(u32, u8)] = &[" + ",".join(rows) + "];\n"
            "    pub fn decimal_value(c: char) -> Option<u8> {\n"
            "        DECIMAL_VALUE.binary_search_by_key(&(c as u32), |e| e.0).ok().map(|i| DECIMAL_VALUE[i].1)\n"
            "    }\n")


def _rust_str(s: str) -> str:
    return '"' + "".join(f"\\u{{{ord(c):x}}}" for c in s) + '"'


ALL_UNICODE = set(PREDICATES) | {"to_upper", "to_lower", "decimal_value"}


def unicode_module(needed: set[str]) -> str:
    """`mod uni`: tables for the needed names, and for the others a stub
    that is only reachable by non-ASCII text (which the translator has
    proven cannot occur when it leaves a name out)."""
    parts = [
        "pub mod uni {",
        "    #[allow(dead_code)]",
        "    fn in_ranges(t: &[(u32, u32)], c: char) -> bool {",
        "        let c = c as u32;",
        "        t.binary_search_by(|&(a, b)| if b < c { std::cmp::Ordering::Less } "
        "else if a > c { std::cmp::Ordering::Greater } else { std::cmp::Ordering::Equal }).is_ok()",
        "    }",
    ]
    stub = '{ super::stop("internal error: unexpected non-ASCII text") }'
    for name in sorted(ALL_UNICODE):
        if name in needed:
            if name in ("to_upper", "to_lower"):
                parts.append(_mapping(name).rstrip("\n"))
            elif name == "decimal_value":
                parts.append(_decimal_values().rstrip("\n"))
            else:
                parts.append(_table(name).rstrip("\n"))
        elif name in ("to_upper", "to_lower"):
            parts.append(f"    pub fn {name}(_: char) -> Option<&'static str> {stub}")
        elif name == "decimal_value":
            parts.append(f"    pub fn {name}(_: char) -> Option<u8> {stub}")
        else:
            parts.append(f"    pub fn {name}(_: char) -> bool {stub}")
    parts.append("}")
    return "\n".join(parts)


def build(sections: set[str], unicode_needed: set[str]) -> str:
    """The complete `mod py` for a program."""
    all_sections = _sections()
    chunks = [all_sections[s][1] for s in closure(sections)]
    chunks.append(unicode_module(unicode_needed))
    body = "\n\n".join(chunks)
    indented = "\n".join(("    " + line) if line.strip() else "" for line in body.splitlines())
    return "#[allow(dead_code, unused_imports)]\nmod py {\n" + indented + "\n}\n"
