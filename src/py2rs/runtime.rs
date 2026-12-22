// The py2rs runtime. The translator copies the sections a program needs into a
// `mod py` at the end of the generated file. Every function here reproduces one
// piece of CPython 3.14 behaviour exactly, or stops the program with a message
// when it cannot (exit code 3). It never returns a different answer than Python.
//
// A line `//@ section NAME requires A B` starts a section.

//@ section core
use std::cell::{Cell, RefCell};
use std::cmp::Ordering;
use std::io::Write;
use std::rc::Rc;

thread_local! {
    static OUT: RefCell<std::io::BufWriter<std::io::Stdout>> =
        RefCell::new(std::io::BufWriter::with_capacity(1 << 16, std::io::stdout()));
    // Python counts the module frame too, so the depth starts at 1.
    static DEPTH: Cell<u32> = const { Cell::new(1) };
    static REPR_ACTIVE: RefCell<Vec<usize>> = const { RefCell::new(Vec::new()) };
}

/// Text written to standard output, buffered like Python's own stdout.
pub fn write(s: &str) {
    OUT.with(|o| {
        let mut o = o.borrow_mut();
        // Python translates "\n" to "\r\n" on Windows.
        #[cfg(windows)]
        let r = o.write_all(s.replace('\n', "\r\n").as_bytes());
        #[cfg(not(windows))]
        let r = o.write_all(s.as_bytes());
        if r.is_err() {
            stop("cannot write to standard output");
        }
    });
}

pub fn flush() {
    OUT.with(|o| {
        let _ = o.borrow_mut().flush();
    });
}

/// `print(...)`: the arguments are already joined with `sep`.
pub fn print(line: String) {
    let mut line = line;
    line.push('\n');
    write(&line);
}

/// `print(..., end=...)`.
pub fn print_end(line: String, end: &str) {
    let mut line = line;
    line.push_str(end);
    write(&line);
}

/// An uncaught Python exception: the last line of the traceback, exit code 1.
pub fn raise(kind: &str, msg: &str) -> ! {
    flush();
    if msg.is_empty() {
        eprintln!("{kind}");
    } else {
        eprintln!("{kind}: {msg}");
    }
    std::process::exit(1)
}

/// The program reached something this translation cannot do exactly like
/// Python. It stops instead of giving a different answer (exit code 3).
pub fn stop(why: &str) -> ! {
    flush();
    eprintln!("py2rs: stopped: {why}");
    std::process::exit(3)
}

pub fn overflow() -> ! {
    stop("integer overflow: the exact result does not fit in 64 bits (Python ints have no limit; this translation uses i64)")
}

/// Runs the translated module on a thread with a large stack, so that deep
/// recursion fails with Python's RecursionError and not a stack overflow.
pub fn run(main: fn()) {
    let child = std::thread::Builder::new()
        .stack_size(1 << 30)
        .spawn(move || {
            main();
            flush();
        })
        .expect("cannot start the main thread");
    if child.join().is_err() {
        std::process::exit(101);
    }
}

/// Every translated function starts with `let _frame = py::enter();`, which
/// counts frames the way CPython does (limit 1000).
pub struct Frame;

impl Drop for Frame {
    fn drop(&mut self) {
        DEPTH.with(|d| d.set(d.get() - 1));
    }
}

pub fn enter() -> Frame {
    DEPTH.with(|d| {
        let n = d.get() + 1;
        if n > 1000 {
            raise("RecursionError", "maximum recursion depth exceeded");
        }
        d.set(n);
    });
    Frame
}

/// Guards against reprs of containers that contain themselves, like Python's
/// `[...]`. Returns false when `id` is already being printed.
pub fn repr_enter(id: usize) -> bool {
    REPR_ACTIVE.with(|a| {
        let mut a = a.borrow_mut();
        if a.contains(&id) {
            return false;
        }
        if a.len() > 200 {
            stop("structure nested too deeply to print");
        }
        a.push(id);
        true
    })
}

pub fn repr_leave(id: usize) {
    REPR_ACTIVE.with(|a| {
        let mut a = a.borrow_mut();
        if let Some(p) = a.iter().rposition(|x| *x == id) {
            a.remove(p);
        }
    })
}

// ---------------------------------------------------------------- int

pub fn add(a: i64, b: i64) -> i64 {
    a.checked_add(b).unwrap_or_else(|| overflow())
}

pub fn sub(a: i64, b: i64) -> i64 {
    a.checked_sub(b).unwrap_or_else(|| overflow())
}

pub fn mul(a: i64, b: i64) -> i64 {
    a.checked_mul(b).unwrap_or_else(|| overflow())
}

pub fn neg(a: i64) -> i64 {
    a.checked_neg().unwrap_or_else(|| overflow())
}

pub fn abs(a: i64) -> i64 {
    a.checked_abs().unwrap_or_else(|| overflow())
}

/// `a // b`: Python rounds towards negative infinity, Rust towards zero.
pub fn floordiv(a: i64, b: i64) -> i64 {
    if b == 0 {
        raise("ZeroDivisionError", "division by zero");
    }
    if b == -1 {
        return neg(a);
    }
    let q = a / b;
    if a % b != 0 && ((a < 0) != (b < 0)) { q - 1 } else { q }
}

/// `a % b`: in Python the result has the sign of `b`.
pub fn modulo(a: i64, b: i64) -> i64 {
    if b == 0 {
        raise("ZeroDivisionError", "division by zero");
    }
    if b == -1 {
        return 0;
    }
    let r = a % b;
    if r != 0 && ((r < 0) != (b < 0)) { r + b } else { r }
}

pub fn divmod(a: i64, b: i64) -> (i64, i64) {
    (floordiv(a, b), modulo(a, b))
}

/// `a ** e` for `e >= 0`.
pub fn pow(a: i64, e: i64) -> i64 {
    if e < 0 {
        stop("negative int exponent");
    }
    let (mut result, mut base, mut e) = (1i64, a, e);
    loop {
        if e & 1 == 1 {
            result = mul(result, base);
        }
        e >>= 1;
        if e == 0 {
            return result;
        }
        base = mul(base, base);
    }
}

