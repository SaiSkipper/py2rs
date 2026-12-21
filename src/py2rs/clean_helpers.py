"""Small Rust functions for the places where Python and Rust really differ.

The clean translation writes plain Rust and calls one of these only where the
plain Rust would give a different answer: `-7 // 2` is -4 in Python and -3
in Rust, `print(1.0)` shows 1.0 in Python and 1 in Rust, and so on. Each
helper is copied into the output once, with a comment saying why it exists.
"""

from __future__ import annotations

# name -> (Rust code, helpers it calls, std items it uses)
HELPERS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}


def helper(name: str, code: str, deps: tuple[str, ...] = (), uses: tuple[str, ...] = ()) -> None:
    HELPERS[name] = (code.strip("\n"), deps, uses)


helper("floor_div", """
/// Python's `a // b` rounds down; Rust's `a / b` rounds towards zero.
fn floor_div(a: i64, b: i64) -> i64 {
    if b == 0 {
        panic!("ZeroDivisionError: integer division or modulo by zero");
    }
    let q = a / b;
    if a % b != 0 && (a < 0) != (b < 0) { q - 1 } else { q }
}
""")

helper("py_mod", """
/// Python's `a % b` takes the sign of `b`; Rust's takes the sign of `a`.
fn py_mod(a: i64, b: i64) -> i64 {
    if b == 0 {
        panic!("ZeroDivisionError: integer modulo by zero");
    }
    if b == -1 {
        return 0;
    }
    let r = a % b;
    if r != 0 && (r < 0) != (b < 0) { r + b } else { r }
}
""")

helper("div_ints", """
/// Python's `a / b` for two ints: the exact quotient, rounded once to a
/// float. (`a as f64 / b as f64` rounds twice when a or b is above 2^53.)
fn div_ints(a: i64, b: i64) -> f64 {
    if b == 0 {
        panic!("ZeroDivisionError: division by zero");
    }
    const EXACT: u64 = 1 << 53;
    if a.unsigned_abs() <= EXACT && b.unsigned_abs() <= EXACT {
        return a as f64 / b as f64;
    }
    let negative = (a < 0) != (b < 0);
    let (n, d) = (a.unsigned_abs() as u128, b.unsigned_abs() as u128);
    if n == 0 {
        return if negative { -0.0 } else { 0.0 };
    }
    let bits = |x: u128| 128 - x.leading_zeros() as i32;
    let shift = (56 + bits(d) - bits(n)).max(0);
    let scaled = n << shift;
    let mut q = scaled / d;
    if scaled % d != 0 {
        q |= 1;
    }
    let magnitude = (q as f64) * 2f64.powi(-shift);
    if negative { -magnitude } else { magnitude }
}
""")

helper("div", """
/// Python raises ZeroDivisionError for `x / 0.0`; Rust gives inf or NaN.
fn div(a: f64, b: f64) -> f64 {
    if b == 0.0 {
        panic!("ZeroDivisionError: float division by zero");
    }
    a / b
}
""")

helper("floor_div_f", """
/// Python's `a // b` for floats (CPython's float_floor_div).
fn floor_div_f(a: f64, b: f64) -> f64 {
    if b == 0.0 {
        panic!("ZeroDivisionError: float floor division by zero");
    }
    let m = a % b;
    let mut d = (a - m) / b;
    if m != 0.0 && (b < 0.0) != (m < 0.0) {
        d -= 1.0;
    }
    if d != 0.0 {
        let f = d.floor();
        if d - f > 0.5 { f + 1.0 } else { f }
    } else {
        0.0f64.copysign(a / b)
    }
}
""")

helper("mod_f", """
/// Python's `a % b` for floats takes the sign of `b`.
fn mod_f(a: f64, b: f64) -> f64 {
    if b == 0.0 {
        panic!("ZeroDivisionError: float modulo by zero");
    }
    let m = a % b;
    if m == 0.0 {
        0.0f64.copysign(b)
    } else if (b < 0.0) != (m < 0.0) {
        m + b
    } else {
        m
    }
}
""")