/// `a / b` for two ints, correctly rounded like CPython's long_true_divide.
pub fn truediv(a: i64, b: i64) -> f64 {
    if b == 0 {
        raise("ZeroDivisionError", "division by zero");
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
    // Scale so the quotient has at least 55 significant bits, then fold the
    // remainder into a sticky bit; one rounding then gives the exact answer.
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

pub fn lshift(a: i64, n: i64) -> i64 {
    if n < 0 {
        raise("ValueError", "negative shift count");
    }
    if a == 0 {
        return 0;
    }
    if n >= 64 {
        overflow();
    }
    let r = a << n;
    if r >> n != a {
        overflow();
    }
    r
}

pub fn rshift(a: i64, n: i64) -> i64 {
    if n < 0 {
        raise("ValueError", "negative shift count");
    }
    if n >= 64 {
        return if a < 0 { -1 } else { 0 };
    }
    a >> n
}

// ---------------------------------------------------------------- float

pub fn fdiv(a: f64, b: f64) -> f64 {
    if b == 0.0 {
        raise("ZeroDivisionError", "division by zero");
    }
    a / b
}

/// `a % b` for floats (CPython float_rem).
pub fn fmod(v: f64, w: f64) -> f64 {
    if w == 0.0 {
        raise("ZeroDivisionError", "division by zero");
    }
    let m = v % w;
    if m != 0.0 {
        if (w < 0.0) != (m < 0.0) { m + w } else { m }
    } else {
        0.0f64.copysign(w)
    }
}

/// CPython's _float_div_mod.
fn float_div_mod(vx: f64, wx: f64) -> (f64, f64) {
    let mut m = vx % wx;
    let mut div = (vx - m) / wx;
    if m != 0.0 {
        if (wx < 0.0) != (m < 0.0) {
            m += wx;
            div -= 1.0;
        }
    } else {
        m = 0.0f64.copysign(wx);
    }
    let floordiv = if div != 0.0 {
        let mut f = div.floor();
        if div - f > 0.5 {
            f += 1.0;
        }
        f
    } else {
        0.0f64.copysign(vx / wx)
    };
    (floordiv, m)
}

pub fn ffloordiv(v: f64, w: f64) -> f64 {
    if w == 0.0 {
        raise("ZeroDivisionError", "division by zero");
    }
    float_div_mod(v, w).0
}

pub fn fdivmod(v: f64, w: f64) -> (f64, f64) {
    if w == 0.0 {
        raise("ZeroDivisionError", "division by zero");
    }
    float_div_mod(v, w)
}

fn is_odd_integer(x: f64) -> bool {
    (x.abs() % 2.0) == 1.0
}

/// `v ** w` for floats (CPython float_pow).
pub fn fpow(v: f64, w: f64) -> f64 {
    let (mut iv, iw) = (v, w);
    if iw == 0.0 {
        return 1.0;
    }
    if iv.is_nan() {
        return iv;
    }
    if iw.is_nan() {
        return if iv == 1.0 { 1.0 } else { iw };
    }
    if iw.is_infinite() {
        iv = iv.abs();
        return if iv == 1.0 {
            1.0
        } else if (iw > 0.0) == (iv > 1.0) {
            iw.abs()
        } else {
            0.0
        };
    }
    if iv.is_infinite() {
        let odd = is_odd_integer(iw);
        return if iw > 0.0 {
            if odd { iv } else { iv.abs() }
        } else if odd {
            0.0f64.copysign(iv)
        } else {
            0.0
        };
    }
    if iv == 0.0 {
        let odd = is_odd_integer(iw);
        if iw < 0.0 {
            raise("ZeroDivisionError", "zero to a negative power");
        }
        return if odd { iv } else { 0.0 };
    }
    let mut negate = false;
    if iv < 0.0 {
        if iw != iw.floor() {
            stop("a negative number to a fractional power is a complex number in Python");
        }
        iv = -iv;
        negate = is_odd_integer(iw);
    }
    if iv == 1.0 {
        return if negate { -1.0 } else { 1.0 };
    }
    let ix = iv.powf(iw);
    if ix.is_infinite() {
        stop("float overflow in ** (Python raises OverflowError with a platform-specific message)");
    }
    if negate { -ix } else { ix }
}

/// Exact comparison of an int with a float, as Python does it (no rounding).
pub fn cmp_int_float(i: i64, f: f64) -> Option<Ordering> {
    if f.is_nan() {
        return None;
    }
    if f >= 9223372036854775808.0 {
        return Some(Ordering::Less);
    }
    if f < -9223372036854775808.0 {
        return Some(Ordering::Greater);
    }
    let t = f.floor();
    match i.cmp(&(t as i64)) {
        Ordering::Equal if f > t => Some(Ordering::Less),
        o => Some(o),
    }
}

pub fn int_to_float(i: i64) -> f64 {
    i as f64
}

/// `int(x)` for a float.
pub fn float_to_int(x: f64) -> i64 {
    if x.is_nan() {
        raise("ValueError", "cannot convert float NaN to integer");
    }
    if x.is_infinite() {
        raise("OverflowError", "cannot convert float infinity to integer");
    }
    let t = x.trunc();
    if !(-9223372036854775808.0..9223372036854775808.0).contains(&t) {
        overflow();
    }
    t as i64
}

/// `round(x)` for a float: half to even, result is an int.
pub fn round_float(x: f64) -> i64 {
    float_to_int(x.round_ties_even())
}

pub fn floor(x: f64) -> i64 {
    float_to_int(x.floor())
}

pub fn ceil(x: f64) -> i64 {
    float_to_int(x.ceil())
}

pub fn sqrt(x: f64) -> f64 {
    if x < 0.0 {
        raise("ValueError", &format!("expected a nonnegative input, got {}", float_repr(x)));
    }
    x.sqrt()
}

/// `math.isqrt(n)`.
pub fn isqrt(n: i64) -> i64 {
    if n < 0 {
        raise("ValueError", "isqrt() argument must be nonnegative");
    }
    let mut r = (n as f64).sqrt() as i64;
    while r > 0 && (r as i128) * (r as i128) > n as i128 {
        r -= 1;
    }
    while ((r + 1) as i128) * ((r + 1) as i128) <= n as i128 {
        r += 1;
    }
    r
}

/// The exact decimal value of a finite float: (digits without trailing
/// zeros, decpt) with |x| = 0.d1d2d3... * 10^decpt.
pub fn exact_digits(x: f64) -> (Vec<u8>, i32) {
    if x == 0.0 {
        return (Vec::new(), 1);
    }
    let s = format!("{:.800e}", x.abs());
    let (mant, exp) = s.split_once('e').unwrap();
    let mut digits: Vec<u8> = mant.bytes().filter(u8::is_ascii_digit).map(|b| b - b'0').collect();
    while digits.last() == Some(&0) {
        digits.pop();
    }
    (digits, exp.parse::<i32>().unwrap() + 1)
}

/// Rounds 0.d1d2... * 10^decpt to `after` digits after the decimal point,
/// half to even on the exact value (how CPython formats and rounds floats).
pub fn round_digits(digits: &[u8], decpt: i32, after: i32) -> (Vec<u8>, i32) {
    let keep = decpt as i64 + after as i64;
    if keep < 0 {
        return (Vec::new(), decpt);
    }
    let keep = keep as usize;
    if keep >= digits.len() {
        return (digits.to_vec(), decpt);
    }
    let mut kept = digits[..keep].to_vec();
    let first = digits[keep];
    let rest_nonzero = digits[keep + 1..].iter().any(|d| *d != 0);
    let last_odd = kept.last().is_some_and(|d| d % 2 == 1);
    let up = first > 5 || (first == 5 && (rest_nonzero || last_odd));
    let mut decpt = decpt;
    if up {
        let mut i = kept.len();
        loop {
            if i == 0 {
                kept.insert(0, 1);
                decpt += 1;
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
    (kept, decpt)
}

/// `round(x, n)` for a float (CPython double_round).
pub fn round_float_to(x: f64, n: i64) -> f64 {
    if !x.is_finite() {
        return x;
    }
    if n > 323 {
        return x;
    }
    if n < -308 {
        return 0.0 * x;
    }
    let (digits, decpt) = exact_digits(x);
    let (rounded, decpt) = round_digits(&digits, decpt, n as i32);
    let mut text = String::new();
    if x.is_sign_negative() {
        text.push('-');
    }
    text.push('0');
    for d in &rounded {
        text.push((b'0' + d) as char);
    }
    text.push_str(&format!("e{}", decpt - rounded.len() as i32));
    let r: f64 = text.parse().unwrap();
    if r.is_infinite() {
        raise("OverflowError", "rounded value too large to represent");
    }
    r
}

/// `round(x, n)` for an int: half to even.
pub fn round_int_to(x: i64, n: i64) -> i64 {
    if n >= 0 {
        return x;
    }
    if n < -18 {
        return 0;
    }
    let p = 10i128.pow((-n) as u32);
    let x128 = x as i128;
    let q = x128.div_euclid(p);
    let r = x128.rem_euclid(p);
    let twice = 2 * r;
    let q = if twice > p || (twice == p && q % 2 != 0) { q + 1 } else { q };
    let result = q * p;
    if result > i64::MAX as i128 || result < i64::MIN as i128 {
        overflow();
    }
    result as i64
}

/// The exact decimal digits of a float when there are at most 39 of them:
/// x = m * 2^e, so the digits are those of m * 2^e or m * 5^-e.
fn exact_short_digits(x: f64) -> Option<(Vec<u8>, i32)> {
    let bits = x.abs().to_bits();
    let exp_bits = ((bits >> 52) & 0x7ff) as i32;
    let frac = bits & ((1u64 << 52) - 1);
    let (mut m, mut e) = if exp_bits == 0 { (frac, -1074) } else { (frac | (1u64 << 52), exp_bits - 1075) };
    if m == 0 {
        return None;
    }
    while m & 1 == 0 {
        m >>= 1;
        e += 1;
    }
    let (n, scale): (u128, i32) = if e >= 0 {
        if e > 74 {
            return None;
        }
        ((m as u128) << e, 0)
    } else {
        let k = (-e) as u32;
        if k > 32 {
            return None;
        }
        ((m as u128).checked_mul(5u128.pow(k))?, -(k as i32))
    };
    let text = n.to_string();
    let mut digits: Vec<u8> = text.bytes().map(|b| b - b'0').collect();
    let decpt = digits.len() as i32 + scale;
    while digits.last() == Some(&0) {
        digits.pop();
    }
    Some((digits, decpt))
}

/// The shortest digits that read back as x, choosing like CPython's repr
/// (David Gay's dtoa, mode 0): Rust's shortest output has the right length;
/// on an exact tie CPython takes the even last digit, Rust may round up.
fn shortest_digits(x: f64) -> (String, i32) {
    let s = format!("{:e}", x.abs());
    let (mant, exp) = s.split_once('e').unwrap();
    let digits: String = mant.chars().filter(char::is_ascii_digit).collect();
    let decpt = exp.parse::<i32>().unwrap() + 1;
    let n = digits.len() as i32;
    if let Some((exact, edecpt)) = exact_short_digits(x) {
        if exact.len() as i32 == n + 1 && exact.last() == Some(&5) {
            let (r, rdecpt) = round_digits(&exact, edecpt, n - edecpt);
            if !r.is_empty() {
                let text: String = r.iter().map(|d| (b'0' + d) as char).collect();
                let back: f64 = format!("0.{}e{}", text, rdecpt).parse().unwrap();
                if back == x.abs() {
                    return (text, rdecpt);
                }
            }
        }
    }
    (digits, decpt)
}

/// `repr(x)` for a float: the shortest string that reads back the same.
pub fn float_repr(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.into();
    }
    if x == 0.0 {
        return if x.is_sign_negative() { "-0.0" } else { "0.0" }.into();
    }
    let (digits, decpt) = shortest_digits(x);
    let mut out = String::new();
    if x < 0.0 {
        out.push('-');
    }
    if decpt <= -4 || decpt > 16 {
        out.push_str(&digits[..1]);
        if digits.len() > 1 {
            out.push('.');
            out.push_str(&digits[1..]);
        }
        let e = decpt - 1;
        out.push_str(&format!("e{}{:02}", if e < 0 { '-' } else { '+' }, e.abs()));
    } else if decpt <= 0 {
        out.push_str("0.");
        out.push_str(&"0".repeat((-decpt) as usize));
        out.push_str(&digits);
    } else if decpt as usize >= digits.len() {
        out.push_str(&digits);
        out.push_str(&"0".repeat(decpt as usize - digits.len()));
        out.push_str(".0");
    } else {
        out.push_str(&digits[..decpt as usize]);
        out.push('.');
        out.push_str(&digits[decpt as usize..]);
    }
    out
}

// ---------------------------------------------------------------- traits

/// `str(x)` and `repr(x)`.
pub trait Repr {
    fn repr(&self) -> String;
    fn str(&self) -> String {
        self.repr()
    }
}

impl Repr for i64 {
    fn repr(&self) -> String {
        self.to_string()
    }
}

impl Repr for f64 {
    fn repr(&self) -> String {
        float_repr(*self)
    }
}

impl Repr for bool {
    fn repr(&self) -> String {
        if *self { "True" } else { "False" }.into()
    }
}

impl Repr for String {
    fn repr(&self) -> String {
        str_repr(self)
    }
    fn str(&self) -> String {
        self.clone()
    }
}

/// `repr(s)` for a str (CPython unicode_repr).
pub fn str_repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(quote);
    for c in s.chars() {
        match c {
            _ if c == quote || c == '\\' => {
                out.push('\\');
                out.push(c);
            }
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            _ if (c as u32) < 0x20 || c as u32 == 0x7f => out.push_str(&format!("\\x{:02x}", c as u32)),
            _ if c.is_ascii() => out.push(c),
            _ if uni::printable(c) => out.push(c),
            _ if (c as u32) < 0x100 => out.push_str(&format!("\\x{:02x}", c as u32)),
            _ if (c as u32) < 0x10000 => out.push_str(&format!("\\u{:04x}", c as u32)),
            _ => out.push_str(&format!("\\U{:08x}", c as u32)),
        }
    }
    out.push(quote);
    out
}

/// `==` as Python's containers do it. `eq_item` is the comparison used inside
/// lists, tuples and dicts, where CPython first checks object identity.
pub trait PyEq {
    fn py_eq(&self, other: &Self) -> bool;
    fn py_eq_item(&self, other: &Self) -> bool {
        self.py_eq(other)
    }
}

impl PyEq for i64 {
    fn py_eq(&self, o: &Self) -> bool {
        self == o
    }
}

impl PyEq for bool {
    fn py_eq(&self, o: &Self) -> bool {
        self == o
    }
}

impl PyEq for String {
    fn py_eq(&self, o: &Self) -> bool {
        self == o
    }
}

impl PyEq for f64 {
    fn py_eq(&self, o: &Self) -> bool {
        self == o
    }
    fn py_eq_item(&self, o: &Self) -> bool {
        if self.is_nan() || o.is_nan() {
            stop("comparing a container that holds NaN: Python's answer depends on object identity");
        }
        self == o
    }
}

/// `<` and friends. Only `lt` is needed by sort, min and max.
pub trait PyOrd: PyEq {
    fn py_lt(&self, other: &Self) -> bool;
    fn has_nan(&self) -> bool {
        false
    }
    fn py_gt(&self, other: &Self) -> bool {
        other.py_lt(self)
    }
    fn py_le(&self, other: &Self) -> bool;
    fn py_ge(&self, other: &Self) -> bool {
        other.py_le(self)
    }
}

impl PyOrd for i64 {
    fn py_lt(&self, o: &Self) -> bool {
        self < o
    }
    fn py_le(&self, o: &Self) -> bool {
        self <= o
    }
}

impl PyOrd for bool {
    fn py_lt(&self, o: &Self) -> bool {
        self < o
    }
    fn py_le(&self, o: &Self) -> bool {
        self <= o
    }
}

impl PyOrd for String {
    fn py_lt(&self, o: &Self) -> bool {
        self < o
    }
    fn py_le(&self, o: &Self) -> bool {
        self <= o
    }
}

impl PyOrd for f64 {
    fn py_lt(&self, o: &Self) -> bool {
        self < o
    }
    fn py_le(&self, o: &Self) -> bool {
        self <= o
    }
    fn has_nan(&self) -> bool {
        self.is_nan()
    }
}

/// Truth value, as in `if x:`.
pub trait Truth {
    fn truth(&self) -> bool;
}

impl Truth for i64 {
    fn truth(&self) -> bool {
        *self != 0
    }
}

impl Truth for f64 {
    fn truth(&self) -> bool {
        *self != 0.0
    }
}

impl Truth for bool {
    fn truth(&self) -> bool {
        *self
    }
}

impl Truth for String {
    fn truth(&self) -> bool {
        !self.is_empty()
    }
}

macro_rules! tuple_impls {
    ($(($($t:ident $i:tt),+)),+) => {$(
        impl<$($t: Repr),+> Repr for ($($t,)+) {
            fn repr(&self) -> String {
                let parts: Vec<String> = vec![$(self.$i.repr()),+];
                if parts.len() == 1 {
                    format!("({},)", parts[0])
                } else {
                    format!("({})", parts.join(", "))
                }
            }
        }
        impl<$($t: PyEq),+> PyEq for ($($t,)+) {
            fn py_eq(&self, o: &Self) -> bool {
                $(self.$i.py_eq_item(&o.$i))&&+
            }
        }
        impl<$($t: PyOrd),+> PyOrd for ($($t,)+) {
            fn py_lt(&self, o: &Self) -> bool {
                $(if !self.$i.py_eq_item(&o.$i) { return self.$i.py_lt(&o.$i); })+
                false
            }
            fn py_le(&self, o: &Self) -> bool {
                $(if !self.$i.py_eq_item(&o.$i) { return self.$i.py_le(&o.$i); })+
                true
            }
            fn has_nan(&self) -> bool {
                $(self.$i.has_nan())||+
            }
        }
        impl<$($t),+> Truth for ($($t,)+) {
            fn truth(&self) -> bool {
                true
            }
        }
    )+};
}

tuple_impls!(
    (A 0),
    (A 0, B 1),
    (A 0, B 1, C 2),
    (A 0, B 1, C 2, D 3),
    (A 0, B 1, C 2, D 3, E 4),
    (A 0, B 1, C 2, D 3, E 4, F 5),
    (A 0, B 1, C 2, D 3, E 4, F 5, G 6),
    (A 0, B 1, C 2, D 3, E 4, F 5, G 6, H 7)
);

/// Python's `max(a, b)` keeps `a` unless `b > a`; `min` unless `b < a`.
pub fn max2<T: PyOrd>(a: T, b: T) -> T {
    if b.py_gt(&a) { b } else { a }
}

pub fn min2<T: PyOrd>(a: T, b: T) -> T {
    if b.py_lt(&a) { b } else { a }
}

/// `max(iterable)` / `min(iterable)`.
pub fn max_of<T: PyOrd>(items: impl IntoIterator<Item = T>, what: &str) -> T {
    let mut it = items.into_iter();
    let Some(mut best) = it.next() else {
        raise("ValueError", &format!("{what}() iterable argument is empty"));
    };
    for x in it {
        if (what == "max" && x.py_gt(&best)) || (what == "min" && x.py_lt(&best)) {
            best = x;
        }
    }
    best
}

/// `max(iterable, key=f)` / `min(iterable, key=f)`.
pub fn max_by<T, K: PyOrd>(items: impl IntoIterator<Item = T>, what: &str, key: impl Fn(&T) -> K) -> T {
    let mut it = items.into_iter();
    let Some(mut best) = it.next() else {
        raise("ValueError", &format!("{what}() iterable argument is empty"));
    };
    let mut best_key = key(&best);
    for x in it {
        let k = key(&x);
        if (what == "max" && k.py_gt(&best_key)) || (what == "min" && k.py_lt(&best_key)) {
            best = x;
            best_key = k;
        }
    }
    best
}

/// `max(iterable, default=d)`.
pub fn max_of_or<T: PyOrd>(items: impl IntoIterator<Item = T>, what: &str, default: T) -> T {
    let mut it = items.into_iter().peekable();
    if it.peek().is_none() { default } else { max_of(it, what) }
}

/// `max(iterable, key=f, default=d)`.
pub fn max_by_or<T, K: PyOrd>(
    items: impl IntoIterator<Item = T>, what: &str, key: impl Fn(&T) -> K, default: T,
) -> T {
    let mut it = items.into_iter().peekable();
    if it.peek().is_none() { default } else { max_by(it, what, key) }
}

/// `sum(ints)`.
pub fn sum_int(items: impl IntoIterator<Item = i64>) -> i64 {
    items.into_iter().fold(0, add)
}

/// `sum(floats)`: CPython 3.12+ adds with Neumaier compensation.
pub fn sum_float(items: impl IntoIterator<Item = f64>) -> f64 {
    let mut it = items.into_iter();
    let Some(first) = it.next() else {
        stop("sum() of an empty float list is the int 0 in Python");
    };
    let (mut hi, mut lo) = (0.0 + first, 0.0f64);
    for x in it {
        let t = hi + x;
        if hi.abs() >= x.abs() {
            lo += (hi - t) + x;
        } else {
            lo += (x - t) + hi;
        }
        hi = t;
    }
    if lo != 0.0 && lo.is_finite() { hi + lo } else { hi }
}

/// `chr(i)`.
pub fn chr(i: i64) -> String {
    if !(0..0x110000).contains(&i) {
        raise("ValueError", "chr() arg not in range(0x110000)");
    }
    match char::from_u32(i as u32) {
        Some(c) => c.to_string(),
        None => stop("chr() of a surrogate code point, which Rust strings cannot hold"),
    }
}

/// `ord(s)`.
pub fn ord(s: &str) -> i64 {
    let mut it = s.chars();
    match (it.next(), it.next()) {
        (Some(c), None) => c as i64,
        _ => raise(
            "TypeError",
            &format!("ord() expected a character, but string of length {} found", str_len(s)),
        ),
    }
}

/// `len(s)`: Python counts code points, not bytes.
pub fn str_len(s: &str) -> i64 {
    if s.is_ascii() { s.len() as i64 } else { s.chars().count() as i64 }
}

/// Python's index normalisation: negative counts from the end.
pub fn norm_index(i: i64, len: i64) -> Option<usize> {
    let j = if i < 0 { i + len } else { i };
    if j < 0 || j >= len { None } else { Some(j as usize) }
}

/// `s[i]`.
pub fn str_index(s: &str, i: i64) -> String {
    let len = str_len(s);
    match norm_index(i, len) {
        Some(j) if s.is_ascii() => s[j..j + 1].to_string(),
        Some(j) => s.chars().nth(j).unwrap().to_string(),
        None => raise("IndexError", "string index out of range"),
    }
}

/// CPython's PySlice_AdjustIndices: the indices a slice visits.
pub fn slice_indices(len: i64, start: Option<i64>, stop_: Option<i64>, step: Option<i64>) -> Vec<usize> {
    let step = step.unwrap_or(1);
    if step == 0 {
        raise("ValueError", "slice step cannot be zero");
    }
    let adjust = |v: Option<i64>, default: i64| -> i64 {
        match v {
            None => default,
            Some(v) if v < 0 => {
                let v = v + len;
                if v < 0 { if step < 0 { -1 } else { 0 } } else { v }
            }
            Some(v) if v >= len => {
                if step < 0 { len - 1 } else { len }
            }
            Some(v) => v,
        }
    };
    let (start, stop_) = if step > 0 {
        (adjust(start, 0), adjust(stop_, len))
    } else {
        (adjust(start, len - 1), adjust(stop_, -1))
    };
    let mut out = Vec::new();
    let mut i = start;
    while (step > 0 && i < stop_) || (step < 0 && i > stop_) {
        out.push(i as usize);
        i += step;
    }
    out
}

/// `s[a:b:c]`.
pub fn str_slice(s: &str, start: Option<i64>, stop_: Option<i64>, step: Option<i64>) -> String {
    let chars: Vec<char> = s.chars().collect();
    slice_indices(chars.len() as i64, start, stop_, step).into_iter().map(|i| chars[i]).collect()
}

/// `s * n`.
pub fn str_repeat(s: &str, n: i64) -> String {
    if n <= 0 || s.is_empty() {
        return String::new();
    }
    if (s.len() as u128) * (n as u128) > (1u128 << 40) {
        stop("string repetition too large");
    }
    s.repeat(n as usize)
}

/// Iterates a str one code point at a time, each as a str.
pub fn chars(s: &str) -> impl Iterator<Item = String> + use<> {
    s.chars().map(String::from).collect::<Vec<_>>().into_iter()
}

/// `range(start, stop, step)`.
pub fn range(start: i64, stop_: i64, step: i64) -> impl Iterator<Item = i64> + Clone {
    if step == 0 {
        raise("ValueError", "range() arg 3 must not be zero");
    }
    let (start, stop_, step) = (start as i128, stop_ as i128, step as i128);
    let len = if step > 0 {
        if stop_ > start { (stop_ - start + step - 1) / step } else { 0 }
    } else if stop_ < start {
        (start - stop_ - step - 1) / (-step)
    } else {
        0
    };
    (0..len).map(move |k| (start + k * step) as i64)
}

/// `x in range(...)`.
pub fn range_contains(start: i64, stop_: i64, step: i64, x: i64) -> bool {
    if step == 0 {
        raise("ValueError", "range() arg 3 must not be zero");
    }
    let (start, stop_, step, x) = (start as i128, stop_ as i128, step as i128, x as i128);
    let inside = if step > 0 { start <= x && x < stop_ } else { stop_ < x && x <= start };
    inside && (x - start) % step == 0
}

/// `len(range(...))`.
pub fn range_len(start: i64, stop_: i64, step: i64) -> i64 {
    range(start, stop_, step).count() as i64
}

/// `enumerate(it, start)`.
pub fn enumerate<T>(it: impl Iterator<Item = T>, start: i64) -> impl Iterator<Item = (i64, T)> {
    let mut i = start;
    it.map(move |x| {
        let k = i;
        i = add(i, 1);
        (k, x)
    })
}

/// `all(...)` and `any(...)` over a lazily computed sequence.
pub fn all(it: impl Iterator<Item = bool>) -> bool {
    for x in it {
        if !x {
            return false;
        }
    }
    true
}

pub fn any(it: impl Iterator<Item = bool>) -> bool {
    for x in it {
        if x {
            return true;
        }
    }
    false
}

//@ section list requires core
/// A Python list: shared and mutable, so `b = a` aliases like in Python.
pub struct List<T>(pub Rc<RefCell<Vec<T>>>);

impl<T> Clone for List<T> {
    fn clone(&self) -> Self {
        List(self.0.clone())
    }
}

impl<T: Clone> List<T> {
    pub fn new(items: Vec<T>) -> Self {
        List(Rc::new(RefCell::new(items)))
    }

    pub fn len(&self) -> i64 {
        self.0.borrow().len() as i64
    }

    pub fn get(&self, i: i64) -> T {
        let v = self.0.borrow();
        match norm_index(i, v.len() as i64) {
            Some(j) => v[j].clone(),
            None => raise("IndexError", "list index out of range"),
        }
    }

    pub fn set(&self, i: i64, x: T) {
        let mut v = self.0.borrow_mut();
        match norm_index(i, v.len() as i64) {
            Some(j) => v[j] = x,
            None => raise("IndexError", "list assignment index out of range"),
        }
    }

    pub fn del(&self, i: i64) {
        let mut v = self.0.borrow_mut();
        match norm_index(i, v.len() as i64) {
            Some(j) => {
                v.remove(j);
            }
            None => raise("IndexError", "list assignment index out of range"),
        }
    }

    pub fn append(&self, x: T) {
        self.0.borrow_mut().push(x);
    }

    /// `a.extend(b)` and `a += b`: CPython copies `b` first, so `a += a` works.
    pub fn extend(&self, items: Vec<T>) {
        self.0.borrow_mut().extend(items);
    }

    pub fn insert(&self, i: i64, x: T) {
        let mut v = self.0.borrow_mut();
        let n = v.len() as i64;
        let j = if i < 0 { (i + n).max(0) } else { i.min(n) };
        v.insert(j as usize, x);
    }

    pub fn pop(&self) -> T {
        match self.0.borrow_mut().pop() {
            Some(x) => x,
            None => raise("IndexError", "pop from empty list"),
        }
    }

    pub fn pop_at(&self, i: i64) -> T {
        let mut v = self.0.borrow_mut();
        if v.is_empty() {
            raise("IndexError", "pop from empty list");
        }
        match norm_index(i, v.len() as i64) {
            Some(j) => v.remove(j),
            None => raise("IndexError", "pop index out of range"),
        }
    }

    pub fn clear(&self) {
        let old = std::mem::take(&mut *self.0.borrow_mut());
        drop(old);
    }

    pub fn reverse(&self) {
        self.0.borrow_mut().reverse();
    }

    /// A new list with the same items (`a.copy()`, `a[:]`, `list(a)`).
    pub fn copy(&self) -> Self {
        List::new(self.0.borrow().clone())
    }

    pub fn snapshot(&self) -> Vec<T> {
        self.0.borrow().clone()
    }

    pub fn slice(&self, start: Option<i64>, stop_: Option<i64>, step: Option<i64>) -> Self {
        let v = self.0.borrow();
        List::new(slice_indices(v.len() as i64, start, stop_, step).into_iter().map(|i| v[i].clone()).collect())
    }

    pub fn concat(&self, other: &List<T>) -> Self {
        let mut v = self.snapshot();
        v.extend(other.snapshot());
        List::new(v)
    }

    pub fn repeat(&self, n: i64) -> Self {
        let v = self.0.borrow();
        if n <= 0 || v.is_empty() {
            return List::new(Vec::new());
        }
        if (v.len() as u128) * (n as u128) > (1u128 << 32) {
            stop("list repetition too large");
        }
        let mut out = Vec::with_capacity(v.len() * n as usize);
        for _ in 0..n {
            out.extend(v.iter().cloned());
        }
        List::new(out)
    }

    /// Iterates like CPython's list iterator: the length is checked at every
    /// step, so appending inside the loop is seen by the loop.
    pub fn iter(&self) -> ListIter<T> {
        ListIter { list: self.clone(), i: 0 }
    }

    /// `reversed(a)`.
    pub fn reversed(&self) -> ListRevIter<T> {
        ListRevIter { list: self.clone(), i: self.len() - 1 }
    }
}

impl<T: Clone + PyEq> List<T> {
    pub fn contains(&self, x: &T) -> bool {
        let n = self.len();
        for i in 0..n {
            let Some(item) = self.0.borrow().get(i as usize).cloned() else { break };
            if item.py_eq_item(x) {
                return true;
            }
        }
        false
    }

    pub fn index(&self, x: &T) -> i64 {
        let mut i = 0;
        while let Some(item) = self.0.borrow().get(i as usize).cloned() {
            if item.py_eq_item(x) {
                return i;
            }
            i += 1;
        }
        raise("ValueError", "list.index(x): x not in list")
    }

    pub fn count(&self, x: &T) -> i64 {
        let mut i = 0;
        let mut n = 0;
        while let Some(item) = self.0.borrow().get(i as usize).cloned() {
            if item.py_eq_item(x) {
                n += 1;
            }
            i += 1;
        }
        n
    }

    pub fn remove(&self, x: &T) {
        let i = {
            let mut i = 0;
            loop {
                let Some(item) = self.0.borrow().get(i).cloned() else {
                    raise("ValueError", "list.remove(x): x not in list");
                };
                if item.py_eq_item(x) {
                    break i;
                }
                i += 1;
            }
        };
        self.0.borrow_mut().remove(i);
    }
}

impl<T: Clone + PyOrd> List<T> {
    /// `a.sort()` / `a.sort(reverse=True)`: stable, like Python's.
    pub fn sort(&self, reverse: bool) {
        self.sort_by_key(reverse, |x| x.clone());
    }
}

impl<T: Clone> List<T> {

    /// `a.sort(key=f)`. While sorting, the list is empty, as in CPython.
    pub fn sort_by_key<K: PyOrd>(&self, reverse: bool, key: impl Fn(&T) -> K) {
        let items = std::mem::take(&mut *self.0.borrow_mut());
        let keys: Vec<K> = items.iter().map(&key).collect();
        if keys.iter().any(PyOrd::has_nan) {
            stop("sorting values that include NaN: CPython's order then depends on its sort algorithm");
        }
        let mut order: Vec<usize> = (0..items.len()).collect();
        order.sort_by(|&a, &b| {
            let (ka, kb) = if reverse { (&keys[b], &keys[a]) } else { (&keys[a], &keys[b]) };
            if ka.py_lt(kb) {
                Ordering::Less
            } else if kb.py_lt(ka) {
                Ordering::Greater
            } else {
                Ordering::Equal
            }
        });
        let mut slots: Vec<Option<T>> = items.into_iter().map(Some).collect();
        let sorted: Vec<T> = order.into_iter().map(|i| slots[i].take().unwrap()).collect();
        let mut v = self.0.borrow_mut();
        if !v.is_empty() {
            raise("ValueError", "list modified during sort");
        }
        *v = sorted;
    }
}

/// `sorted(items)`.
pub fn sorted<T: Clone + PyOrd>(items: Vec<T>, reverse: bool) -> List<T> {
    let l = List::new(items);
    l.sort(reverse);
    l
}

pub fn sorted_by_key<T: Clone, K: PyOrd>(items: Vec<T>, reverse: bool, key: impl Fn(&T) -> K) -> List<T> {
    let l = List::new(items);
    l.sort_by_key(reverse, key);
    l
}

pub struct ListIter<T> {
    list: List<T>,
    i: usize,
}

impl<T: Clone> Iterator for ListIter<T> {
    type Item = T;
    fn next(&mut self) -> Option<T> {
        let item = self.list.0.borrow().get(self.i).cloned();
        if item.is_some() {
            self.i += 1;
        } else {
            self.i = usize::MAX;
        }
        item
    }
}

pub struct ListRevIter<T> {
    list: List<T>,
    i: i64,
}

impl<T: Clone> Iterator for ListRevIter<T> {
    type Item = T;
    fn next(&mut self) -> Option<T> {
        if self.i >= 0 && self.i < self.list.len() {
            let item = self.list.0.borrow()[self.i as usize].clone();
            self.i -= 1;
            Some(item)
        } else {
            self.i = -1;
            None
        }
    }
}

impl<T: Repr> Repr for List<T> {
    fn repr(&self) -> String {
        let id = Rc::as_ptr(&self.0) as *const u8 as usize;
        if !repr_enter(id) {
            return "[...]".into();
        }
        let mut out = String::from("[");
        let mut i = 0;
        loop {
            let item = {
                let v = self.0.borrow();
                if i >= v.len() {
                    break;
                }
                v[i].repr()
            };
            if i > 0 {
                out.push_str(", ");
            }
            out.push_str(&item);
            i += 1;
        }
        out.push(']');
        repr_leave(id);
        out
    }
}

impl<T: PyEq + Clone> PyEq for List<T> {
    fn py_eq(&self, o: &Self) -> bool {
        if self.len() != o.len() {
            return false;
        }
        let mut i = 0;
        loop {
            let a = self.0.borrow().get(i).cloned();
            let b = o.0.borrow().get(i).cloned();
            match (a, b) {
                (Some(a), Some(b)) => {
                    if !a.py_eq_item(&b) {
                        return false;
                    }
                }
                (None, None) => return true,
                _ => return false,
            }
            i += 1;
        }
    }
    fn py_eq_item(&self, o: &Self) -> bool {
        Rc::ptr_eq(&self.0, &o.0) || self.py_eq(o)
    }
}

impl<T: PyOrd + Clone> PyOrd for List<T> {
    fn py_lt(&self, o: &Self) -> bool {
        let (a, b) = (self.snapshot(), o.snapshot());
        for (x, y) in a.iter().zip(b.iter()) {
            if !x.py_eq_item(y) {
                return x.py_lt(y);
            }
        }
        a.len() < b.len()
    }
    fn py_le(&self, o: &Self) -> bool {
        let (a, b) = (self.snapshot(), o.snapshot());
        for (x, y) in a.iter().zip(b.iter()) {
            if !x.py_eq_item(y) {
                return x.py_le(y);
            }
        }
        a.len() <= b.len()
    }
    fn has_nan(&self) -> bool {
        self.0.borrow().iter().any(PyOrd::has_nan)
    }
}

impl<T> Truth for List<T> {
    fn truth(&self) -> bool {
        !self.0.borrow().is_empty()
    }
}

//@ section dict requires core
use std::collections::HashMap;
use std::hash::Hash;

pub struct DictData<K, V> {
    entries: Vec<Option<(K, V)>>,
    index: HashMap<K, usize>,
    version: u64,
}

/// A Python dict: shared, mutable, and iterated in insertion order.
pub struct Dict<K, V>(pub Rc<RefCell<DictData<K, V>>>);

impl<K, V> Clone for Dict<K, V> {
    fn clone(&self) -> Self {
        Dict(self.0.clone())
    }
}

impl<K: Clone + Eq + Hash + Repr, V: Clone> Dict<K, V> {
    pub fn new(items: Vec<(K, V)>) -> Self {
        let d = Dict(Rc::new(RefCell::new(DictData { entries: Vec::new(), index: HashMap::new(), version: 0 })));
        for (k, v) in items {
            d.set(k, v);
        }
        d
    }

    pub fn len(&self) -> i64 {
        self.0.borrow().index.len() as i64
    }

    pub fn contains(&self, k: &K) -> bool {
        self.0.borrow().index.contains_key(k)
    }

    pub fn get(&self, k: &K) -> V {
        let d = self.0.borrow();
        match d.index.get(k) {
            Some(&i) => d.entries[i].as_ref().unwrap().1.clone(),
            None => raise("KeyError", &k.repr()),
        }
    }

    /// `d.get(k, default)`.
    pub fn get_or(&self, k: &K, default: V) -> V {
        let d = self.0.borrow();
        match d.index.get(k) {
            Some(&i) => d.entries[i].as_ref().unwrap().1.clone(),
            None => default,
        }
    }

    pub fn set(&self, k: K, v: V) {
        let mut d = self.0.borrow_mut();
        if let Some(&i) = d.index.get(&k) {
            d.entries[i].as_mut().unwrap().1 = v;
            return;
        }
        if d.entries.len() >= 2 * d.index.len() + 8 {
            let live: Vec<(K, V)> = std::mem::take(&mut d.entries).into_iter().flatten().collect();
            d.index.clear();
            for (i, (key, _)) in live.iter().enumerate() {
                d.index.insert(key.clone(), i);
            }
            d.entries = live.into_iter().map(Some).collect();
        }
        let i = d.entries.len();
        d.entries.push(Some((k.clone(), v)));
        d.index.insert(k, i);
        d.version += 1;
    }

    /// `del d[k]`.
    pub fn del(&self, k: &K) {
        let mut d = self.0.borrow_mut();
        match d.index.remove(k) {
            Some(i) => {
                d.entries[i] = None;
                d.version += 1;
            }
            None => raise("KeyError", &k.repr()),
        }
    }

    pub fn pop(&self, k: &K) -> V {
        let v = self.get(k);
        self.del(k);
        v
    }

    pub fn pop_or(&self, k: &K, default: V) -> V {
        if self.contains(k) { self.pop(k) } else { default }
    }

    pub fn setdefault(&self, k: K, default: V) -> V {
        if self.contains(&k) {
            self.get(&k)
        } else {
            self.set(k, default.clone());
            default
        }
    }

    pub fn clear(&self) {
        let mut d = self.0.borrow_mut();
        let old = std::mem::take(&mut d.entries);
        d.index.clear();
        d.version += 1;
        drop(d);
        drop(old);
    }

    pub fn copy(&self) -> Self {
        Dict::new(self.items_vec())
    }

    pub fn update(&self, other: &Dict<K, V>) {
        for (k, v) in other.items_vec() {
            self.set(k, v);
        }
    }

    pub fn items_vec(&self) -> Vec<(K, V)> {
        self.0.borrow().entries.iter().flatten().cloned().collect()
    }

    pub fn keys_vec(&self) -> Vec<K> {
        self.0.borrow().entries.iter().flatten().map(|e| e.0.clone()).collect()
    }

    pub fn values_vec(&self) -> Vec<V> {
        self.0.borrow().entries.iter().flatten().map(|e| e.1.clone()).collect()
    }

    fn iter_entries(&self) -> DictIter<K, V> {
        let d = self.0.borrow();
        DictIter { dict: self.clone(), pos: 0, len: d.index.len(), version: d.version }
    }

    pub fn keys(&self) -> impl Iterator<Item = K> + use<K, V> {
        self.iter_entries().map(|e| e.0)
    }

    pub fn values(&self) -> impl Iterator<Item = V> + use<K, V> {
        self.iter_entries().map(|e| e.1)
    }

    pub fn items(&self) -> impl Iterator<Item = (K, V)> + use<K, V> {
        self.iter_entries()
    }
}

/// Iterates a dict like CPython: changing its size during the loop raises
/// RuntimeError. Swapping keys without changing the size is stopped, because
/// CPython's result then depends on its internal table layout.
pub struct DictIter<K, V> {
    dict: Dict<K, V>,
    pos: usize,
    len: usize,
    version: u64,
}

impl<K: Clone, V: Clone> Iterator for DictIter<K, V> {
    type Item = (K, V);
    fn next(&mut self) -> Option<(K, V)> {
        if self.pos == usize::MAX {
            return None;
        }
        let d = self.dict.0.borrow();
        if d.index.len() != self.len {
            self.pos = usize::MAX;
            drop(d);
            raise("RuntimeError", "dictionary changed size during iteration");
        }
        if d.version != self.version {
            drop(d);
            stop("dict keys changed during iteration");
        }
        while self.pos < d.entries.len() {
            let e = &d.entries[self.pos];
            self.pos += 1;
            if let Some((k, v)) = e {
                return Some((k.clone(), v.clone()));
            }
        }
        self.pos = usize::MAX;
        None
    }
}

impl<K: Repr, V: Repr> Repr for Dict<K, V> {
    fn repr(&self) -> String {
        let id = Rc::as_ptr(&self.0) as *const u8 as usize;
        if !repr_enter(id) {
            return "{...}".into();
        }
        let mut parts = Vec::new();
        let mut i = 0;
        loop {
            let part = {
                let d = self.0.borrow();
                if i >= d.entries.len() {
                    break;
                }
                d.entries[i].as_ref().map(|(k, v)| format!("{}: {}", k.repr(), v.repr()))
            };
            if let Some(p) = part {
                parts.push(p);
            }
            i += 1;
        }
        repr_leave(id);
        format!("{{{}}}", parts.join(", "))
    }
}

impl<K: Clone + Eq + Hash + Repr, V: PyEq + Clone> PyEq for Dict<K, V> {
    fn py_eq(&self, o: &Self) -> bool {
        if self.len() != o.len() {
            return false;
        }
        for (k, v) in self.items_vec() {
            let other = {
                let d = o.0.borrow();
                d.index.get(&k).map(|&i| d.entries[i].as_ref().unwrap().1.clone())
            };
            match other {
                Some(w) if v.py_eq_item(&w) => {}
                _ => return false,
            }
        }
        true
    }
    fn py_eq_item(&self, o: &Self) -> bool {
        Rc::ptr_eq(&self.0, &o.0) || self.py_eq(o)
    }
}

impl<K, V> Truth for Dict<K, V> {
    fn truth(&self) -> bool {
        !self.0.borrow().index.is_empty()
    }
}

//@ section set requires core
use std::collections::HashSet;

/// A Python set. Its iteration order is never exposed: CPython's order depends
/// on hashing details, so the translator only allows order-free uses.
pub struct Set<T>(pub Rc<RefCell<HashSet<T>>>);

impl<T> Clone for Set<T> {
    fn clone(&self) -> Self {
        Set(self.0.clone())
    }
}

impl<T: Clone + Eq + std::hash::Hash + Repr> Set<T> {
    pub fn new(items: Vec<T>) -> Self {
        Set(Rc::new(RefCell::new(items.into_iter().collect())))
    }

    pub fn len(&self) -> i64 {
        self.0.borrow().len() as i64
    }

    pub fn contains(&self, x: &T) -> bool {
        self.0.borrow().contains(x)
    }

    pub fn add(&self, x: T) {
        self.0.borrow_mut().insert(x);
    }

    pub fn remove(&self, x: &T) {
        if !self.0.borrow_mut().remove(x) {
            raise("KeyError", &x.repr());
        }
    }

    pub fn discard(&self, x: &T) {
        self.0.borrow_mut().remove(x);
    }

    pub fn clear(&self) {
        self.0.borrow_mut().clear();
    }

    pub fn copy(&self) -> Self {
        Set(Rc::new(RefCell::new(self.0.borrow().clone())))
    }

    pub fn union(&self, o: &Self) -> Self {
        Set(Rc::new(RefCell::new(self.0.borrow().union(&o.0.borrow()).cloned().collect())))
    }

    pub fn intersection(&self, o: &Self) -> Self {
        Set(Rc::new(RefCell::new(self.0.borrow().intersection(&o.0.borrow()).cloned().collect())))
    }

    pub fn difference(&self, o: &Self) -> Self {
        Set(Rc::new(RefCell::new(self.0.borrow().difference(&o.0.borrow()).cloned().collect())))
    }

    pub fn symmetric_difference(&self, o: &Self) -> Self {
        Set(Rc::new(RefCell::new(self.0.borrow().symmetric_difference(&o.0.borrow()).cloned().collect())))
    }

    pub fn issubset(&self, o: &Self) -> bool {
        self.0.borrow().is_subset(&o.0.borrow())
    }

    pub fn issuperset(&self, o: &Self) -> bool {
        self.0.borrow().is_superset(&o.0.borrow())
    }

    pub fn update(&self, items: Vec<T>) {
        self.0.borrow_mut().extend(items);
    }

    /// The items in no particular order, for order-free uses only (sorted,
    /// len, min, max, sum of ints, any, all).
    pub fn unordered(&self) -> Vec<T> {
        self.0.borrow().iter().cloned().collect()
    }
}

impl<T: Eq + std::hash::Hash> PyEq for Set<T> {
    fn py_eq(&self, o: &Self) -> bool {
        *self.0.borrow() == *o.0.borrow()
    }
    fn py_eq_item(&self, o: &Self) -> bool {
        Rc::ptr_eq(&self.0, &o.0) || self.py_eq(o)
    }
}

impl<T> Truth for Set<T> {
    fn truth(&self) -> bool {
        !self.0.borrow().is_empty()
    }
}

//@ section strmethods requires core list
pub fn is_space(c: char) -> bool {
    if c.is_ascii() { matches!(c, ' ' | '\t'..='\r' | '\x1c'..='\x1f') } else { uni::space(c) }
}

/// `s.split()`: split on runs of whitespace.
pub fn split_ws(s: &str, maxsplit: i64) -> List<String> {
    let mut out = Vec::new();
    let chars: Vec<char> = s.chars().collect();
    let mut i = 0;
    let n = chars.len();
    let mut splits = 0;
    while i < n {
        while i < n && is_space(chars[i]) {
            i += 1;
        }
        if i == n {
            break;
        }
        if maxsplit >= 0 && splits >= maxsplit {
            let mut end = n;
            while end > i && is_space(chars[end - 1]) {
                end -= 1;
            }
            out.push(chars[i..end].iter().collect());
            break;
        }
        let start = i;
        while i < n && !is_space(chars[i]) {
            i += 1;
        }
        out.push(chars[start..i].iter().collect());
        splits += 1;
    }
    List::new(out)
}

/// `s.split(sep)`.
pub fn split(s: &str, sep: &str, maxsplit: i64) -> List<String> {
    if sep.is_empty() {
        raise("ValueError", "empty separator");
    }
    if maxsplit < 0 {
        List::new(s.split(sep).map(String::from).collect())
    } else {
        List::new(s.splitn(maxsplit as usize + 1, sep).map(String::from).collect())
    }
}

pub fn strip(s: &str) -> String {
    s.trim_matches(is_space).to_string()
}

pub fn lstrip(s: &str) -> String {
    s.trim_start_matches(is_space).to_string()
}

pub fn rstrip(s: &str) -> String {
    s.trim_end_matches(is_space).to_string()
}

pub fn strip_chars(s: &str, chars: &str) -> String {
    s.trim_matches(|c| chars.contains(c)).to_string()
}

pub fn lstrip_chars(s: &str, chars: &str) -> String {
    s.trim_start_matches(|c| chars.contains(c)).to_string()
}

pub fn rstrip_chars(s: &str, chars: &str) -> String {
    s.trim_end_matches(|c| chars.contains(c)).to_string()
}

/// `s.find(sub)`: the index in code points, or -1.
pub fn find(s: &str, sub: &str) -> i64 {
    match s.find(sub) {
        Some(b) => str_len(&s[..b]),
        None => -1,
    }
}

pub fn rfind(s: &str, sub: &str) -> i64 {
    match s.rfind(sub) {
        Some(b) => str_len(&s[..b]),
        None => -1,
    }
}

/// `s.index(sub)`.
pub fn str_find_index(s: &str, sub: &str) -> i64 {
    match s.find(sub) {
        Some(b) => str_len(&s[..b]),
        None => raise("ValueError", "substring not found"),
    }
}

pub fn count(s: &str, sub: &str) -> i64 {
    s.matches(sub).count() as i64
}

pub fn replace(s: &str, old: &str, new: &str, count: i64) -> String {
    if count < 0 { s.replace(old, new) } else { s.replacen(old, new, count as usize) }
}

pub fn join(sep: &str, items: Vec<String>) -> String {
    items.join(sep)
}

fn pad(s: &str, width: i64, fill: char, align: char) -> String {
    let len = str_len(s);
    if width <= len {
        return s.to_string();
    }
    let marg = width - len;
    let left = match align {
        '<' => 0,
        '>' => marg,
        _ => marg / 2 + (marg & width & 1),
    };
    let f = fill.to_string();
    format!("{}{}{}", f.repeat(left as usize), s, f.repeat((marg - left) as usize))
}

pub fn ljust(s: &str, width: i64, fill: &str) -> String {
    pad(s, width, fill_char(fill, "ljust"), '<')
}

pub fn rjust(s: &str, width: i64, fill: &str) -> String {
    pad(s, width, fill_char(fill, "rjust"), '>')
}

pub fn center(s: &str, width: i64, fill: &str) -> String {
    pad(s, width, fill_char(fill, "center"), '^')
}

fn fill_char(fill: &str, method: &str) -> char {
    let mut it = fill.chars();
    match (it.next(), it.next()) {
        (Some(c), None) => c,
        _ => raise("TypeError", &format!("{method}() argument 2 must be a unicode character, not str")),
    }
}

pub fn zfill(s: &str, width: i64) -> String {
    let len = str_len(s);
    if len >= width {
        return s.to_string();
    }
    let fill = (width - len) as usize;
    let (sign, rest) = match s.chars().next() {
        Some(c @ ('+' | '-')) => (c.to_string(), &s[1..]),
        _ => (String::new(), s),
    };
    format!("{}{}{}", sign, "0".repeat(fill), rest)
}

fn all_chars(s: &str, pred: impl Fn(char) -> bool) -> bool {
    !s.is_empty() && s.chars().all(pred)
}

pub fn isspace(s: &str) -> bool {
    all_chars(s, is_space)
}

pub fn isdigit(s: &str) -> bool {
    all_chars(s, |c| if c.is_ascii() { c.is_ascii_digit() } else { uni::digit(c) })
}

pub fn isdecimal(s: &str) -> bool {
    all_chars(s, |c| if c.is_ascii() { c.is_ascii_digit() } else { uni::decimal(c) })
}

pub fn isnumeric(s: &str) -> bool {
    all_chars(s, |c| if c.is_ascii() { c.is_ascii_digit() } else { uni::numeric(c) })
}

pub fn isalpha(s: &str) -> bool {
    all_chars(s, |c| if c.is_ascii() { c.is_ascii_alphabetic() } else { uni::alpha(c) })
}

pub fn isalnum(s: &str) -> bool {
    all_chars(s, |c| {
        if c.is_ascii() {
            c.is_ascii_alphanumeric()
        } else {
            uni::alpha(c) || uni::decimal(c) || uni::digit(c) || uni::numeric(c)
        }
    })
}

fn char_is_upper(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_uppercase() } else { uni::upper(c) }
}

fn char_is_lower(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_lowercase() } else { uni::lower(c) }
}

fn char_is_title(c: char) -> bool {
    !c.is_ascii() && uni::title(c)
}

/// `s.isupper()`: no lowercase or titlecase letters and at least one cased.
pub fn isupper(s: &str) -> bool {
    let mut cased = false;
    for c in s.chars() {
        if char_is_lower(c) || char_is_title(c) {
            return false;
        }
        if char_is_upper(c) {
            cased = true;
        }
    }
    cased
}

pub fn islower(s: &str) -> bool {
    let mut cased = false;
    for c in s.chars() {
        if char_is_upper(c) || char_is_title(c) {
            return false;
        }
        if char_is_lower(c) {
            cased = true;
        }
    }
    cased
}

pub fn upper(s: &str) -> String {
    if s.is_ascii() {
        return s.to_ascii_uppercase();
    }
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if c.is_ascii() {
            out.push(c.to_ascii_uppercase());
            continue;
        }
        match uni::to_upper(c) {
            Some(m) => out.push_str(m),
            None => out.push(c),
        }
    }
    out
}