helper("pow_f", """
/// Python's `x ** y` for floats: errors where Rust's powf gives inf or NaN.
fn pow_f(x: f64, y: f64) -> f64 {
    if x == 0.0 && y < 0.0 && y.is_finite() {
        panic!("ZeroDivisionError: zero to a negative power");
    }
    if x < 0.0 && x.is_finite() && y.is_finite() && y != y.floor() {
        panic!("py2rs: stopped: a negative number to a fractional power is a complex number in Python");
    }
    let r = x.powf(y);
    if r.is_infinite() && x.is_finite() && y.is_finite() {
        panic!("OverflowError: (34, 'Numerical result out of range')");
    }
    r
}
""")

helper("exact_digits", """
/// The exact decimal digits of a finite float, as (digits, point position):
/// x = 0.d1d2d3... * 10^point.
fn exact_digits(x: f64) -> (Vec<u8>, i32) {
    if x == 0.0 {
        return (Vec::new(), 1);
    }
    let text = format!("{:.800e}", x.abs());
    let (mantissa, exp) = text.split_once('e').unwrap();
    let mut digits: Vec<u8> = mantissa.bytes().filter(u8::is_ascii_digit).map(|b| b - b'0').collect();
    while digits.last() == Some(&0) {
        digits.pop();
    }
    (digits, exp.parse::<i32>().unwrap() + 1)
}
""")

helper("round_digits", """
/// Rounds 0.d1d2... * 10^point to `after` digits after the decimal point,
/// half to even on the exact value, as Python does.
fn round_digits(digits: &[u8], point: i32, after: i32) -> (Vec<u8>, i32) {
    let keep = point as i64 + after as i64;
    if keep < 0 {
        return (Vec::new(), point);
    }
    let keep = keep as usize;
    if keep >= digits.len() {
        return (digits.to_vec(), point);
    }
    let mut kept = digits[..keep].to_vec();
    let first = digits[keep];
    let rest_nonzero = digits[keep + 1..].iter().any(|d| *d != 0);
    let last_odd = kept.last().is_some_and(|d| d % 2 == 1);
    let mut point = point;
    if first > 5 || (first == 5 && (rest_nonzero || last_odd)) {
        let mut i = kept.len();
        loop {
            if i == 0 {
                kept.insert(0, 1);
                point += 1;
                break;
            }
            i -= 1;
            if kept[i] == 9 {
                kept[i] = 0;
            } else {
                kept[i] += 1;
                break;
            }
        }
    }
    while kept.last() == Some(&0) {
        kept.pop();
    }
    (kept, point)
}
""")

helper("fmt_float", """
/// Python's `str(x)` for a float: 1.0 (not 1), 1e+16 (not 10000000000000000),
/// 1e-05 (not 0.00001), and on an exact tie the even last digit.
fn fmt_float(x: f64) -> String {
    if x.is_nan() {
        return "nan".to_string();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.to_string();
    }
    if x == 0.0 {
        return if x.is_sign_negative() { "-0.0" } else { "0.0" }.to_string();
    }
    // Rust finds the shortest digits that read back as x; CPython does too,
    // but on an exact tie it takes the even digit where Rust may round up.
    let text = format!("{:e}", x.abs());
    let (mantissa, exp) = text.split_once('e').unwrap();
    let mut digits: String = mantissa.chars().filter(char::is_ascii_digit).collect();
    let mut point = exp.parse::<i32>().unwrap() + 1;
    let (exact, exact_point) = exact_digits(x);
    if exact.len() == digits.len() + 1 && exact.last() == Some(&5) {
        let (even, even_point) = round_digits(&exact, exact_point, digits.len() as i32 - exact_point);
        let candidate: String = even.iter().map(|d| (b'0' + d) as char).collect();
        if !candidate.is_empty() && format!("0.{candidate}e{even_point}").parse::<f64>() == Ok(x.abs()) {
            digits = candidate;
            point = even_point;
        }
    }
    let sign = if x < 0.0 { "-" } else { "" };
    let n = digits.len() as i32;
    if point <= -4 || point > 16 {
        let e = point - 1;
        let rest = if n > 1 { format!(".{}", &digits[1..]) } else { String::new() };
        format!("{sign}{}{rest}e{}{:02}", &digits[..1], if e < 0 { '-' } else { '+' }, e.abs())
    } else if point <= 0 {
        format!("{sign}0.{}{digits}", "0".repeat((-point) as usize))
    } else if point >= n {
        format!("{sign}{digits}{}.0", "0".repeat((point - n) as usize))
    } else {
        format!("{sign}{}.{}", &digits[..point as usize], &digits[point as usize..])
    }
}
""", deps=("exact_digits", "round_digits"))

helper("fixed", """
/// Python's `f"{x:.2f}"`. Rust's `{:.2}` gives the same digits, but prints
/// NaN as "NaN" where Python prints "nan".
fn fixed(x: f64, digits: usize) -> String {
    if x.is_nan() { "nan".to_string() } else { format!("{x:.digits$}") }
}
""")

helper("to_int", """
/// Python's `int(x)` for a float: an error for NaN and infinity, where
/// `x as i64` would quietly give 0 or i64::MAX.
fn to_int(x: f64) -> i64 {
    if x.is_nan() {
        panic!("ValueError: cannot convert float NaN to integer");
    }
    if x.is_infinite() {
        panic!("OverflowError: cannot convert float infinity to integer");
    }
    let t = x.trunc();
    if !(-9223372036854775808.0..9223372036854775808.0).contains(&t) {
        panic!("py2rs: stopped: {t} does not fit in an i64");
    }
    t as i64
}
""")

helper("round", """
/// Python's `round(x)`: halves go to the even neighbour (round(2.5) is 2).
fn round(x: f64) -> i64 {
    to_int(x.round_ties_even())
}
""", deps=("to_int",))

helper("round_to", """
/// Python's `round(x, n)`: rounds the exact decimal value of x, halves to
/// even, so round(2.675, 2) is 2.67 (2.675 is really 2.67499999...).
fn round_to(x: f64, n: i64) -> f64 {
    if !x.is_finite() || n > 323 {
        return x;
    }
    if n < -308 {
        return 0.0 * x;
    }
    let (digits, point) = exact_digits(x);
    let (rounded, point) = round_digits(&digits, point, n as i32);
    let mut text = String::from(if x.is_sign_negative() { "-0" } else { "0" });
    text.extend(rounded.iter().map(|d| (b'0' + d) as char));
    text.push_str(&format!("e{}", point - rounded.len() as i32));
    let r: f64 = text.parse().unwrap();
    if r.is_infinite() {
        panic!("OverflowError: rounded value too large to represent");
    }
    r
}
""", deps=("exact_digits", "round_digits"))

helper("sqrt", """
/// Python's math.sqrt raises ValueError for a negative number; Rust gives NaN.
fn sqrt(x: f64) -> f64 {
    if x < 0.0 {
        panic!("ValueError: math domain error");
    }
    x.sqrt()
}
""")

helper("sum_floats", """
/// Python's `sum()` of floats (3.12 and later) carries the rounding error of
/// each addition along (Neumaier's method), so it can differ from a plain loop.
fn sum_floats(items: impl IntoIterator<Item = f64>) -> f64 {
    let (mut total, mut error) = (0.0f64, 0.0f64);
    for x in items {
        let t = total + x;
        if total.abs() >= x.abs() {
            error += (total - t) + x;
        } else {
            error += (x - t) + total;
        }
        total = t;
    }
    if error != 0.0 && error.is_finite() { total + error } else { total }
}
""")

helper("index", """
/// Python's `items[i]` also counts from the end when i is negative.
fn index(i: i64, len: usize) -> usize {
    let j = if i < 0 { i + len as i64 } else { i };
    if j < 0 || j >= len as i64 {
        panic!("IndexError: index {i} out of range");
    }
    j as usize
}
""")

helper("input", """
/// Python's `input(prompt)`: prints the prompt, reads one line without its
/// line break, and fails at the end of the input.
fn input(prompt: &str) -> String {
    print!("{prompt}");
    io::stdout().flush().unwrap();
    let mut line = String::new();
    if io::stdin().read_line(&mut line).unwrap() == 0 {
        panic!("EOFError: EOF when reading a line");
    }
    if line.ends_with('\\n') {
        line.pop();
        if cfg!(windows) && line.ends_with('\\r') {
            line.pop();
        }
    }
    line
}
""", uses=("io",))

helper("is_space", """
/// The characters Python's strip() and split() treat as spaces: Rust's
/// whitespace plus the separators U+001C to U+001F.
fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\\u{1c}'..='\\u{1f}').contains(&c)
}
""")