/// `s.lower()`, with CPython's final-sigma rule.
pub fn lower(s: &str) -> String {
    if s.is_ascii() {
        return s.to_ascii_lowercase();
    }
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    for (i, &c) in chars.iter().enumerate() {
        if c == '\u{3a3}' {
            out.push(if final_sigma(&chars, i) { '\u{3c2}' } else { '\u{3c3}' });
            continue;
        }
        if c.is_ascii() {
            out.push(c.to_ascii_lowercase());
            continue;
        }
        match uni::to_lower(c) {
            Some(m) => out.push_str(m),
            None => out.push(c),
        }
    }
    out
}

fn final_sigma(chars: &[char], i: usize) -> bool {
    let mut j = i;
    let mut before = false;
    while j > 0 {
        j -= 1;
        let c = chars[j];
        if !uni::case_ignorable(c) {
            before = uni::cased(c);
            break;
        }
    }
    if !before {
        return false;
    }
    let mut after = false;
    for &c in &chars[i + 1..] {
        if !uni::case_ignorable(c) {
            after = uni::cased(c);
            break;
        }
    }
    !after
}

//@ section parse requires core strmethods
/// CPython turns Unicode decimal digits into ASCII and Unicode spaces into
/// ' ' before parsing a number; other non-ASCII characters make it invalid.
fn number_text(s: &str) -> Option<String> {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if c.is_ascii() {
            out.push(c);
        } else if is_space(c) {
            out.push(' ');
        } else if let Some(d) = uni::decimal_value(c) {
            out.push((b'0' + d) as char);
        } else {
            return None;
        }
    }
    Some(out)
}

fn strip_py_space(s: &str) -> &str {
    s.trim_matches(|c: char| matches!(c, ' ' | '\t'..='\r' | '\x1c'..='\x1f'))
}

/// Digits with single underscores between them, as int() and float() allow.
fn digits_with_underscores(s: &str) -> Option<String> {
    if s.is_empty() || s.starts_with('_') || s.ends_with('_') || s.contains("__") {
        return None;
    }
    if !s.chars().all(|c| c.is_ascii_digit() || c == '_') {
        return None;
    }
    Some(s.replace('_', ""))
}

/// `int(s)`.
pub fn parse_int(s: &str) -> i64 {
    let bad = || -> ! { raise("ValueError", &format!("invalid literal for int() with base 10: {}", str_repr(s))) };
    let Some(text) = number_text(s) else { bad() };
    let t = strip_py_space(&text);
    let (negative, digits) = match t.as_bytes().first() {
        Some(b'-') => (true, &t[1..]),
        Some(b'+') => (false, &t[1..]),
        _ => (false, t),
    };
    let Some(digits) = digits_with_underscores(digits) else { bad() };
    let mut value: i128 = 0;
    for b in digits.bytes() {
        value = value * 10 + (b - b'0') as i128;
        if value > 1i128 << 64 {
            overflow();
        }
    }
    let value = if negative { -value } else { value };
    if value > i64::MAX as i128 || value < i64::MIN as i128 {
        overflow();
    }
    value as i64
}