helper("repr_str", """
/// Ranges of characters that are neither letters nor digits but that
/// Python's repr() shows as they are: marks, punctuation, symbols, emoji.
const PRINTABLE: [(u32, u32); {PRINTABLE_COUNT}] = [{PRINTABLE}];

fn prints(c: char) -> bool {
    PRINTABLE.iter().any(|&(lo, hi)| (lo..=hi).contains(&(c as u32)))
}

/// Python's `repr(s)`: quotes, with escapes for quotes, backslashes and
/// characters that do not print.
fn repr_str(s: &str) -> String {
    let quote = if s.contains('\\'') && !s.contains('"') { '"' } else { '\\'' };
    let mut out = String::from(quote);
    for c in s.chars() {
        match c {
            '\\\\' => out.push_str("\\\\\\\\"),
            '\\n' => out.push_str("\\\\n"),
            '\\r' => out.push_str("\\\\r"),
            '\\t' => out.push_str("\\\\t"),
            _ if c == quote => {
                out.push('\\\\');
                out.push(c);
            }
            _ if c.is_control() || (c.is_whitespace() && c != ' ' && (c as u32) < 0x100) => {
                out.push_str(&format!("\\\\x{:02x}", c as u32))
            }
            _ if c.is_whitespace() && c != ' ' => out.push_str(&format!("\\\\u{:04x}", c as u32)),
            _ if c.is_ascii() || c.is_alphanumeric() || prints(c) => out.push(c),
            _ => panic!("py2rs: stopped: repr() of {c:?} needs Python's Unicode tables"),
        }
    }
    out.push(quote);
    out
}
""")

helper("Repr", """
/// Python's `repr()`, which `print` uses for the items of a list or tuple.
trait Repr {
    fn repr(&self) -> String;
}

impl Repr for i64 {
    fn repr(&self) -> String {
        self.to_string()
    }
}

impl Repr for f64 {
    fn repr(&self) -> String {
        fmt_float(*self)
    }
}

impl Repr for bool {
    fn repr(&self) -> String {
        if *self { "True" } else { "False" }.to_string()
    }
}

impl Repr for String {
    fn repr(&self) -> String {
        repr_str(self)
    }
}

impl<T: Repr> Repr for Vec<T> {
    fn repr(&self) -> String {
        let items: Vec<String> = self.iter().map(|x| x.repr()).collect();
        format!("[{}]", items.join(", "))
    }
}

impl<A: Repr> Repr for (A,) {
    fn repr(&self) -> String {
        format!("({},)", self.0.repr())
    }
}

impl<A: Repr, B: Repr> Repr for (A, B) {
    fn repr(&self) -> String {
        format!("({}, {})", self.0.repr(), self.1.repr())
    }
}

impl<A: Repr, B: Repr, C: Repr> Repr for (A, B, C) {
    fn repr(&self) -> String {
        format!("({}, {}, {})", self.0.repr(), self.1.repr(), self.2.repr())
    }
}

impl<A: Repr, B: Repr, C: Repr, D: Repr> Repr for (A, B, C, D) {
    fn repr(&self) -> String {
        format!("({}, {}, {}, {})", self.0.repr(), self.1.repr(), self.2.repr(), self.3.repr())
    }
}
""", deps=("fmt_float", "repr_str"))

helper("enter", """
thread_local! {
    static DEPTH: Cell<u32> = const { Cell::new(1) };
}

/// Python stops a program after 1000 nested calls with RecursionError;
/// every function of a program with recursion counts its calls the same way.
struct Depth;

impl Drop for Depth {
    fn drop(&mut self) {
        DEPTH.with(|d| d.set(d.get() - 1));
    }
}

fn enter() -> Depth {
    DEPTH.with(|d| {
        if d.get() >= 1000 {
            panic!("RecursionError: maximum recursion depth exceeded");
        }
        d.set(d.get() + 1);
    });
    Depth
}
""", uses=("Cell",))

helper("grouped", """
/// Python's `,` (or `_`) in a format spec: a separator between each group
/// of three digits before the decimal point.
fn grouped(number: String, sep: char) -> String {
    let (sign, rest) = match number.strip_prefix('-') {
        Some(r) => ("-", r),
        None => ("", number.as_str()),
    };
    let (whole, frac) = rest.split_at(rest.find('.').unwrap_or(rest.len()));
    let mut out = String::new();
    for (i, c) in whole.chars().enumerate() {
        if i > 0 && (whole.len() - i) % 3 == 0 {
            out.push(sep);
        }
        out.push(c);
    }
    format!("{sign}{out}{frac}")
}
""")