/// `float(s)`.
pub fn parse_float(s: &str) -> f64 {
    let bad = || -> ! { raise("ValueError", &format!("could not convert string to float: {}", str_repr(s))) };
    let Some(text) = number_text(s) else { bad() };
    let t = strip_py_space(&text);
    let (negative, body) = match t.as_bytes().first() {
        Some(b'-') => (true, &t[1..]),
        Some(b'+') => (false, &t[1..]),
        _ => (false, t),
    };
    let sign = if negative { -1.0 } else { 1.0 };
    let lower = body.to_ascii_lowercase();
    if lower == "inf" || lower == "infinity" {
        return sign * f64::INFINITY;
    }
    if lower == "nan" {
        return f64::NAN.copysign(sign);
    }
    let (mantissa, exponent) = match lower.find('e') {
        Some(i) => (&lower[..i], Some(&lower[i + 1..])),
        None => (lower.as_str(), None),
    };
    let (int_part, frac_part) = match mantissa.find('.') {
        Some(i) => (&mantissa[..i], Some(&mantissa[i + 1..])),
        None => (mantissa, None),
    };
    let clean = |p: &str| if p.is_empty() { Some(String::new()) } else { digits_with_underscores(p) };
    let Some(ip) = clean(int_part) else { bad() };
    let fp = match frac_part {
        Some(f) => match clean(f) {
            Some(f) => f,
            None => bad(),
        },
        None => String::new(),
    };
    if ip.is_empty() && fp.is_empty() {
        bad();
    }
    let mut normal = format!("{ip}.{fp}");
    if normal.starts_with('.') {
        normal.insert(0, '0');
    }
    if let Some(e) = exponent {
        let (esign, edigits) = match e.as_bytes().first() {
            Some(b'-') => ("-", &e[1..]),
            Some(b'+') => ("", &e[1..]),
            _ => ("", e),
        };
        let Some(ed) = digits_with_underscores(edigits) else { bad() };
        normal.push_str(&format!("e{esign}{ed}"));
    }
    match normal.parse::<f64>() {
        Ok(v) => sign * v,
        Err(_) => bad(),
    }
}

//@ section input requires core
/// `input(prompt)`.
pub fn input(prompt: &str) -> String {
    write(prompt);
    flush();
    let mut bytes = Vec::new();
    let stdin = std::io::stdin();
    let mut lock = stdin.lock();
    let mut buf = [0u8; 1];
    loop {
        match std::io::Read::read(&mut lock, &mut buf) {
            Ok(0) => {
                if bytes.is_empty() {
                    raise("EOFError", "EOF when reading a line");
                }
                break;
            }
            Ok(_) => {
                if buf[0] == b'\n' {
                    break;
                }
                bytes.push(buf[0]);
            }
            Err(_) => stop("cannot read standard input"),
        }
    }
    // Python reads stdin in universal-newline mode on Windows only.
    #[cfg(windows)]
    if bytes.last() == Some(&b'\r') {
        bytes.pop();
    }
    match String::from_utf8(bytes) {
        Ok(s) => s,
        Err(_) => stop("standard input is not valid UTF-8"),
    }
}

//@ section format requires core strmethods
/// A parsed format spec, such as the `>10.2f` in `f"{x:>10.2f}"`.
pub struct Spec {
    pub fill: char,
    pub align: char,
    pub sign: char,
    pub width: usize,
    pub grouping: char,
    pub precision: Option<usize>,
    pub kind: char,
}