helper("number_text", """
/// The first code point of each run of ten decimal digits outside ASCII
/// (Python's int() and float() also read digits like ٣ and ३).
const DIGIT_ZEROS: [u32; {DIGIT_COUNT}] = [{DIGIT_ZEROS}];

/// A number's text as Python reads it: other scripts' digits become ASCII,
/// other spaces become ' ', and the spaces around it go. None if it has any
/// other non-ASCII character.
fn number_text(s: &str) -> Option<String> {
    let mut out = String::new();
    for c in s.chars() {
        if c.is_ascii() {
            out.push(c);
        } else if is_space(c) {
            out.push(' ');
        } else if let Some(zero) = DIGIT_ZEROS.iter().find(|&&z| (z..z + 10).contains(&(c as u32))) {
            out.push((b'0' + (c as u32 - zero) as u8) as char);
        } else {
            return None;
        }
    }
    Some(out.trim_matches(is_space).to_string())
}

/// Digits with single underscores between them, as int() and float() allow.
fn without_underscores(s: &str) -> Option<String> {
    let ok = !s.is_empty() && !s.starts_with('_') && !s.ends_with('_') && !s.contains("__")
        && s.chars().all(|c| c.is_ascii_digit() || c == '_');
    if ok { Some(s.replace('_', "")) } else { None }
}
""", deps=("is_space",))

helper("parse_int", """
/// Python's `int(text)`: Rust's parse() does not allow the spaces, `_`
/// separators and digits of other scripts that Python allows.
fn parse_int(s: &str) -> i64 {
    let bad = || -> ! { panic!("ValueError: invalid literal for int() with base 10: {s:?}") };
    let text = number_text(s).unwrap_or_else(|| bad());
    let (negative, digits) = match text.as_bytes().first() {
        Some(b'-') => (true, &text[1..]),
        Some(b'+') => (false, &text[1..]),
        _ => (false, &text[..]),
    };
    let digits = without_underscores(digits).unwrap_or_else(|| bad());
    let value: i128 = if digits.len() > 20 {
        panic!("py2rs: stopped: {s} does not fit in an i64")
    } else {
        digits.parse().unwrap()
    };
    let value = if negative { -value } else { value };
    i64::try_from(value).unwrap_or_else(|_| panic!("py2rs: stopped: {s} does not fit in an i64"))
}
""", deps=("number_text",))

helper("parse_float", """
/// Python's `float(text)`: like Rust's parse(), but with Python's spaces,
/// `_` separators and digits of other scripts.
fn parse_float(s: &str) -> f64 {
    let bad = || -> ! { panic!("ValueError: could not convert string to float: {s:?}") };
    let text = number_text(s).unwrap_or_else(|| bad());
    let (sign, body) = match text.as_bytes().first() {
        Some(b'-') => (-1.0, &text[1..]),
        Some(b'+') => (1.0, &text[1..]),
        _ => (1.0, &text[..]),
    };
    let lower = body.to_ascii_lowercase();
    if lower == "inf" || lower == "infinity" {
        return sign * f64::INFINITY;
    }
    if lower == "nan" {
        return f64::NAN.copysign(sign);
    }
    let (mantissa, exponent) = match lower.find('e') {
        Some(i) => (&lower[..i], Some(&lower[i + 1..])),
        None => (&lower[..], None),
    };
    let (whole, frac) = match mantissa.find('.') {
        Some(i) => (&mantissa[..i], &mantissa[i + 1..]),
        None => (mantissa, ""),
    };
    let clean = |p: &str| if p.is_empty() { Some(String::new()) } else { without_underscores(p) };
    let (whole, frac) = (clean(whole).unwrap_or_else(|| bad()), clean(frac).unwrap_or_else(|| bad()));
    if whole.is_empty() && frac.is_empty() {
        bad();
    }
    let mut normal = format!("0{whole}.{frac}");
    if let Some(e) = exponent {
        let (esign, edigits) = match e.as_bytes().first() {
            Some(b'-') => ("-", &e[1..]),
            Some(b'+') => ("", &e[1..]),
            _ => ("", e),
        };
        let edigits = without_underscores(edigits).unwrap_or_else(|| bad());
        normal.push_str(&format!("e{esign}{edigits}"));
    }
    sign * normal.parse::<f64>().unwrap_or_else(|_| bad())
}
""", deps=("number_text",))