fn group(digits: &str, sep: char, every: usize) -> String {
    let n = digits.len();
    let mut out = String::new();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (n - i) % every == 0 {
            out.push(sep);
        }
        out.push(c);
    }
    out
}

/// Sign, then padding, then the number, as CPython lays out a number.
fn layout_number(spec: &Spec, negative: bool, body: &str) -> String {
    let sign = if negative {
        "-"
    } else {
        match spec.sign {
            '+' => "+",
            ' ' => " ",
            _ => "",
        }
    };
    let len = sign.chars().count() + body.chars().count();
    let padding = spec.width.saturating_sub(len);
    let fill = spec.fill.to_string();
    match spec.align {
        '<' => format!("{sign}{body}{}", fill.repeat(padding)),
        '^' => {
            let left = padding / 2;
            format!("{}{sign}{body}{}", fill.repeat(left), fill.repeat(padding - left))
        }
        '=' => format!("{sign}{}{body}", fill.repeat(padding)),
        _ => format!("{}{sign}{body}", fill.repeat(padding)),
    }
}

/// The '0' option with grouping pads with zeros that are grouped too.
fn zero_grouped(spec: &Spec, negative: bool, int_digits: &str, rest: &str, every: usize) -> String {
    let sign_len = if negative || spec.sign == '+' || spec.sign == ' ' { 1 } else { 0 };
    let mut digits = int_digits.to_string();
    loop {
        let grouped = group(&digits, spec.grouping, every);
        if sign_len + grouped.chars().count() + rest.chars().count() >= spec.width {
            return layout_number(spec, negative, &format!("{grouped}{rest}"));
        }
        digits.insert(0, '0');
    }
}

fn format_digits(spec: &Spec, negative: bool, int_digits: &str, rest: &str, every: usize) -> String {
    if spec.grouping != '\0' && spec.fill == '0' && spec.align == '=' {
        return zero_grouped(spec, negative, int_digits, rest, every);
    }
    let int_part = if spec.grouping != '\0' { group(int_digits, spec.grouping, every) } else { int_digits.to_string() };
    layout_number(spec, negative, &format!("{int_part}{rest}"))
}

pub fn format_int(x: i64, spec: &Spec) -> String {
    match spec.kind {
        'f' | 'F' | '%' => return format_float(x as f64, spec),
        _ => {}
    }
    let mag = x.unsigned_abs();
    let (digits, every) = match spec.kind {
        'x' => (format!("{mag:x}"), 4),
        'X' => (format!("{mag:X}"), 4),
        'o' => (format!("{mag:o}"), 4),
        'b' => (format!("{mag:b}"), 4),
        _ => (mag.to_string(), 3),
    };
    format_digits(spec, x < 0, &digits, "", every)
}

/// Fixed-point digits of |x| with `prec` digits after the point, rounded half
/// to even on the exact binary value, like CPython.
fn fixed(x: f64, prec: usize) -> (String, String) {
    let (digits, decpt) = exact_digits(x);
    let (r, decpt) = round_digits(&digits, decpt, prec as i32);
    let digit_at = |k: i64| -> char {
        if k >= 0 && (k as usize) < r.len() { (b'0' + r[k as usize]) as char } else { '0' }
    };
    let int_part: String = if decpt <= 0 { "0".into() } else { (0..decpt as i64).map(digit_at).collect() };
    let frac: String = (0..prec as i64).map(|k| digit_at(decpt as i64 + k)).collect();
    (int_part, frac)
}

pub fn format_float(x: f64, spec: &Spec) -> String {
    let negative = x.is_sign_negative() && !x.is_nan();
    let upper = spec.kind == 'F';
    if !x.is_finite() {
        let mut body = if x.is_nan() { "nan" } else { "inf" }.to_string();
        if spec.kind == '%' {
            body.push('%');
        }
        if upper {
            body = body.to_uppercase();
        }
        return layout_number(spec, negative, &body);
    }
    match spec.kind {
        'f' | 'F' | '%' => {
            let prec = spec.precision.unwrap_or(6);
            let v = if spec.kind == '%' { x * 100.0 } else { x };
            let negative = v.is_sign_negative();
            let (int_part, frac) = fixed(v, prec);
            let mut rest = if prec > 0 { format!(".{frac}") } else { String::new() };
            if spec.kind == '%' {
                rest.push('%');
            }
            format_digits(spec, negative, &int_part, &rest, 3)
        }
        _ => {
            // No type: the same digits as repr().
            let r = float_repr(x.abs());
            let (int_part, rest) = match r.find(['.', 'e']) {
                Some(i) => (&r[..i], &r[i..]),
                None => (r.as_str(), ""),
            };
            format_digits(spec, negative, int_part, rest, 3)
        }
    }
}

pub fn format_str(s: &str, spec: &Spec) -> String {
    let s: String = match spec.precision {
        Some(p) => s.chars().take(p).collect(),
        None => s.to_string(),
    };
    let len = str_len(&s) as usize;
    if spec.width <= len {
        return s;
    }
    let padding = spec.width - len;
    let fill = spec.fill.to_string();
    match spec.align {
        '>' => format!("{}{s}", fill.repeat(padding)),
        '^' => {
            let left = padding / 2;
            format!("{}{s}{}", fill.repeat(left), fill.repeat(padding - left))
        }
        _ => format!("{s}{}", fill.repeat(padding)),
    }
}