def note(name: str) -> str:
    """The doc comment above a helper's definition: why it exists."""
    lines = HELPERS[name][0].splitlines()
    for i, line in enumerate(lines):
        if line.startswith((f"fn {name}(", f"fn {name}<", f"trait {name} ", f"struct {name} ")):
            doc = []
            for above in reversed(lines[:i]):
                if not above.startswith("///"):
                    break
                doc.append(above[3:].strip())
            return " ".join(reversed(doc))
    return ""


def resolve(names: set[str]) -> tuple[list[str], set[str]]:
    """The helpers' code in a fixed order, with everything they call, and the
    std items they need."""
    todo, seen = list(names), set()
    while todo:
        n = todo.pop()
        if n not in seen:
            seen.add(n)
            todo.extend(HELPERS[n][1])
    order = [n for n in HELPERS if n in seen]
    uses = {u for n in order for u in HELPERS[n][2]}
    code = [HELPERS[n][0] for n in order]
    if "repr_str" in seen:
        ranges = printable_ranges()
        code = [c.replace("{PRINTABLE_COUNT}", str(len(ranges)))
                 .replace("{PRINTABLE}", wrap_items([f"(0x{a:X}, 0x{b:X})" for a, b in ranges])) for c in code]
    if "number_text" in seen:
        zeros = digit_zeros()
        code = [c.replace("{DIGIT_COUNT}", str(len(zeros))).replace("{DIGIT_ZEROS}", wrap_numbers(zeros))
                for c in code]
    return code, uses


def digit_zeros() -> list[int]:
    """Code points of the digit 0 of each non-ASCII decimal digit run, from
    the running Python's Unicode tables."""
    import unicodedata
    return [cp for cp in range(0x80, 0x110000) if unicodedata.decimal(chr(cp), None) == 0]


# Blocks of marks, punctuation and symbols; only the parts that print in
# Python (and are not letters or digits) go into the table.
PRINTABLE_BLOCKS = [(0xA1, 0xFF), (0x300, 0x36F), (0x483, 0x489), (0x591, 0x5C7), (0x5F3, 0x5F4),
                    (0x600, 0x6FF), (0x900, 0x97F), (0x2010, 0x2027), (0x2030, 0x205E), (0x2070, 0x209C),
                    (0x20A0, 0x20C0), (0x20D0, 0x20F0), (0x2100, 0x218B), (0x2190, 0x2426), (0x2440, 0x244A),
                    (0x2460, 0x2B73), (0x2B76, 0x2BFF), (0x2E00, 0x2E5D), (0x3001, 0x303F), (0x3099, 0x309C),
                    (0xFE10, 0xFE19), (0xFE20, 0xFE6B), (0xFF01, 0xFF65), (0xFFE0, 0xFFEE),
                    (0x1F000, 0x1FBF9)]


def printable_ranges() -> list[tuple[int, int]]:
    """The printable, non-alphanumeric runs inside PRINTABLE_BLOCKS, from
    the running Python's Unicode tables."""
    out: list[tuple[int, int]] = []
    for lo, hi in PRINTABLE_BLOCKS:
        start = None
        for cp in range(lo, hi + 2):
            c = chr(cp) if cp <= hi else ""
            ok = bool(c) and c.isprintable() and not c.isalnum() and not c.isspace()
            if ok and start is None:
                start = cp
            elif not ok and start is not None:
                if out and out[-1][1] + 1 >= start:
                    out[-1] = (out[-1][0], cp - 1)
                else:
                    out.append((start, cp - 1))
                start = None
    return out


def wrap_numbers(values: list[int]) -> str:
    return wrap_items([f"0x{v:X}" for v in values])


def wrap_items(items: list[str]) -> str:
    lines, line = [], ""
    for it in items:
        if len(line) + len(it) + 2 > 88:
            lines.append(line.rstrip())
            line = ""
        line += it + ", "
    lines.append(line.rstrip().rstrip(","))
    return "\n    " + "\n    ".join(lines) + ",\n"
