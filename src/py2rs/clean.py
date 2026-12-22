"""Translate into Rust that reads like Rust a person would write.

translator.py checks the whole program and translates it onto an exact
runtime (`mod py`). This module writes the same program again in plain Rust:
i64, f64, String, Vec, HashMap, structs, `println!` and `for i in 0..n`. Where
plain Rust would give a different answer than Python (`-7 // 2`, printing
1.0, a float sum, ...) it calls a small helper from clean_helpers.py, which
is copied into the output with a comment saying why it is there.

A program that needs something with no plain Rust form that behaves the same
(iterating a dict in insertion order, two variables sharing one list, ...)
raises NotClean with the reason; the caller then uses the exact runtime.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass, field

from . import clean_helpers
from .errors import Unsupported
from .pytypes import BOOL, FLOAT, INT, NONE, STR, ClassT, DictT, IterT, ListT, SetT, TupleT, Type, has_float
from .scan import COMPREHENSIONS, target_names
from .translator import CMP_OPS, ClassInfo, Sig, Translator, parse_spec

ATOM, UNARY, CAST, MUL, ADD, SHIFT, BAND, BXOR, BOR, CMP, AND, OR, RANGE, LOW = (
    100, 90, 85, 80, 70, 60, 55, 50, 45, 40, 30, 25, 20, 5)

LIST_MUTATORS = {"append", "extend", "insert", "pop", "remove", "sort", "reverse", "clear"}
DICT_MUTATORS = {"pop", "clear", "update", "setdefault", "popitem"}
SET_MUTATORS = {"add", "discard", "remove", "clear", "update", "pop"}

HELPERS_MARK = "\n// Helpers: the places where Python and Rust behave differently.\n"

HEADER = [
    "// Translated from Python by py2rs.",
    "// Build with overflow checks, so that an i64 overflow stops the program",
    "// (Python's ints never overflow):  rustc -C overflow-checks=on main.rs",
]


class NotClean(Exception):
    """This program has no plain Rust form that behaves exactly the same."""

    def __init__(self, node: ast.AST | None, reason: str):
        super().__init__(reason)
        self.reason = reason
        self.line = getattr(node, "lineno", 0) or 0


@dataclass
class Translation:
    rust: str
    clean: bool  # plain Rust (True) or the exact runtime (False)
    reason: str = ""  # why the runtime was needed
    line: int = 0
    # for plain Rust: the Python line each Rust line came from (0 for none), by Rust line - 1
    origins: list[int] = field(default_factory=list)


# Emitted lines carry the Python line they came from as a tag at the end,
# which program() strips into Translation.origins.
TAG_OPEN, TAG_CLOSE = "\ue000", "\ue001"


def tag(line: str, lineno: int | None) -> str:
    return f"{line}{TAG_OPEN}{lineno}{TAG_CLOSE}" if lineno else line


def untag(text: str) -> tuple[str, list[int]]:
    lines, origins = [], []
    for ln in text.split("\n"):
        k = ln.rfind(TAG_OPEN)
        if k >= 0 and ln.endswith(TAG_CLOSE):
            origins.append(int(ln[k + 1:-1]))
            ln = ln[:k]
        else:
            origins.append(0)
        lines.append(ln)
    return "\n".join(lines), origins


def translate_clean(source: str, filename: str = "<input>") -> Translation:
    """Plain Rust when possible, else the exact runtime translation and the
    reason. Raises Unsupported (or SyntaxError) for what py2rs refuses."""
    tree = ast.parse(source, filename)
    base = Translator(source, filename)
    try:
        exact = base.translate(tree)
    except RecursionError:
        raise Unsupported(None, "the program is nested too deeply") from None
    try:
        rust, origins = untag(Clean(base, tree).program())
    except NotClean as e:
        return Translation(exact, False, e.reason, e.line)
    except RecursionError:
        return Translation(exact, False, "the program is nested too deeply")
    return Translation(rust, True, origins=origins)


# ---------------------------------------------------------------- data


@dataclass
class C:
    """A Rust expression for a Python expression."""

    code: str
    type: Type
    kind: str = "val"  # val | place | ref | mutref | str | char | usize
    prec: int = ATOM
    lit: bool = False  # a numeric literal
    amb: bool = False  # an int whose Rust type only literals decide (Rust would pick i32)
    nonneg: bool = False  # an int known to be >= 0
    pure: bool = True  # no calls that could print, read input or change state
    cast: bool = False  # ends in `as T` (needs parentheses before `<`)


@dataclass
class Var:
    rust: str
    type: Type
    kind: str  # place | ref | mutref | str | char | usize
    nonneg: bool = False


@dataclass
class Ref:
    """One use of a local name."""

    node: ast.AST
    ctx: str  # load | store | aug | loop | del
    path: tuple  # ((block id, index), ...) from the function body down
    stmt: ast.stmt


@dataclass
class Fn:
    key: tuple
    sig: Sig | None
    cls: ClassInfo | None
    body: list[ast.stmt]
    vars: dict[str, Var] = field(default_factory=dict)
    refs: dict[str, list[Ref]] = field(default_factory=dict)
    blocks: dict[int, list] = field(default_factory=dict)
    inline: dict[int, list[str]] = field(default_factory=dict)  # id(stmt) -> names declared there
    before: dict[tuple, list[str]] = field(default_factory=dict)  # (block id, index) -> names
    declared: dict[str, tuple] = field(default_factory=dict)  # name -> (block id, index)
    loop_vars: set[str] = field(default_factory=set)
    mutated: set[str] = field(default_factory=set)
    muts: set[str] = field(default_factory=set)  # names that need `mut`
    loops: list = field(default_factory=list)  # (iter root, by &mut) of enclosing for loops


def rust_type(t: Type) -> str:
    if t == INT:
        return "i64"
    if t == FLOAT:
        return "f64"
    if t == BOOL:
        return "bool"
    if t == STR:
        return "String"
    if isinstance(t, ListT):
        return f"Vec<{rust_type(t.item)}>"
    if isinstance(t, DictT):
        return f"HashMap<{rust_type(t.key)}, {rust_type(t.value)}>"
    if isinstance(t, SetT):
        return f"HashSet<{rust_type(t.item)}>"
    if isinstance(t, TupleT):
        if len(t.items) == 1:
            return f"({rust_type(t.items[0])},)"
        return "(" + ", ".join(rust_type(x) for x in t.items) + ")"
    if isinstance(t, ClassT):
        return t.rust_name
    raise NotClean(None, f"values of type {t} have no plain Rust form here")


def is_container(t: Type) -> bool:
    return isinstance(t, (ListT, DictT, SetT, ClassT))


def shares(t: Type) -> bool:
    """Values Python shares between variables (Rust copies or moves them)."""
    if is_container(t):
        return True
    if isinstance(t, TupleT):
        return any(shares(x) for x in t.items)
    return False


def all_int(t: Type) -> bool:
    """Types whose Rust Debug output ({:?}) is exactly Python's repr."""
    if t == INT:
        return True
    if isinstance(t, (ListT,)):
        return all_int(t.item)
    if isinstance(t, TupleT):
        return all(all_int(x) for x in t.items)
    return False


def par(c: C, level: int) -> str:
    return c.code if c.prec >= level else f"({c.code})"


def root(node: ast.AST) -> str | None:
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def const_int(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
            and type(node.operand.value) is int:
        return -node.operand.value
    return None


def const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def rust_str(s: str) -> str:
    out = ['"']
    for c in s:
        o = ord(c)
        if c == '"':
            out.append('\\"')
        elif c == "\\":
            out.append("\\\\")
        elif c == "\n":
            out.append("\\n")
        elif c == "\t":
            out.append("\\t")
        elif c == "\r":
            out.append("\\r")
        elif o < 0x20 or o == 0x7F or (o >= 0x80 and not c.isprintable()):
            out.append(f"\\u{{{o:x}}}")
        else:
            out.append(c)
    out.append('"')
    return "".join(out)


def fmt_text(s: str) -> str:
    """Python text inside a Rust format string."""
    return rust_str(s)[1:-1].replace("{", "{{").replace("}", "}}")


def float_lit(v: float) -> str:
    if v != v:
        return "f64::NAN"
    if v == float("inf"):
        return "f64::INFINITY"
    if v == float("-inf"):
        return "f64::NEG_INFINITY"
    r = repr(v)
    if "e" not in r and "." not in r:
        r += ".0"
    return r


def is_ident(code: str) -> bool:
    return code.isidentifier() and not code.startswith("r#")


# ---------------------------------------------------------------- scope analysis


def own_exprs(s: ast.stmt):
    """The expressions that belong to a statement itself (not its body),
    with the context of the names in them."""
    if isinstance(s, ast.Expr):
        yield s.value, "load"
    elif isinstance(s, ast.Assign):
        yield s.value, "load"
        for t in s.targets:
            yield t, "store"
    elif isinstance(s, ast.AnnAssign):
        if s.value is not None:
            yield s.value, "load"
            yield s.target, "store"
    elif isinstance(s, ast.AugAssign):
        yield s.value, "load"
        yield s.target, "aug"
    elif isinstance(s, ast.For):
        yield s.iter, "load"
        yield s.target, "loop"
    elif isinstance(s, (ast.While, ast.If)):
        yield s.test, "load"
    elif isinstance(s, ast.Return):
        if s.value is not None:
            yield s.value, "load"
    elif isinstance(s, ast.Assert):
        yield s.test, "load"
        if s.msg is not None:
            yield s.msg, "load"
    elif isinstance(s, ast.Raise):
        if s.exc is not None:
            yield s.exc, "load"
    elif isinstance(s, ast.Delete):
        for t in s.targets:
            yield t, "del"


def child_blocks(s: ast.stmt) -> list[list[ast.stmt]]:
    if isinstance(s, (ast.If, ast.While, ast.For)):
        return [s.body, s.orelse]
    return []


def names_in(node: ast.AST, ctx: str, bound: frozenset = frozenset()):
    """(Name node, context) for every local name used in an expression; names
    bound by comprehensions and lambdas inside it are left out."""
    if isinstance(node, ast.Name):
        if node.id not in bound:
            yield node, ctx
        return
    if ctx in ("store", "loop", "del", "aug") and isinstance(node, (ast.Subscript, ast.Attribute)):
        # `a[i] = v` reads a and i
        yield from names_in(node.value, "load", bound)
        if isinstance(node, ast.Subscript):
            yield from names_in(node.slice, "load", bound)
        return
    if isinstance(node, (ast.Tuple, ast.List)) and ctx != "load":
        for e in node.elts:
            yield from names_in(e, ctx, bound)
        return
    if isinstance(node, COMPREHENSIONS):
        inner = bound
        for i, g in enumerate(node.generators):
            yield from names_in(g.iter, "load", bound if i == 0 else inner)
            inner = inner | set(target_names(g.target))
            for cond in g.ifs:
                yield from names_in(cond, "load", inner)
        for part in ("elt", "key", "value"):
            if hasattr(node, part):
                yield from names_in(getattr(node, part), "load", inner)
        return
    if isinstance(node, ast.Lambda):
        yield from names_in(node.body, "load", bound | {a.arg for a in node.args.args})
        return
    for child in ast.iter_child_nodes(node):
        yield from names_in(child, "load", bound)


class Clean:
    def __init__(self, base: Translator, tree: ast.Module):
        self.b = base
        self.types = base.types
        self.tree = tree
        self.helpers: set[str] = set()
        self.uses: set[str] = set()
        self.lines: list[str] = []
        self.ind = 0
        self.fn: Fn | None = None
        self.mut_params: dict[tuple, set[str]] = defaultdict(set)
        self.mut_self: set[tuple] = set()
        self.recursive = False
        self.displayed: set[str] = set()  # classes printed with {}
        self.repr_classes: set[str] = set()  # classes that need Repr
        self.eq_classes: set[str] = set()
        self.tmp_n = 0
        self.at: int | None = None  # the Python line being translated
        self.fn_names: dict[str, str] = {}
        # every name the program uses, so a renamed function cannot take one of them
        self.program_names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
            {a.arg for a in ast.walk(tree) if isinstance(a, ast.arg)} | \
            {d.name for d in ast.walk(tree) if isinstance(d, (ast.FunctionDef, ast.ClassDef))}

    def fail(self, node, why: str):
        raise NotClean(node, why)

    def ty(self, node: ast.AST) -> Type:
        t = self.types.get(node)
        if t is None and isinstance(node, ast.Attribute):
            ot = self.types.get(node.value)
            if isinstance(ot, ClassT):
                t = self.b.classes[ot.name].fields.get(node.attr)
        if t is None and isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice):
            ot = self.types.get(node.value)
            if isinstance(ot, ListT):
                t = ot.item
            elif isinstance(ot, DictT):
                t = ot.value
        if t is None:
            self.fail(node, "py2rs could not work out a type here")
        return t

    def emit(self, line: str) -> None:
        self.lines.append(tag("    " * self.ind + line, self.at) if line else "")

    def tmp(self, base: str) -> str:
        self.tmp_n += 1
        return f"{base}{self.tmp_n}" if self.tmp_n > 1 else base

    def need(self, name: str) -> str:
        self.helpers.add(name)
        return name

    # ------------------------------------------------------------ program

    def program(self) -> str:
        body = self.tree.body
        funcs = [s for s in body if isinstance(s, ast.FunctionDef)]
        classes = [s for s in body if isinstance(s, ast.ClassDef)]
        self.all_fns: dict[tuple, tuple[Sig, ClassInfo | None]] = {}
        for f in funcs:
            self.all_fns[("f", f.name)] = (self.b.functions[f.name], None)
        for c in classes:
            info = self.b.classes[c.name]
            for m, sig in info.methods.items():
                self.all_fns[("m", c.name, m)] = (sig, info)
        self.analyse_mutation()
        self.counted = self.depth_counted()
        self.recursive = bool(self.counted)

        main_code = [s for s in body if not isinstance(s, (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom))
                     and not (self.b.const_name(s) in self.b.consts and self.b.is_const_def(s, body))]
        items: list[str] = []
        consts = []
        const_lines = {self.b.const_name(s): s.lineno for s in body if self.b.const_name(s) in self.b.consts}
        for name, (t, code) in self.b.consts.items():
            rt = "&str" if t == STR else rust_type(t)
            consts.append(tag(f"const {self.const_ident(name)}: {rt} = "
                              f"{code.removesuffix('_i64').removesuffix('_f64')};", const_lines.get(name)))
        main_text = self.function_text(("main",), None, None, main_code)
        fn_texts = []
        for f in funcs:
            fn_texts.append(self.function_text(("f", f.name), self.b.functions[f.name], None, f.body))
        class_texts = [self.class_text(self.b.classes[c.name]) for c in classes]

        if consts:
            items.append("\n".join(consts))
        items.extend(class_texts)
        items.extend(fn_texts)
        items.append(main_text)
        helper_code, helper_uses = clean_helpers.resolve(self.helpers)
        self.uses |= helper_uses
        uses = []
        if "HashMap" in self.uses or "HashSet" in self.uses:
            names = sorted(u for u in ("HashMap", "HashSet") if u in self.uses)
            uses.append(f"use std::collections::{names[0]};" if len(names) == 1
                        else "use std::collections::{" + ", ".join(names) + "};")
        if "Cell" in self.uses:
            uses.append("use std::cell::Cell;")
        if "fmt" in self.uses:
            uses.append("use std::fmt;")
        if "io" in self.uses:
            uses.append("use std::io::{self, Write};")
        out = "\n".join(HEADER) + "\n\n"
        if uses:
            out += "\n".join(uses) + "\n\n"
        out += "\n\n".join(i.rstrip() for i in items if i.strip())
        if helper_code:
            out += "\n" + HELPERS_MARK + "\n"
            out += "\n\n".join(helper_code)
        return out.rstrip() + "\n"

    # ------------------------------------------------------------ whole-program analysis

    def fn_nodes(self, key: tuple) -> list[ast.stmt]:
        return self.all_fns[key][0].node.body

    def call_target(self, call: ast.Call) -> tuple | None:
        """The function or method a call runs, if it is user code."""
        f = call.func
        if isinstance(f, ast.Name) and ("f", f.id) in self.all_fns:
            return ("f", f.id)
        if isinstance(f, ast.Name) and f.id in self.b.classes:
            info = self.b.classes[f.id]
            if "__init__" in info.methods:
                return ("m", f.id, "__init__")
            return None
        if isinstance(f, ast.Attribute):
            t = self.types.get(f.value)
            if isinstance(t, ClassT) and ("m", t.name, f.attr) in self.all_fns:
                return ("m", t.name, f.attr)
        return None

    def mutation_roots(self, body: list[ast.stmt], key: tuple) -> set[str]:
        roots: set[str] = set()
        holder = ast.Module(body=body, type_ignores=[])
        loops: list[ast.For] = []
        for n in ast.walk(holder):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                t = self.types.get(n.func.value)
                m = n.func.attr
                if (isinstance(t, ListT) and m in LIST_MUTATORS) or (isinstance(t, DictT) and m in DICT_MUTATORS) \
                        or (isinstance(t, SetT) and m in SET_MUTATORS):
                    roots.add(root(n.func.value))
                if isinstance(t, ClassT) and ("m", t.name, m) in self.mut_self:
                    roots.add(root(n.func.value))
            if isinstance(n, ast.Call):
                target = self.call_target(n)
                if target is not None and target in self.all_fns:
                    sig = self.all_fns[target][0]
                    mp = self.mut_params.get(target, set())
                    for p, a in zip(sig.params, n.args):
                        if p.name in mp:
                            roots.add(root(a))
                    for kw in n.keywords:
                        if kw.arg in mp:
                            roots.add(root(kw.value))
            if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
                targets = n.targets if isinstance(n, (ast.Assign, ast.Delete)) else [n.target]
                for t in targets:
                    for e in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]):
                        if isinstance(e, (ast.Subscript, ast.Attribute)):
                            roots.add(root(e.value))
            if isinstance(n, ast.For):
                loops.append(n)
        changed = True
        while changed:
            changed = False
            for lp in loops:
                names = set(target_names(lp.target))
                if names & roots:
                    r = root(lp.iter)
                    if r is not None and r not in roots:
                        roots.add(r)
                        changed = True
        roots.discard(None)
        return roots

    def analyse_mutation(self) -> None:
        changed = True
        while changed:
            changed = False
            for key, (sig, cls) in self.all_fns.items():
                roots = self.mutation_roots(sig.node.body, key)
                params = {p.name for p in sig.params if is_container(p.type)} & roots
                if params - self.mut_params[key]:
                    self.mut_params[key] |= params
                    changed = True
                if cls is not None and "self" in roots and key not in self.mut_self and key[2] != "__init__":
                    self.mut_self.add(key)
                    changed = True

    def depth_counted(self) -> set[tuple]:
        """The functions that must count Python's call depth (limit 1000):
        those on a call cycle, and those that call into one or are called
        from one. Any other function only ever runs a few calls deep.
        Methods Python calls by itself (__str__, __eq__ ...) count whenever
        anything does, as they can run inside a deep recursion."""
        graph: dict[tuple, set[tuple]] = {}
        for key, (sig, _) in self.all_fns.items():
            graph[key] = {t for n in ast.walk(sig.node) if isinstance(n, ast.Call)
                          for t in [self.call_target(n)] if t is not None}

        def reach(k: tuple) -> set[tuple]:
            seen: set[tuple] = set()
            todo = list(graph.get(k, ()))
            while todo:
                c = todo.pop()
                if c not in seen:
                    seen.add(c)
                    todo.extend(graph.get(c, ()))
            return seen

        reaches = {k: reach(k) for k in graph}
        cycle = {k for k in graph if k in reaches[k]}
        if not cycle:
            return set()
        counted = set(cycle)
        for k in graph:
            if reaches[k] & cycle or any(k in reaches[c] for c in cycle):
                counted.add(k)
        counted |= {k for k in graph if k[0] == "m" and k[2].startswith("__") and k[2] != "__init__"}
        return counted

    # ------------------------------------------------------------ scope

    def scope(self, key: tuple, sig: Sig | None, cls: ClassInfo | None, body: list[ast.stmt]) -> Fn:
        fn = Fn(key, sig, cls, body)
        refs: dict[str, list[Ref]] = defaultdict(list)
        params = {p.name for p in sig.params} if sig else set()
        if cls is not None:
            params.add("self")

        def visit(stmts: list[ast.stmt], path: tuple) -> None:
            fn.blocks[id(stmts)] = stmts
            for i, s in enumerate(stmts):
                p = path + ((id(stmts), i),)
                for e, ctx in own_exprs(s):
                    for node, c in names_in(e, ctx):
                        refs[node.id].append(Ref(node, c, p, s))
                for blk in child_blocks(s):
                    visit(blk, p)

        visit(body, ())
        fn.refs = dict(refs)
        fn.mutated = self.mutation_roots(body, key)
        for name, rs in fn.refs.items():
            if name in params or self.is_global(name):
                continue
            if not any(r.ctx in ("store", "aug", "loop") for r in rs):
                continue  # a builtin, or a name Python would not find
            if any(r.ctx == "loop" for r in rs):
                self.loop_var_check(fn, name, rs)
                continue
            self.place_decl(fn, name, rs)
        return fn

    def const_ident(self, name: str) -> str:
        """Rust spells constants in capitals."""
        upper = name.upper()
        taken = {n.upper() for n in self.b.used_idents if n != name}
        if upper.isidentifier() and upper not in taken and upper not in ("SELF",):
            return upper
        return self.b.ident(name)

    def is_global(self, name: str) -> bool:
        return name in self.b.consts or name in self.b.functions or name in self.b.classes \
            or name in self.b.from_math or name == self.b.math_alias

    def loop_var_check(self, fn: Fn, name: str, rs: list[Ref]) -> None:
        for r in rs:
            ok = False
            for bid, idx in r.path:
                s = fn.blocks[bid][idx]
                if isinstance(s, ast.For) and name in target_names(s.target):
                    if r.stmt is s and r.ctx != "loop" and r.node is not None:
                        # the loop's own iterable mentions the name
                        if any(n is r.node for n in ast.walk(s.iter)):
                            continue
                    ok = True
                    break
            if not ok:
                self.fail(r.node, f"the loop variable `{name}` is also used outside its loop "
                                  "(a Rust loop variable only exists inside the loop)")
        fn.loop_vars.add(name)
        if any(r.ctx in ("store", "aug") for r in rs):
            fn.muts.add(name)

    def place_decl(self, fn: Fn, name: str, rs: list[Ref]) -> None:
        paths = [r.path for r in rs]
        d = 0
        while True:
            idxs = {p[d][1] for p in paths}
            if len(idxs) == 1 and all(len(p) > d + 1 for p in paths) and len({p[d + 1][0] for p in paths}) == 1:
                d += 1
                continue
            break
        bid = paths[0][d][0]
        idx = min(p[d][1] for p in paths)
        stmt = fn.blocks[bid][idx]
        at = [r for r in rs if r.path[d][1] == idx]
        stores = [r for r in rs if r.ctx in ("store", "aug")]
        inline = (len(at) == 1 and len(at[0].path) == d + 1 and at[0].ctx == "store"
                  and isinstance(stmt, (ast.Assign, ast.AnnAssign))
                  and (isinstance(stmt, ast.AnnAssign) or len(stmt.targets) == 1))
        if inline and isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Tuple):
            inline = all(isinstance(e, ast.Name) for e in stmt.targets[0].elts)
        fn.declared[name] = (bid, idx)
        if inline:
            fn.inline.setdefault(id(stmt), []).append(name)
            if len(stores) > 1 or name in fn.mutated:
                fn.muts.add(name)
        else:
            fn.before.setdefault((bid, idx), []).append(name)
            block = fn.blocks[bid]
            if self.max_stores(block[idx:], name) > 1 or name in fn.mutated:
                fn.muts.add(name)

    def max_stores(self, stmts: list[ast.stmt], name: str) -> int:
        total = 0
        for s in stmts:
            if isinstance(s, ast.If):
                total += max(self.max_stores(s.body, name), self.max_stores(s.orelse, name))
            elif isinstance(s, (ast.For, ast.While)):
                inner = self.max_stores(s.body, name) + self.max_stores(s.orelse, name)
                total += 2 if inner else 0
            else:
                for e, ctx in own_exprs(s):
                    for _, c in names_in(e, ctx):
                        if _.id == name and c in ("store", "aug"):
                            total += 1
        return total

    # ------------------------------------------------------------ functions

    def function_text(self, key: tuple, sig: Sig | None, cls: ClassInfo | None, body: list[ast.stmt]) -> str:
        fn = self.scope(key, sig, cls, body)
        saved = (self.lines, self.ind, self.fn)
        self.lines, self.ind, self.fn = [], 1, fn
        params = []
        pre: list[str] = []
        if cls is not None:
            mut_self = key in self.mut_self
            params.append("&mut self" if mut_self else "&self")
            fn.vars["self"] = Var("self", cls.type, "mutref" if mut_self else "ref")
        if sig is not None:
            mp = self.mut_params.get(key, set())
            for p in sig.params:
                rust = self.b.ident(p.name)
                stored = any(r.ctx in ("store", "aug") for r in fn.refs.get(p.name, []))
                t = p.type
                if t == STR:
                    params.append(f"{rust}: &str")
                    if stored:
                        pre.append(f"let mut {rust} = {rust}.to_string();")
                        fn.vars[p.name] = Var(rust, t, "place")
                    else:
                        fn.vars[p.name] = Var(rust, t, "str")
                elif is_container(t):
                    if stored:
                        self.fail(p.default or sig.node, f"the parameter `{p.name}` is assigned a new value; "
                                                         "Rust borrows it from the caller")
                    m = p.name in mp
                    if isinstance(t, ListT):
                        rt = f"&mut Vec<{rust_type(t.item)}>" if m else f"&[{rust_type(t.item)}]"
                    else:
                        rt = ("&mut " if m else "&") + rust_type(t)
                    params.append(f"{rust}: {rt}")
                    fn.vars[p.name] = Var(rust, t, "mutref" if m else "ref")
                else:
                    if isinstance(t, TupleT) and shares(t):
                        self.fail(sig.node, "a tuple parameter that holds a list or an object is not supported")
                    params.append(f"{'mut ' if stored else ''}{rust}: {rust_type(t)}")
                    fn.vars[p.name] = Var(rust, t, "place")
        if key in self.counted:
            self.need("enter")
            self.emit("let _depth = enter();")
        for line in pre:
            self.emit(line)
        self.block(body)
        lines = self.lines
        if body and isinstance(body[-1], ast.Return) and body[-1].value is not None and lines:
            last, origin = untag(lines[-1])
            if last.startswith("    return ") and last.endswith(";"):
                lines[-1] = tag("    " + last[len("    return "):-1], origin[0])
        self.lines, self.ind, self.fn = saved
        if key == ("main",):
            head = "fn main() {"
        else:
            name = self.fn_ident(sig.name) if cls is None else self.b.member_ident(sig.name)
            ret = "" if sig.ret == NONE else f" -> {rust_type(sig.ret)}"
            head = tag(f"fn {name}({', '.join(params)}){ret} {{", sig.node.lineno)
        return "\n".join([head] + lines + ["}"])

    # ------------------------------------------------------------ classes

    def class_text(self, info: ClassInfo) -> str:
        if not info.fields:
            self.fail(info.node, f"the class `{info.name}` has no attributes")
        for f, t in info.fields.items():
            rust_type(t)
        derive = ["Clone"]
        fields = [f"    {self.b.member_ident(f)}: {rust_type(t)}," for f, t in info.fields.items()]
        methods = []
        for name, sig in info.methods.items():
            if name == "__init__":
                methods.append(self.init_text(info, sig))
            elif name in ("__str__", "__repr__", "__eq__"):
                continue
            else:
                text = self.function_text(("m", info.name, name), sig, info, sig.node.body)
                methods.append(text)
        if "__eq__" in info.methods:
            self.fail(info.methods["__eq__"].node, "__eq__ is not translated to plain Rust yet")
        out = []
        if info.name in self.eq_classes:
            derive.append("PartialEq")
        out.append(f"#[derive({', '.join(derive)})]")
        out.append(tag(f"struct {info.rust} {{", info.node.lineno))
        out.extend(fields)
        out.append("}")
        if methods:
            out.append("")
            out.append(f"impl {info.rust} {{")
            for i, m in enumerate(methods):
                if i:
                    out.append("")
                out.extend("    " + ln if ln else "" for ln in m.splitlines())
            out.append("}")
        display = self.display_impl(info)
        if display:
            out.append("")
            out.extend(display)
        return "\n".join(out)

    def display_impl(self, info: ClassInfo) -> list[str]:
        needed = info.name in self.displayed or info.name in self.repr_classes
        if not needed:
            return []
        self.uses.add("fmt")
        out = [f"impl fmt::Display for {info.rust} {{",
               "    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {"]
        method = info.methods.get("__str__") or info.methods.get("__repr__")
        if method is not None:
            body = [s for s in method.node.body
                    if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
            if len(body) != 1 or not isinstance(body[0], ast.Return) or body[0].value is None:
                self.fail(method.node, f"{method.name} must be a single `return` to become Rust's Display")
            fn = self.scope(("m", info.name, method.name), method, info, method.node.body)
            fn.vars["self"] = Var("self", info.type, "ref")
            saved = self.fn
            self.fn = fn
            fmt, args = self.format_parts(body[0].value)
            self.fn = saved
            out.append(f"        write!(f, {self.fmt_call(fmt, args)})")
        else:
            parts, args = [], []
            for fname, t in info.fields.items():
                parts.append(f"{fname}={{}}")
                args.append(self.repr_code(C(f"self.{self.b.member_ident(fname)}", t, "place"), info.node))
            fmt = f"{info.name}({', '.join(parts)})"
            out.append(f"        write!(f, {self.fmt_call(fmt, args)})")
        out += ["    }", "}"]
        if info.name in self.repr_classes:
            self.need("Repr")
            out += ["", f"impl Repr for {info.rust} {{", "    fn repr(&self) -> String {",
                    "        self.to_string()", "    }", "}"]
        return out

    def init_text(self, info: ClassInfo, sig: Sig) -> str:
        """__init__ that only sets attributes becomes `fn new(...) -> Self`."""
        fn = self.scope(("m", info.name, "__init__"), sig, None, sig.node.body)
        saved = (self.lines, self.ind, self.fn)
        self.lines, self.ind, self.fn = [], 1, fn
        params = []
        for p in sig.params:
            rust = self.b.ident(p.name)
            if p.type == STR:
                params.append(f"{rust}: &str")
                fn.vars[p.name] = Var(rust, p.type, "str")
            elif is_container(p.type):
                self.fail(sig.node, "__init__ parameters that are lists, dicts or objects would be shared "
                                    "with the caller in Python")
            else:
                params.append(f"{rust}: {rust_type(p.type)}")
                fn.vars[p.name] = Var(rust, p.type, "place")
        if ("m", info.name, "__init__") in self.counted:
            self.need("enter")
            self.emit("let _depth = enter();")
        values: dict[str, str] = {}
        param_names = {p.name for p in sig.params}
        for s in sig.node.body:
            if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
                continue
            target = s.targets[0] if isinstance(s, ast.Assign) and len(s.targets) == 1 else \
                s.target if isinstance(s, ast.AnnAssign) else None
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                if any(isinstance(n, ast.Name) and n.id == "self" for n in ast.walk(s.value)):
                    self.fail(s, "__init__ reads `self` while setting it up")
                f = target.attr
                if f in values:
                    self.fail(s, f"__init__ sets self.{f} twice")
                c = self.expr(s.value)
                value = self.own(c, s.value)
                fi = self.b.member_ident(f)
                if value == fi:
                    values[f] = fi
                elif f in param_names or f in fn.refs:
                    values[f] = f"{fi}: {value}"
                else:
                    self.emit(f"let {fi} = {value};")
                    values[f] = fi
                continue
            if any(isinstance(n, ast.Name) and n.id == "self" for n in ast.walk(s)):
                self.fail(s, "only `self.attribute = value` statements are translated in __init__")
            self.stmt(s)
        lines = self.lines
        self.lines, self.ind, self.fn = saved
        missing = [f for f in info.fields if f not in values]
        if missing:
            self.fail(sig.node, f"__init__ must set self.{missing[0]} directly")
        init = ", ".join(values[f] for f in info.fields)
        return "\n".join([tag(f"fn new({', '.join(params)}) -> {info.rust} {{", sig.node.lineno)] + lines
                         + [f"    {info.rust} {{ {init} }}", "}"])

    # ------------------------------------------------------------ statements

    def block(self, stmts: list[ast.stmt]) -> None:
        fn = self.fn
        for i, s in enumerate(stmts):
            for name in fn.before.get((id(stmts), i), []):
                t = self.var_type(name)
                mut = "mut " if name in fn.muts else ""
                rust = self.local_ident(name)
                self.emit(f"let {mut}{rust}: {rust_type(t)};")
                fn.vars[name] = Var(rust, t, "place")
            self.stmt(s)
            if isinstance(s, (ast.Return, ast.Break, ast.Continue, ast.Raise)):
                break

    def var_type(self, name: str) -> Type:
        for r in self.fn.refs.get(name, []):
            t = self.types.get(r.node)
            if t is not None:
                return t
        self.fail(None, f"py2rs could not work out the type of `{name}`")

    def fn_ident(self, name: str) -> str:
        """The Rust name of a top-level function: its own name, unless Rust's
        main or a helper already has it."""
        if name not in self.fn_names:
            rust = self.b.ident(name)
            if rust == "main" or rust in clean_helpers.HELPERS or rust in ("Depth", "DEPTH"):
                rust += "_"
                taken = self.program_names | set(self.fn_names.values())
                while rust in taken or rust in clean_helpers.HELPERS:
                    rust += "_"
            self.fn_names[name] = rust
        return self.fn_names[name]

    def local_ident(self, name: str) -> str:
        rust = self.b.ident(name)
        if name in self.b.functions or name in self.b.classes or name in self.b.consts:
            rust = name + "_"
        if rust in clean_helpers.HELPERS or rust in ("main", "Depth", "DEPTH"):
            rust = rust + "_"
        if rust != self.b.ident(name):
            # a renamed local must not take a name the program already uses
            while rust in self.program_names or rust in self.fn_names.values() or rust in clean_helpers.HELPERS:
                rust += "_"
        return rust

    def stmt(self, s: ast.stmt) -> None:
        m = getattr(self, "s_" + type(s).__name__, None)
        if m is None:
            self.fail(s, f"the `{type(s).__name__}` statement has no plain Rust form here")
        outer, self.at = self.at, s.lineno
        try:
            m(s)
        finally:
            self.at = outer

    def s_Pass(self, s) -> None:
        pass

    def s_Expr(self, s: ast.Expr) -> None:
        v = s.value
        if isinstance(v, ast.Constant):
            return
        if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id == "print" \
                and self.b.is_builtin("print"):
            self.emit(self.print_call(v) + ";")
            return
        c = self.expr(v)
        if isinstance(v, ast.Call):
            self.emit(f"{c.code};")
        else:
            self.emit(f"let _ = {c.code};")

    def s_Assert(self, s: ast.Assert) -> None:
        cond = self.condition(s.test).code
        if s.msg is None:
            self.emit(f"assert!({cond}, \"AssertionError\");")
        else:
            fmt, args = self.format_parts(s.msg)
            self.emit(f"assert!({cond}, {self.fmt_call('AssertionError: ' + fmt, args)});")

    def s_Raise(self, s: ast.Raise) -> None:
        e = s.exc
        name, args = None, []
        if isinstance(e, ast.Name):
            name = e.id
        elif isinstance(e, ast.Call) and isinstance(e.func, ast.Name):
            name, args = e.func.id, e.args
        if not args:
            self.emit(f'panic!("{name}");')
            return
        if name == "KeyError":
            self.fail(s, "raise KeyError(...) prints the key's repr")
        fmt, fargs = self.format_parts(args[0])
        self.emit(f"panic!({self.fmt_call(name + ': ' + fmt, fargs)});")

    def s_Return(self, s: ast.Return) -> None:
        if s.value is None or (isinstance(s.value, ast.Constant) and s.value.value is None):
            self.emit("return;")
            return
        c = self.expr(s.value)
        self.emit(f"return {self.own(c, s.value, returning=True)};")

    def s_Break(self, s) -> None:
        self.emit("break;")

    def s_Continue(self, s) -> None:
        self.emit("continue;")

    def s_Delete(self, s: ast.Delete) -> None:
        for t in s.targets:
            if not isinstance(t, ast.Subscript) or isinstance(t.slice, ast.Slice):
                self.fail(t, "this `del` has no plain Rust form here")
            obj = self.expr(t.value)
            if isinstance(obj.type, ListT):
                i = self.index_code(t.slice, obj)
                self.emit(f"{par(obj, ATOM)}.remove({i});")
            elif isinstance(obj.type, DictT):
                k = self.expr(t.slice)
                self.emit(f"{par(obj, ATOM)}.remove({self.key_ref(k)}).expect(\"KeyError\");")
            else:
                self.fail(t, "this `del` has no plain Rust form here")

    def s_If(self, s: ast.If) -> None:
        if self.b.is_main_guard(s.test):
            self.block(s.body)
            return
        first = True
        node = s
        while True:
            cond = self.condition(node.test).code
            self.emit(f"{'if' if first else '} else if'} {cond} {{")
            first = False
            self.ind += 1
            self.block(node.body)
            self.ind -= 1
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
                node = node.orelse[0]
                continue
            if node.orelse:
                self.emit("} else {")
                self.ind += 1
                self.block(node.orelse)
                self.ind -= 1
            break
        self.emit("}")

    def s_While(self, s: ast.While) -> None:
        if s.orelse:
            self.fail(s, "a `while ... else` loop has no plain Rust form")
        if isinstance(s.test, ast.Constant) and s.test.value is True:
            self.emit("loop {")
        else:
            self.emit(f"while {self.condition(s.test).code} {{")
        self.ind += 1
        self.fn.loops.append((None, False))
        self.block(s.body)
        self.fn.loops.pop()
        self.ind -= 1
        self.emit("}")

    def s_For(self, s: ast.For) -> None:
        if s.orelse:
            self.fail(s, "a `for ... else` loop has no plain Rust form")
        names = target_names(s.target)
        if not isinstance(s.target, (ast.Name, ast.Tuple)):
            self.fail(s.target, "this loop target has no plain Rust form")
        body_mut = {n for n in names if n in self.fn.mutated}
        it = self.iterable(s.iter, mutable=bool(body_mut), loop=s)
        r = root(s.iter) if it.borrows else None
        if r is not None:
            touched = self.body_touches(s.body, r)
            if touched == "mut":
                self.fail(s, f"the loop changes `{r}` while looping over it")
            if it.by_mut and touched:
                self.fail(s, f"the loop changes the items of `{r}` and also uses `{r}`")
        assigned = {n for n in names if any(rf.ctx in ("store", "aug") and rf.stmt is not s
                                            for rf in self.fn.refs.get(n, []))}
        pattern = self.pattern(s.target, it.shape, it.item_type, assigned, s)
        nonneg = it.nonneg and not assigned
        if isinstance(s.target, ast.Name) and nonneg:
            self.fn.vars[s.target.id].nonneg = True
        self.emit(f"for {pattern} in {it.code} {{")
        self.ind += 1
        self.block(s.body)
        self.ind -= 1
        self.emit("}")

    def body_touches(self, body: list[ast.stmt], name: str) -> str:
        """'mut' if the statements change `name`, 'use' if they read it, ''."""
        holder = ast.Module(body=body, type_ignores=[])
        if name in self.mutation_roots(body, self.fn.key):
            return "mut"
        for n in ast.walk(holder):
            if isinstance(n, ast.Name) and n.id == name:
                return "use"
        return ""

    def s_Assign(self, s: ast.Assign) -> None:
        if len(s.targets) != 1:
            value = self.expr(s.value)
            if not (value.pure and value.type.copy and (value.lit or value.code in ("true", "false"))):
                self.fail(s, "chained assignment (a = b = ...) of this value has no plain Rust form here")
            for t in s.targets:
                one = ast.Assign(targets=[t], value=s.value)
                ast.copy_location(one, s)
                if isinstance(t, ast.Name) and t.id in self.fn.inline.get(id(s), []):
                    self.fn.inline.setdefault(id(one), []).append(t.id)
                self.s_Assign(one)
            return
        target = s.targets[0]
        if self.counting_idiom(s):
            return
        if isinstance(target, ast.Name):
            self.assign_name(target, s.value, s)
        elif isinstance(target, ast.Tuple):
            self.assign_tuple(target, s.value, s)
        elif isinstance(target, ast.Subscript):
            self.assign_item(target, s.value, s)
        elif isinstance(target, ast.Attribute):
            obj = self.expr(target.value)
            value = self.expr(s.value)
            self.emit(f"{self.field(obj, target.attr)} = {self.own(value, s.value)};")
        else:
            self.fail(target, "this assignment target has no plain Rust form")

    def s_AnnAssign(self, s: ast.AnnAssign) -> None:
        if s.value is None:
            return
        if isinstance(s.target, ast.Name):
            self.assign_name(s.target, s.value, s)
        elif isinstance(s.target, ast.Attribute):
            obj = self.expr(s.target.value)
            value = self.expr(s.value)
            self.emit(f"{self.field(obj, s.target.attr)} = {self.own(value, s.value)};")
        else:
            self.fail(s, "this annotated assignment has no plain Rust form")

    def assign_name(self, target: ast.Name, value_node: ast.expr, s: ast.stmt) -> None:
        name = target.id
        fn = self.fn
        t = self.ty(target)
        if name in fn.inline.get(id(s), []) and self.is_sorted_call(value_node):
            rust = self.local_ident(name)
            code, sort = self.sorted_parts(value_node, rust)
            self.emit(f"let mut {rust} = {code};")
            self.emit(f"{sort};")
            fn.vars[name] = Var(rust, t, "place")
            return
        value = self.expr(value_node, want=t)
        code = self.own(value, value_node)
        if name in fn.inline.get(id(s), []):
            rust = self.local_ident(name)
            mut = "mut " if name in fn.muts else ""
            ann = ""
            if value.amb or code in ("Vec::new()", "HashMap::new()", "HashSet::new()") or code.startswith("vec![") \
                    or code.startswith("HashMap::from") or code.startswith("HashSet::from"):
                ann = f": {rust_type(t)}"
            self.emit(f"let {mut}{rust}{ann} = {code};")
            fn.vars[name] = Var(rust, t, "place", nonneg=value.nonneg and name not in fn.muts)
            return
        var = fn.vars.get(name)
        if var is None:
            self.fail(target, f"py2rs lost track of `{name}`")
        if var.kind in ("ref", "mutref", "str"):
            self.fail(target, f"`{name}` is borrowed and cannot be given a new value here")
        self.emit(f"{var.rust} = {code};")

    def assign_tuple(self, target: ast.Tuple, value_node: ast.expr, s: ast.stmt) -> None:
        fn = self.fn
        if self.is_swap(target, value_node):
            a, b = target.elts
            obj = self.expr(a.value)
            self.emit(f"{par(obj, ATOM)}.swap({self.index_code(a.slice, obj)}, {self.index_code(b.slice, obj)});")
            return
        names = [e.id for e in target.elts if isinstance(e, ast.Name)]
        if len(names) != len(target.elts):
            self.fail(target, "unpacking into something other than names has no plain Rust form here")
        declared_here = [n for n in names if n in fn.inline.get(id(s), [])]
        value = self.expr(value_node)
        if isinstance(value_node, ast.Tuple):
            parts = [self.own(self.expr(e), e) for e in value_node.elts]
            code = "(" + ", ".join(parts) + ")"
            amb = any(self.expr(e).amb for e in value_node.elts)
        else:
            code = self.own(value, value_node)
            amb = value.amb
        if declared_here:
            if len(declared_here) != len(names):
                self.fail(s, "this unpacking mixes new and existing variables")
            pats = []
            for n, e in zip(names, target.elts):
                rust = self.local_ident(n)
                fn.vars[n] = Var(rust, self.ty(e), "place")
                pats.append(("mut " if n in fn.muts else "") + rust)
            ann = f": {rust_type(self.ty(value_node))}" if amb else ""
            self.emit(f"let ({', '.join(pats)}){ann} = {code};")
            return
        rusts = []
        for n in names:
            var = fn.vars.get(n)
            if var is None or var.kind != "place":
                self.fail(target, f"`{n}` cannot be given a new value here")
            rusts.append(var.rust)
        self.emit(f"({', '.join(rusts)}) = {code};")

    def assign_item(self, target: ast.Subscript, value_node: ast.expr, s: ast.stmt) -> None:
        if isinstance(target.slice, ast.Slice):
            self.fail(target, "assigning to a slice has no plain Rust form here")
        value = self.expr(value_node)
        r = root(target.value)
        if not value.pure and r is not None and r in self.mutation_roots([ast.Expr(value_node)], self.fn.key):
            self.fail(s, f"the new value changes `{r}` while it is being assigned")
        obj = self.expr(target.value)
        v = self.own(value, value_node)
        if isinstance(obj.type, DictT):
            k = self.expr(target.slice)
            self.emit(f"{par(obj, ATOM)}.insert({self.own(k, target.slice)}, {v});")
            return
        if isinstance(obj.type, ListT):
            i = self.index_code(target.slice, obj)
            self.emit(f"{par(obj, ATOM)}[{i}] = {v};")
            return
        self.fail(target, f"a {obj.type} item cannot be assigned")

    def counting_idiom(self, s: ast.Assign) -> bool:
        """d[k] = d.get(k, 0) + n  ->  *d.entry(k).or_insert(0) += n"""
        t = s.targets[0]
        v = s.value
        if not (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and isinstance(v, ast.BinOp)
                and isinstance(v.op, ast.Add) and isinstance(v.left, ast.Call)
                and isinstance(v.left.func, ast.Attribute) and v.left.func.attr == "get"
                and isinstance(v.left.func.value, ast.Name) and v.left.func.value.id == t.value.id
                and len(v.left.args) == 2 and not v.left.keywords
                and ast.dump(v.left.args[0]) == ast.dump(t.slice) and isinstance(t.slice, (ast.Name, ast.Constant))):
            return False
        d = self.expr(t.value)
        if not isinstance(d.type, DictT) or d.type.value not in (INT, FLOAT):
            return False
        if any(isinstance(n, ast.Name) and n.id == t.value.id for n in ast.walk(v.right)):
            return False
        k = self.expr(t.slice)
        start = self.expr(v.left.args[1], want=d.type.value)
        inc = self.expr(v.right, want=d.type.value)
        self.uses.add("HashMap")
        self.emit(f"*{par(d, ATOM)}.entry({self.own(k, t.slice)}).or_insert({start.code}) += "
                  f"{self.arith_operand(inc, d.type.value)};")
        return True

    def s_AugAssign(self, s: ast.AugAssign) -> None:
        target = s.target
        if isinstance(target, ast.Name):
            cur = self.expr(target)
            var = self.fn.vars.get(target.id)
            if var is None or var.kind not in ("place", "usize"):
                self.fail(target, f"`{target.id}` cannot be changed here")
            place = var.rust
        elif isinstance(target, ast.Attribute):
            obj = self.expr(target.value)
            place = self.field(obj, target.attr)
            cur = C(place, self.ty(target), "place")
        elif isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            value = self.expr(s.value)
            if not value.pure:
                self.fail(s, "Rust would compute the right side before reading the item; "
                             "Python reads the item first")
            obj = self.expr(target.value)
            if isinstance(obj.type, ListT):
                place = f"{par(obj, ATOM)}[{self.index_code(target.slice, obj)}]"
            elif isinstance(obj.type, DictT):
                k = self.expr(target.slice)
                place = f"*{par(obj, ATOM)}.get_mut({self.key_ref(k)}).expect(\"KeyError\")"
            else:
                self.fail(target, "this item cannot be changed")
            cur = C(place, self.ty(target), "place")
        else:
            self.fail(target, "this augmented assignment has no plain Rust form")
        t = cur.type
        value = self.expr(s.value)
        op = type(s.op)
        if t == STR and op is ast.Add:
            self.emit(f"{place} += {self.str_ref(value)};" if value.kind != "char" else f"{place}.push({value.code});")
            return
        if isinstance(t, ListT) and op is ast.Add:
            if value.kind == "val":
                self.emit(f"{place}.extend({value.code});")
            else:
                if root(s.value) == root(target):
                    self.fail(s, "extending a list with itself has no plain Rust form here")
                self.emit(f"{place}.extend_from_slice({self.borrow(value)});")
            return
        sym = {ast.Add: "+=", ast.Sub: "-=", ast.Mult: "*=", ast.BitAnd: "&=", ast.BitOr: "|=",
               ast.BitXor: "^="}.get(op)
        if t in (INT, FLOAT) and sym and (t == INT or op in (ast.Add, ast.Sub, ast.Mult)):
            self.emit(f"{place} {sym} {self.arith_operand(value, t)};")
            return
        if t == BOOL and op in (ast.BitAnd, ast.BitOr, ast.BitXor) and value.type == BOOL:
            self.emit(f"{place} {sym} {par(value, BAND)};")
            return
        # x = x op v
        node = ast.BinOp(left=target, op=s.op, right=s.value)
        ast.copy_location(node, s)
        self.types[node] = t
        res = self.binop(node, C(place, t, "place"), value)
        self.emit(f"{place} = {res.code};")

    def arith_operand(self, c: C, t: Type) -> str:
        if t == FLOAT and c.type == INT:
            return self.to_float(c)
        if c.kind == "usize":
            return f"{par(c, CAST)} as i64"
        return c.code

    # ------------------------------------------------------------ loops

    @dataclass
    class It:
        code: str
        item_type: Type
        shape: object  # "ref" | "mutref" | "val" | "char" | "usize" | "str" | tuple of shapes
        borrows: bool = False  # borrows the iterated variable
        by_mut: bool = False
        nonneg: bool = False

    def iterable(self, node: ast.expr, mutable: bool = False, loop: ast.For | None = None,
                 consume: bool = False) -> It:
        """A Rust iterator for a Python iterable. `consume`: inside an
        iterator chain (comprehension), where items are copied out."""
        It = Clean.It
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and self.b.is_builtin(node.func.id):
            f = node.func.id
            if f == "range":
                return self.range_iter(node, loop)
            if f == "enumerate":
                if len(node.args) != 1:
                    start_node = node.args[1] if len(node.args) > 1 else node.keywords[0].value
                    inner = self.iterable(node.args[0], mutable, consume=consume)
                    start = self.expr(start_node)
                    s = start.code + ("_i64" if start.amb and start.lit else "")
                    return It(f"({s}..).zip({inner.code})", TupleT((INT, inner.item_type)),
                              ("val", inner.shape), inner.borrows, inner.by_mut)
                inner = self.iterable(node.args[0], mutable, consume=consume)
                return It(f"{self.chain(inner.code)}.enumerate()", TupleT((INT, inner.item_type)),
                          ("usize", inner.shape), inner.borrows, inner.by_mut)
            if f == "zip":
                if len(node.args) < 2 or node.keywords:
                    self.fail(node, "zip() needs two or more iterables here")
                its = [self.iterable(a, consume=consume) for a in node.args]
                code = self.chain(its[0].code)
                for o in its[1:]:
                    code += f".zip({o.code})"
                if len(its) > 2:
                    self.fail(node, "zip() of more than two iterables has no plain Rust form here")
                return It(code, TupleT(tuple(i.item_type for i in its)), tuple(i.shape for i in its),
                          any(i.borrows for i in its))
            if f == "reversed":
                inner = self.iterable(node.args[0], mutable, consume=consume)
                return It(f"{self.chain(inner.code)}.rev()", inner.item_type, inner.shape, inner.borrows,
                          inner.by_mut)
            if f == "sorted":
                c = self.expr(node)
                return It(c.code, c.type.item, "val")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "split" \
                and self.ty(node.func.value) == STR:
            c = self.split_iter(node)
            return It(c, STR, "str")
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            c = self.slice_iter(node)
            if c is not None:
                return c
        c = self.expr(node)
        t = c.type
        if isinstance(t, ListT):
            if c.kind == "val":
                return It(c.code, t.item, "val")
            copy = t.item.copy
            if mutable and not copy:
                if c.kind == "ref":
                    self.fail(node, "the loop changes items of a list it only borrows")
                code = c.code if c.kind == "mutref" else f"&mut {par(c, UNARY)}"
                if consume:
                    code = f"{par(c, ATOM)}.iter_mut()"
                return It(code, t.item, "mutref", True, True)
            if consume:
                code = f"{par(c, ATOM)}.iter()" + (".copied()" if copy else "")
                return It(code, t.item, "val" if copy else "ref", True)
            code = c.code if c.kind in ("ref", "mutref") else f"&{par(c, UNARY)}"
            return It(code, t.item, "ref", True)
        if t == STR:
            return It(f"{par(c, ATOM)}.chars()", STR, "char")
        if isinstance(t, (DictT, SetT)):
            self.fail(node, "the order of a dict's or set's items is not kept by Rust's HashMap and HashSet; "
                            "loop over sorted(...) instead")
        if isinstance(t, IterT):
            self.fail(node, "this kind of loop has no plain Rust form here")
        self.fail(node, f"a {t} cannot be looped over here")

    def chain(self, code: str) -> str:
        """An iterator expression for an iterable's code (`&v` -> `v.iter()`)."""
        if code.startswith("&mut "):
            return f"{code[5:]}.iter_mut()"
        if code.startswith("&") and not code.startswith("&("):
            return f"{code[1:]}.iter()"
        if code.startswith("&("):
            return f"{code[1:]}.iter()"
        if all(part.isidentifier() for part in code.split(".")):
            return f"{code}.iter()"
        if ".." in code and not code.startswith("("):
            return f"({code})"
        if code.startswith("(") or code.endswith(")"):
            return code
        return f"{code}.into_iter()"

    def range_iter(self, node: ast.Call, loop: ast.For | None) -> It:
        It = Clean.It
        args = node.args
        step = const_int(args[2]) if len(args) == 3 else 1
        if len(args) == 1:
            start, stop = C("0", INT, lit=True, amb=True, nonneg=True), self.expr(args[0])
        else:
            start, stop = self.expr(args[0]), self.expr(args[1])
        by = str(step)
        if step is None:
            # A step known to be >= 0: Rust's step_by(0) panics where Python
            # raises ValueError, so 0 needs no check of its own.
            sc = self.expr(args[2])
            if not sc.nonneg:
                self.fail(node, "range() with a step that may be negative has no plain Rust form here")
            by = sc.code if sc.kind == "usize" else f"{par(sc, CAST)} as usize"
            step = 2
        elif step == 0:
            self.fail(node, "range() with a step of 0 raises ValueError")
        index_only = loop is not None and isinstance(loop.target, ast.Name) and self.index_only(loop)
        if index_only and step > 0 and start.nonneg and stop.kind == "usize" \
                and start.kind in ("usize",) + (("val", "place") if start.lit else ()):
            code = f"{start.code}..{stop.code}"
            if step != 1:
                code = f"({code}).step_by({by})"
            return It(code, INT, "usize", nonneg=True)
        a, b = self.int_code(start), self.int_code(stop)
        amb = start.amb and stop.amb
        if step > 0:
            hi = b + ("_i64" if amb and stop.lit else "")
            if amb and not stop.lit:
                a = a + "_i64" if start.lit else a
            code = f"{par(C(a, INT, prec=start.prec if start.kind != 'usize' else CAST), RANGE + 1)}.." \
                   f"{par(C(hi, INT, prec=stop.prec if stop.kind != 'usize' else CAST), RANGE + 1)}"
            if step != 1:
                code = f"({code}).step_by({by})"
            return It(code, INT, "val", nonneg=start.nonneg)
        # range(a, b, -k): a, a-k, ... while > b
        lo = C(f"{par(C(b, INT, prec=stop.prec), ADD)} + 1", INT, prec=ADD)
        hi = a + ("_i64" if amb and start.lit else "")
        code = f"({lo.code}..={hi}).rev()"
        if step != -1:
            code = f"{code}.step_by({-step})"
        return It(code, INT, "val")

    def index_only(self, loop: ast.For) -> bool:
        """The loop variable is only used to index lists (so it can be a usize)."""
        name = loop.target.id
        uses = [r for r in self.fn.refs.get(name, []) if r.ctx != "loop"]
        if not uses:
            return False
        parents = {}
        for s in loop.body:
            for n in ast.walk(s):
                for ch in ast.iter_child_nodes(n):
                    parents[ch] = n
        for r in uses:
            if r.ctx != "load":
                return False
            p = parents.get(r.node)
            if not (isinstance(p, ast.Subscript) and p.slice is r.node and isinstance(self.types.get(p.value), ListT)):
                return False
        return True

    def slice_iter(self, node: ast.Subscript) -> It | None:
        t = self.ty(node.value)
        if not isinstance(t, ListT):
            return None
        sl = node.slice
        lo = const_int(sl.lower) if sl.lower is not None else 0
        hi = const_int(sl.upper) if sl.upper is not None else None
        step = const_int(sl.step) if sl.step is not None else 1
        if lo is None or lo < 0 or (sl.upper is not None and (hi is None or hi < 0)) or step not in (1, -1):
            return None
        if step == -1 and (sl.lower is not None or sl.upper is not None):
            return None
        c = self.expr(node.value)
        code = f"{par(c, ATOM)}.iter()"
        if step == -1:
            code += ".rev()"
        if lo:
            code += f".skip({lo})"
        if hi is not None:
            code += f".take({max(hi - lo, 0)})"
        return Clean.It(code, t.item, "ref", True)

    def pattern(self, target: ast.expr, shape, t: Type, assigned: set[str], node) -> str:
        """A Rust pattern for a loop target, binding the names."""
        fn = self.fn
        if isinstance(target, ast.Name):
            name = target.id
            rust = self.local_ident(name)
            mut = "mut " if name in assigned else ""
            if shape == "ref":
                if t.copy:
                    if mut:
                        self.fail(node, f"the loop changes `{name}`, a copy of each item")
                    fn.vars[name] = Var(rust, t, "place")
                    return f"&{rust}"
                fn.vars[name] = Var(rust, t, "ref")
                return rust
            if shape == "mutref":
                fn.vars[name] = Var(rust, t, "mutref")
                return rust
            if shape == "char":
                fn.vars[name] = Var(rust, t, "char")
                return mut + rust
            if shape == "str":
                fn.vars[name] = Var(rust, t, "str")
                return mut + rust
            if shape == "usize":
                fn.vars[name] = Var(rust, t, "usize")
                return mut + rust
            fn.vars[name] = Var(rust, t, "place")
            return mut + rust
        if not isinstance(target, ast.Tuple) or not isinstance(t, TupleT) or len(t.items) != len(target.elts):
            self.fail(node, "this loop target has no plain Rust form here")
        if isinstance(shape, tuple):
            parts = [self.pattern(e, sh, it, assigned, node) for e, sh, it in zip(target.elts, shape, t.items)]
            return "(" + ", ".join(parts) + ")"
        if shape in ("ref", "mutref"):
            # &(a, b) over a borrowed list of tuples
            parts = []
            for e, it in zip(target.elts, t.items):
                if not isinstance(e, ast.Name):
                    self.fail(node, "nested unpacking in a loop has no plain Rust form here")
                rust = self.local_ident(e.id)
                if e.id in assigned:
                    self.fail(node, f"the loop changes `{e.id}`, a copy of each item")
                if it.copy:
                    fn.vars[e.id] = Var(rust, it, "place")
                    parts.append(rust)
                else:
                    fn.vars[e.id] = Var(rust, it, "ref")
                    parts.append(f"ref {rust}")
            return "&(" + ", ".join(parts) + ")"
        parts = [self.pattern(e, "val", it, assigned, node) for e, it in zip(target.elts, t.items)]
        return "(" + ", ".join(parts) + ")"

    # ------------------------------------------------------------ conversions

    def own(self, c: C, node: ast.AST | None = None, returning: bool = False) -> str:
        """An owned value, as Python would store it."""
        t = c.type
        if c.kind == "usize":
            return f"{par(c, CAST)} as i64"
        if t == STR:
            if c.kind in ("place", "ref"):
                return f"{par(c, ATOM)}.clone()"
            if c.kind in ("str", "char"):
                return f"{par(c, ATOM)}.to_string()"
            return c.code
        if t.copy:
            if c.kind == "ref":
                return f"*{par(c, UNARY)}"
            return c.code
        if c.kind == "val":
            return c.code
        if isinstance(t, TupleT) and not shares(t):
            return f"{par(c, ATOM)}.clone()"
        # A list, dict, set or object held by a variable: Python would share
        # it, so it may only move (when nothing uses the variable afterwards).
        if c.kind == "place" and isinstance(node, ast.Name) and node.id in self.fn.vars:
            if returning or self.can_move(node):
                return c.code
        what = {ListT: "list", DictT: "dict", SetT: "set"}.get(type(t), "object")
        self.fail(node, f"Python would share this {what} between two places, so a change through one "
                        "shows through the other; Rust copies or moves it instead")

    def can_move(self, node: ast.Name) -> bool:
        fn = self.fn
        name = node.id
        if name not in fn.declared or name in fn.loop_vars:
            return False
        bid, idx = fn.declared[name]
        refs = fn.refs[name]
        me = next((r for r in refs if r.node is node), None)
        if me is None:
            return False
        d = next((i for i, (b, _) in enumerate(me.path) if b == bid), None)
        if d is None:
            return False
        j = me.path[d][1]
        if fn.blocks[bid][idx] is not None and id(fn.blocks[bid][idx]) not in fn.inline:
            return False
        for r in refs:
            if r is me:
                continue
            if r.path[d][1] >= j:
                return False
        return True

    def borrow(self, c: C) -> str:
        """`&T` for a value."""
        if c.kind in ("ref", "mutref", "str"):
            return c.code
        if c.kind == "char":
            return f"&{par(c, ATOM)}.to_string()"
        return f"&{par(c, UNARY)}"

    def mborrow(self, c: C, node) -> str:
        if c.kind == "mutref":
            return c.code
        if c.kind == "ref":
            self.fail(node, "this needs to change a value that is only borrowed here")
        return f"&mut {par(c, UNARY)}"

    def str_ref(self, c: C) -> str:
        """A &str (or something that coerces to it)."""
        if c.kind in ("str",):
            return c.code
        if c.kind == "ref":
            return c.code
        if c.kind == "char":
            return f"&{par(c, ATOM)}.to_string()"
        return f"&{par(c, UNARY)}"

    def key_ref(self, k: C) -> str:
        """A borrowed key for HashMap::get and friends."""
        if k.type == STR:
            if k.kind == "str":
                return k.code
            return self.str_ref(k)
        if k.type.copy:
            if k.kind == "ref":
                return k.code
            return f"&{par(C(self.own(k), k.type, prec=k.prec if k.kind != 'usize' else CAST), UNARY)}"
        return self.borrow(k)

    def int_code(self, c: C) -> str:
        if c.kind == "usize":
            return f"{par(c, CAST)} as i64"
        return c.code

    def to_i64(self, c: C) -> C:
        if c.kind == "usize":
            return C(f"{par(c, CAST)} as i64", INT, prec=CAST, cast=True, nonneg=True)
        return c

    def to_float(self, c: C) -> str:
        if c.type == FLOAT:
            return c.code
        if c.lit:
            v = int(c.code.removesuffix("_i64").replace("_", ""))
            if abs(v) <= 2 ** 53:
                return float_lit(float(v))
        if c.kind == "usize":
            return f"{par(c, CAST)} as f64"
        return f"{par(c, CAST)} as f64"

    def recv(self, c: C) -> str:
        """The receiver of a method call."""
        if c.lit:
            suffix = "_f64" if c.type == FLOAT else "_i64"
            code = c.code if c.code.endswith(suffix) or c.code.startswith("f64::") else c.code + suffix
            return f"({code})" if code.startswith("-") else code
        return par(c, ATOM)

    def suffixed(self, c: C) -> C:
        """An int literal with its type spelled out (`5_i64`)."""
        if c.lit and c.type == INT and not c.code.endswith("_i64") and "i64::" not in c.code:
            return C(c.code + "_i64", INT, kind=c.kind, prec=c.prec, lit=True, nonneg=c.nonneg)
        return c

    # ------------------------------------------------------------ expressions

    def expr(self, node: ast.expr, want: Type | None = None) -> C:
        m = getattr(self, "e_" + type(node).__name__, None)
        if m is None:
            self.fail(node, f"the `{type(node).__name__}` expression has no plain Rust form here")
        return m(node)

    def e_Constant(self, node: ast.Constant) -> C:
        v = node.value
        if v is True or v is False:
            return C("true" if v else "false", BOOL)
        if type(v) is int:
            if v == -(2 ** 63):
                return C("i64::MIN", INT)
            code = str(v)
            if not -(2 ** 31) <= v < 2 ** 31:
                return C(code + "_i64", INT, lit=True, nonneg=v >= 0, prec=ATOM if v >= 0 else UNARY)
            return C(code, INT, lit=True, amb=True, nonneg=v >= 0, prec=ATOM if v >= 0 else UNARY)
        if type(v) is float:
            code = float_lit(v)
            return C(code, FLOAT, lit=True, prec=UNARY if code.startswith("-") else ATOM)
        if isinstance(v, str):
            return C(rust_str(v), STR, "str")
        self.fail(node, f"the constant {v!r} has no plain Rust form")

    def e_Name(self, node: ast.Name) -> C:
        name = node.id
        fn = self.fn
        var = fn.vars.get(name)
        if var is not None:
            return C(var.rust, var.type, var.kind, nonneg=var.nonneg)
        if name in self.b.consts:
            t, code = self.b.consts[name]
            if t == STR:
                return C(self.const_ident(name), STR, "str")
            return C(self.const_ident(name), t, "place", nonneg=t == INT and not code.startswith("-"))
        if name in self.b.from_math:
            m = self.b.from_math[name]
            return self.math_const(m, node)
        self.fail(node, f"py2rs lost track of `{name}`")

    def math_const(self, m: str, node) -> C:
        consts = {"pi": "std::f64::consts::PI", "e": "std::f64::consts::E", "tau": "std::f64::consts::TAU",
                  "inf": "f64::INFINITY", "nan": "f64::NAN"}
        if m not in consts:
            self.fail(node, f"math.{m} has no plain Rust form here")
        return C(consts[m], FLOAT)

    def e_Attribute(self, node: ast.Attribute) -> C:
        if isinstance(node.value, ast.Name) and node.value.id == self.b.math_alias and self.b.math_alias \
                and node.value.id not in self.fn.vars:
            return self.math_const(node.attr, node)
        obj = self.expr(node.value)
        if not isinstance(obj.type, ClassT):
            self.fail(node, f"attribute `{node.attr}` of a {obj.type} has no plain Rust form here")
        t = self.ty(node)
        kind = "place"
        return C(self.field(obj, node.attr), t, kind)

    def field(self, obj: C, name: str) -> str:
        return f"{par(obj, ATOM)}.{self.b.member_ident(name)}"

    def e_List(self, node: ast.List) -> C:
        t = self.ty(node)
        if not node.elts:
            return C("Vec::new()", t)
        items = [self.expr(e) for e in node.elts]
        return C(f"vec![{', '.join(self.own(c, e) for c, e in zip(items, node.elts))}]", t,
                 amb=any(c.amb for c in items), pure=all(c.pure for c in items))

    def e_Tuple(self, node: ast.Tuple) -> C:
        t = self.ty(node)
        items = [self.expr(e) for e in node.elts]
        code = ", ".join(self.own(c, e) for c, e in zip(items, node.elts))
        if len(items) == 1:
            code += ","
        return C(f"({code})", t, amb=any(c.amb for c in items), pure=all(c.pure for c in items))

    def e_Dict(self, node: ast.Dict) -> C:
        t = self.ty(node)
        self.uses.add("HashMap")
        if not node.keys:
            return C("HashMap::new()", t)
        pairs = []
        amb = False
        for k, v in zip(node.keys, node.values):
            kc, vc = self.expr(k), self.expr(v)
            amb = amb or kc.amb or vc.amb
            pairs.append(f"({self.own(kc, k)}, {self.own(vc, v)})")
        return C(f"HashMap::from([{', '.join(pairs)}])", t, amb=amb)

    def e_Set(self, node: ast.Set) -> C:
        t = self.ty(node)
        self.uses.add("HashSet")
        if not node.elts:  # field(default_factory=set)
            return C("HashSet::new()", t)
        items = [self.expr(e) for e in node.elts]
        return C(f"HashSet::from([{', '.join(self.own(c, e) for c, e in zip(items, node.elts))}])", t,
                 amb=any(c.amb for c in items))

    def e_IfExp(self, node: ast.IfExp) -> C:
        cond = self.condition(node.test).code
        a, b = self.expr(node.body), self.expr(node.orelse)
        t = self.ty(node)
        if t == STR:
            ac, bc = self.own(a, node.body), self.own(b, node.orelse)
            if a.kind == "str" and b.kind == "str":
                return C(f"if {cond} {{ {a.code} }} else {{ {b.code} }}", STR, "str", prec=LOW)
        else:
            ac, bc = self.own(a, node.body), self.own(b, node.orelse)
        return C(f"if {cond} {{ {ac} }} else {{ {bc} }}", t, prec=LOW, amb=a.amb and b.amb,
                 pure=a.pure and b.pure)

    def truth(self, c: C) -> str:
        t = c.type
        if t == BOOL:
            return c.code
        if t == INT:
            return f"{par(c, CMP + 1)} != 0"
        if t == FLOAT:
            return f"{par(c, CMP + 1)} != 0.0"
        if t == STR or isinstance(t, (ListT, DictT, SetT)):
            return f"!{par(c, ATOM)}.is_empty()"
        self.fail(None, f"a {t} used as a condition has no plain Rust form here")

    def condition(self, node: ast.expr) -> C:
        """The expression where only its truth matters, so `line and n > 3` may mix types."""
        if isinstance(node, ast.BoolOp):
            vals = [self.condition(v) for v in node.values]
            sym, prec = (" && ", AND) if isinstance(node.op, ast.And) else (" || ", OR)
            return C(sym.join(par(v, prec + 1) for v in vals), BOOL, prec=prec, pure=all(v.pure for v in vals))
        x = self.expr(node)
        if x.type == BOOL:
            return x
        code = self.truth(x)
        return C(code, BOOL, prec=UNARY if code.startswith("!") else CMP, pure=x.pure)

    def e_UnaryOp(self, node: ast.UnaryOp) -> C:
        if isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
                and type(node.operand.value) in (int, float):
            return self.e_Constant(ast.Constant(-node.operand.value))
        if isinstance(node.op, ast.Not) and isinstance(node.operand, ast.BoolOp):
            x = self.condition(node.operand)
            return C(f"!({x.code})", BOOL, prec=UNARY, pure=x.pure)
        x = self.expr(node.operand)
        if isinstance(node.op, ast.Not):
            t = self.truth(x)
            if t.startswith("!") and x.type != BOOL:
                return C(t[1:], BOOL, prec=ATOM)
            if t.endswith(" != 0") or t.endswith(" != 0.0"):
                return C(t.replace(" != ", " == "), BOOL, prec=CMP)
            return C(f"!{par(C(t, BOOL, prec=x.prec if x.type == BOOL else CMP), UNARY)}", BOOL, prec=UNARY,
                     pure=x.pure)
        x = self.to_i64(x)
        if isinstance(node.op, ast.UAdd):
            return x
        if isinstance(node.op, ast.USub):
            return C(f"-{par(x, UNARY)}", x.type, prec=UNARY, amb=x.amb, pure=x.pure)
        if isinstance(node.op, ast.Invert) and x.type == INT:
            return C(f"!{par(x, UNARY)}", INT, prec=UNARY, amb=x.amb, pure=x.pure)
        self.fail(node, "this operator has no plain Rust form here")

    def e_BoolOp(self, node: ast.BoolOp) -> C:
        vals = [self.expr(v) for v in node.values]
        if not all(v.type == BOOL for v in vals):
            self.fail(node, "`and`/`or` on values that are not bools returns one of the values; "
                            "that has no plain Rust form here")
        sym, prec = (" && ", AND) if isinstance(node.op, ast.And) else (" || ", OR)
        return C(sym.join(par(v, prec + 1) for v in vals), BOOL, prec=prec, pure=all(v.pure for v in vals))

    def e_BinOp(self, node: ast.BinOp) -> C:
        t = self.ty(node)
        if t == STR and isinstance(node.op, ast.Add):
            return self.concat(node)
        left, right = self.expr(node.left), self.expr(node.right)
        return self.binop(node, left, right)

    def concat(self, node: ast.BinOp) -> C:
        parts: list[ast.expr] = []

        def flat(n):
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add) and self.types.get(n) == STR:
                flat(n.left)
                flat(n.right)
            else:
                parts.append(n)

        flat(node)
        fmt, args = "", []
        for p in parts:
            s = const_str(p)
            if s is not None:
                fmt += fmt_text(s)
            elif isinstance(p, ast.JoinedStr):
                f2, a2 = self.format_parts(p)
                fmt += f2
                args += a2
            else:
                c = self.expr(p)
                fmt += "{}"
                args.append(c.code)
        return C(f"format!({self.fmt_call(fmt, args)})", STR, pure=True)

    def binop(self, node, left: C, right: C) -> C:
        op = type(node.op)
        lt, rt = left.type, right.type
        pure = left.pure and right.pure
        if lt == rt == BOOL and op in (ast.BitAnd, ast.BitOr, ast.BitXor):
            sym, prec = {ast.BitAnd: ("&", BAND), ast.BitOr: ("|", BOR), ast.BitXor: ("^", BXOR)}[op]
            return C(f"{par(left, prec)} {sym} {par(right, prec + 1)}", BOOL, prec=prec, pure=pure)
        if lt == INT and rt == INT:
            return self.int_binop(node, op, left, right, pure)
        if lt in (INT, FLOAT) and rt in (INT, FLOAT):
            a = C(self.to_float(left), FLOAT, prec=left.prec if lt == FLOAT else CAST,
                  lit=left.lit and lt == FLOAT)
            b = C(self.to_float(right), FLOAT, prec=right.prec if rt == FLOAT else CAST,
                  lit=right.lit and rt == FLOAT)
            if lt == INT and left.lit:
                a = C(a.code, FLOAT, lit=True, prec=UNARY if a.code.startswith("-") else ATOM)
            if rt == INT and right.lit:
                b = C(b.code, FLOAT, lit=True, prec=UNARY if b.code.startswith("-") else ATOM)
            if op in (ast.Add, ast.Sub, ast.Mult):
                sym, prec = {ast.Add: ("+", ADD), ast.Sub: ("-", ADD), ast.Mult: ("*", MUL)}[op]
                return C(f"{par(a, prec)} {sym} {par(b, prec + 1)}", FLOAT, prec=prec, pure=pure)
            if op is ast.Div:
                if b.lit and b.code not in ("0.0", "-0.0") and "NAN" not in b.code:
                    return C(f"{par(a, MUL)} / {par(b, MUL + 1)}", FLOAT, prec=MUL, pure=pure)
                return C(f"{self.need('div')}({a.code}, {b.code})", FLOAT, pure=pure)
            if op is ast.FloorDiv:
                return C(f"{self.need('floor_div_f')}({a.code}, {b.code})", FLOAT, pure=pure)
            if op is ast.Mod:
                return C(f"{self.need('mod_f')}({a.code}, {b.code})", FLOAT, pure=pure)
            if op is ast.Pow:
                return C(f"{self.need('pow_f')}({a.code}, {b.code})", FLOAT, pure=pure)
        if op is ast.Mult and {lt, rt} == {STR, INT}:
            s, n = (left, right) if lt == STR else (right, left)
            if lt != STR and not (left.pure and right.pure):
                self.fail(node, "write the string first: s * n")
            return C(f"{self.recv_str(s)}.repeat({self.count(n)})", STR, pure=pure)
        if isinstance(lt, ListT) and op is ast.Mult and rt == INT:
            if len(getattr(node.left, "elts", [])) == 1 and isinstance(node.left, ast.List):
                item = self.expr(node.left.elts[0])
                if shares(item.type):
                    self.fail(node, "[x] * n repeats one shared object in Python")
                return C(f"vec![{self.own(item, node.left.elts[0])}; {self.count(right)}]", lt, amb=item.amb,
                         pure=pure)
            return C(f"{par(left, ATOM)}.repeat({self.count(right)})", lt, pure=pure)
        if isinstance(lt, ListT) and lt == rt and op is ast.Add:
            if shares(lt.item):
                self.fail(node, "joining lists of lists or objects shares the items in Python")
            if left.kind == "val":
                second = self.own(right, node.right) if right.kind == "val" else right.code + ".clone()"
                return C(f"[{left.code}, {second}].concat()", lt, pure=pure)
            return C(f"[{self.borrow(left) if left.kind != 'ref' else left.code}, {self.borrow(right)}].concat()",
                     lt, pure=pure)
        self.fail(node, f"the operator {op.__name__} between {lt} and {rt} has no plain Rust form here")

    def recv_str(self, s: C) -> str:
        if s.kind == "char":
            return f"{par(s, ATOM)}.to_string()"
        return par(s, ATOM)

    def count(self, n: C) -> str:
        """A repeat count: Python treats a negative count as 0."""
        if n.kind == "usize":
            return n.code
        if n.nonneg:
            if n.lit:
                return n.code.removesuffix("_i64")
            return f"{par(n, CAST)} as usize"
        return f"{par(n, ATOM)}.max(0) as usize"

    def int_binop(self, node, op, left: C, right: C, pure: bool) -> C:
        # usize stays usize for +, * (cannot go negative); everything else is i64
        if left.kind == "usize" and right.kind == "usize" and op in (ast.Add, ast.Mult):
            sym, prec = ("+", ADD) if op is ast.Add else ("*", MUL)
            return C(f"{par(left, prec)} {sym} {par(right, prec + 1)}", INT, "usize", prec=prec, nonneg=True,
                     pure=pure)
        if (left.kind == "usize" and right.lit and right.nonneg and op in (ast.Add, ast.Mult)) or \
                (right.kind == "usize" and left.lit and left.nonneg and op in (ast.Add, ast.Mult)):
            sym, prec = ("+", ADD) if op is ast.Add else ("*", MUL)
            return C(f"{par(left, prec)} {sym} {par(right, prec + 1)}", INT, "usize", prec=prec, nonneg=True,
                     pure=pure)
        left, right = self.to_i64(left), self.to_i64(right)
        amb = left.amb and right.amb
        if amb and op not in (ast.Pow, ast.LShift, ast.RShift):
            left = self.suffixed(left) if left.lit else left
        nonneg = left.nonneg and right.nonneg
        simple = {ast.Add: ("+", ADD), ast.Sub: ("-", ADD), ast.Mult: ("*", MUL), ast.BitAnd: ("&", BAND),
                  ast.BitOr: ("|", BOR), ast.BitXor: ("^", BXOR)}
        if op in simple:
            sym, prec = simple[op]
            return C(f"{par(left, prec)} {sym} {par(right, prec + 1)}", INT, prec=prec,
                     nonneg=nonneg and op in (ast.Add, ast.Mult, ast.BitAnd, ast.BitOr),
                     pure=pure)
        k = const_int(node.right) if hasattr(node, "right") else None
        if op in (ast.FloorDiv, ast.Mod):
            if right.lit and k is not None and k > 0:
                if left.nonneg:
                    sym = "/" if op is ast.FloorDiv else "%"
                    return C(f"{par(left, MUL)} {sym} {par(right, MUL + 1)}", INT, prec=MUL, nonneg=True, pure=pure)
                m = "div_euclid" if op is ast.FloorDiv else "rem_euclid"
                return C(f"{self.recv(left)}.{m}({right.code})", INT, nonneg=op is ast.Mod, pure=pure)
            f = self.need("floor_div" if op is ast.FloorDiv else "py_mod")
            return C(f"{f}({left.code}, {right.code})", INT, pure=pure)
        if op is ast.Div:
            return C(f"{self.need('div_ints')}({left.code}, {right.code})", FLOAT, pure=pure)
        if op is ast.Pow:
            if k is None:
                self.fail(node, "int ** int needs a constant exponent")
            if k >= 0:
                return C(f"{self.recv(left)}.pow({k})", INT, pure=pure, nonneg=left.nonneg or k % 2 == 0)
            return C(f"{self.need('pow_f')}({self.to_float(left)}, {float_lit(float(k))})", FLOAT, pure=pure)
        if op is ast.RShift and k is not None and k >= 0:
            # Python's >> by 64 or more gives 0 or -1, as >> 63 does.
            left = self.suffixed(left)
            return C(f"{par(left, SHIFT)} >> {min(k, 63)}", INT, prec=SHIFT, nonneg=left.nonneg, pure=pure)
        if op is ast.LShift and k is not None and 0 <= k < 63:
            return C(f"{self.recv(left)}.checked_mul(1 << {k}).expect(\"py2rs: stopped: integer overflow\")", INT,
                     pure=pure)
        self.fail(node, "this shift has no plain Rust form here")

    def e_Compare(self, node: ast.Compare) -> C:
        if self.b.is_main_guard(node):
            return C("true", BOOL)
        operands = [node.left] + node.comparators
        cs = [self.expr(o) for o in operands]
        if len(node.ops) > 1 and not all(c.pure for c in cs[1:-1]):
            self.fail(node, "a chained comparison with a call in the middle has no plain Rust form here")
        parts = []
        for i, op in enumerate(node.ops):
            parts.append(self.compare(op, cs[i], cs[i + 1], operands[i], operands[i + 1], node))
        if len(parts) == 1:
            return C(parts[0], BOOL, prec=CMP, pure=all(c.pure for c in cs))
        return C(" && ".join(p if not p.startswith("!") or True else p for p in
                             (f"({p})" if "&&" in p or "||" in p else p for p in parts)), BOOL, prec=AND,
                 pure=all(c.pure for c in cs))

    def compare(self, op, a: C, b: C, an, bn, node) -> str:
        if isinstance(op, (ast.In, ast.NotIn)):
            code = self.membership(a, b, an, bn, node)
            return code if isinstance(op, ast.In) else f"!{code}" if code.startswith(("!", "(")) is False and \
                self.is_call_like(code) else f"!({code})"
        if isinstance(op, (ast.Is, ast.IsNot)):
            self.fail(node, "`is` has no plain Rust form")
        sym = CMP_OPS[type(op)]
        at, bt = a.type, b.type
        if at == INT and bt == INT:
            if a.kind == "usize" and b.kind == "usize":
                return f"{par(a, CMP + 1)} {sym} {par(b, CMP + 1)}"
            if a.kind == "usize" and b.lit and b.nonneg:
                return f"{par(a, CMP + 1)} {sym} {b.code.removesuffix('_i64')}"
            if b.kind == "usize" and a.lit and a.nonneg:
                return f"{a.code.removesuffix('_i64')} {sym} {par(b, CMP + 1)}"
            a, b = self.to_i64(a), self.to_i64(b)
            if a.amb and b.amb:
                a = self.suffixed(a)
            return f"{self.cmp_left(a)} {sym} {par(b, CMP + 1)}"
        if {at, bt} <= {INT, FLOAT}:
            if at == INT and not (a.lit and abs(int(a.code.removesuffix('_i64').replace('_', ''))) <= 2 ** 53) \
                    and not a.kind == "usize":
                self.fail(node, "comparing an int with a float exactly has no plain Rust form here")
            if bt == INT and not (b.lit and abs(int(b.code.removesuffix('_i64').replace('_', ''))) <= 2 ** 53) \
                    and not b.kind == "usize":
                self.fail(node, "comparing an int with a float exactly has no plain Rust form here")
            ac = C(self.to_float(a), FLOAT, prec=a.prec if at == FLOAT else CAST, cast=at == INT and not a.lit)
            bc = C(self.to_float(b), FLOAT, prec=b.prec if bt == FLOAT else CAST)
            if at == INT and a.lit:
                ac = C(ac.code, FLOAT, prec=UNARY if ac.code.startswith("-") else ATOM)
            if bt == INT and b.lit:
                bc = C(bc.code, FLOAT, prec=UNARY if bc.code.startswith("-") else ATOM)
            return f"{self.cmp_left(ac)} {sym} {par(bc, CMP + 1)}"
        if at != bt:
            self.fail(node, f"comparing {at} with {bt} has no plain Rust form here")
        if at == BOOL:
            if sym not in ("==", "!="):
                self.fail(node, "ordering bools has no plain Rust form here")
            return f"{par(a, CMP + 1)} {sym} {par(b, CMP + 1)}"
        if at == STR:
            return self.str_compare(sym, a, b)
        if isinstance(at, ClassT):
            if sym not in ("==", "!=") or not self.b.classes[at.name].dataclass:
                self.fail(node, f"comparing {at} objects has no plain Rust form here")
            info = self.b.classes[at.name]
            if any(has_float(t) or isinstance(t, ClassT) for t in info.fields.values()):
                self.fail(node, "comparing objects with float fields has no plain Rust form (NaN)")
            self.eq_classes.add(at.name)
        elif has_float(at) and sym in ("==", "!="):
            self.fail(node, "comparing containers of floats has no plain Rust form (NaN is equal to itself there)")
        elif has_float(at):
            self.fail(node, "ordering containers of floats has no plain Rust form here")
        if sym not in ("==", "!=") and not isinstance(at, (ListT, TupleT)):
            self.fail(node, f"ordering {at} values has no plain Rust form here")
        refs = ("ref", "mutref")
        if a.kind in refs and b.kind not in refs:
            return f"*{par(a, UNARY)} {sym} {par(b, CMP + 1)}"
        if b.kind in refs and a.kind not in refs:
            return f"{par(a, CMP + 1)} {sym} *{par(b, UNARY)}"
        return f"{par(a, CMP + 1)} {sym} {par(b, CMP + 1)}"

    @staticmethod
    def is_call_like(code: str) -> bool:
        return code.endswith(")") and not code.startswith("(")

    def cmp_left(self, c: C) -> str:
        if c.cast or c.code.endswith(" as i64") or c.code.endswith(" as f64") or c.code.endswith(" as usize"):
            return f"({c.code})"
        return par(c, CMP + 1)

    def str_compare(self, sym: str, a: C, b: C) -> str:
        # char vs one-letter literal: compare chars
        if a.kind == "char" or b.kind == "char":
            ca = self.char_operand(a)
            cb = self.char_operand(b)
            if ca is not None and cb is not None:
                return f"{ca} {sym} {cb}"
            a = C(self.own(a), STR) if a.kind == "char" else a
            b = C(self.own(b), STR) if b.kind == "char" else b
        ka, kb = a.kind, b.kind
        # String == String, &str == String, String == &str, &String == &str all work;
        # &String vs String does not.
        if ka == "ref" and kb in ("place", "val"):
            return f"*{par(a, UNARY)} {sym} {par(b, CMP + 1)}"
        if kb == "ref" and ka in ("place", "val"):
            return f"{par(a, CMP + 1)} {sym} *{par(b, UNARY)}"
        if ka == "str" and kb == "str" and not (a.code.startswith('"') or b.code.startswith('"')):
            return f"{par(a, CMP + 1)} {sym} {par(b, CMP + 1)}"
        return f"{par(a, CMP + 1)} {sym} {par(b, CMP + 1)}"

    def char_operand(self, c: C) -> str | None:
        if c.kind == "char":
            return par(c, CMP + 1)
        if c.kind == "str" and c.code.startswith('"'):
            text = c.code[1:-1]
            value = None
            try:
                value = ast.literal_eval(c.code)
            except Exception:
                return None
            if isinstance(value, str) and len(value) == 1:
                ch = {"'": "\\'", "\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r"}.get(value, value)
                if ord(value) < 0x20 or ord(value) == 0x7F:
                    ch = f"\\u{{{ord(value):x}}}"
                return f"'{ch}'"
            del text
        return None

    def membership(self, item: C, container: C, item_node, cont_node, node) -> str:
        ct = container.type
        if ct == STR:
            if item.kind == "char":
                return f"{self.recv_str(container)}.contains({item.code})"
            ch = self.char_operand(item)
            if ch is not None:
                return f"{self.recv_str(container)}.contains({ch})"
            return f"{self.recv_str(container)}.contains({self.str_ref(item)})"
        if isinstance(ct, ListT):
            if has_float(ct.item):
                self.fail(node, "`in` on floats has no plain Rust form (NaN)")
            return f"{par(container, ATOM)}.contains({self.item_ref(item, ct.item)})"
        if isinstance(ct, DictT):
            return f"{par(container, ATOM)}.contains_key({self.key_ref(item)})"
        if isinstance(ct, SetT):
            return f"{par(container, ATOM)}.contains({self.key_ref(item)})"
        if isinstance(ct, TupleT) and all(t == item.type for t in ct.items) and item.pure:
            n = len(ct.items)
            if container.kind == "val" and isinstance(cont_node, ast.Tuple):
                vals = [self.expr(e) for e in cont_node.elts]
                return "(" + " || ".join(self.compare(ast.Eq(), item, v, item_node, e, node)
                                         for v, e in zip(vals, cont_node.elts)) + ")"
            del n
        self.fail(node, f"`in` on a {ct} has no plain Rust form here")

    def item_ref(self, item: C, t: Type) -> str:
        """&T for Vec<T>::contains."""
        if t == STR:
            if item.kind in ("place", "ref"):
                return item.code if item.kind == "ref" else f"&{item.code}"
            return f"&{self.own(item)}"
        if t.copy:
            if item.kind == "ref":
                return item.code
            return f"&{par(C(self.own(item), t, prec=item.prec if item.kind != 'usize' else CAST), UNARY)}"
        return self.borrow(item)

    def e_Subscript(self, node: ast.Subscript) -> C:
        obj = self.expr(node.value)
        t = obj.type
        if isinstance(node.slice, ast.Slice):
            return self.slice(node, obj)
        if isinstance(t, TupleT):
            k = const_int(node.slice)
            k %= len(t.items)
            if obj.kind == "ref":
                return C(f"{par(obj, ATOM)}.{k}", t.items[k], "place" if t.items[k].copy else "ref")
            return C(f"{par(obj, ATOM)}.{k}", t.items[k], "place" if obj.kind != "val" else "val"
                     if t.items[k].copy else "place")
        if isinstance(t, ListT):
            i = self.index_code(node.slice, obj)
            return C(f"{par(obj, ATOM)}[{i}]", t.item, "place")
        if isinstance(t, DictT):
            k = self.expr(node.slice)
            return C(f"{par(obj, ATOM)}[{self.key_ref(k)}]", t.value, "place")
        if t == STR:
            i = self.expr(node.slice)
            if i.lit and i.nonneg:
                return C(f"{par(obj, ATOM)}.chars().nth({i.code.removesuffix('_i64')}).expect(\"IndexError: "
                         f"string index out of range\")", STR, "char")
            if i.kind == "usize" or i.nonneg:
                return C(f"{par(obj, ATOM)}.chars().nth({self.as_usize(i)}).expect(\"IndexError: "
                         f"string index out of range\")", STR, "char")
            self.fail(node, "a string index that may be negative has no plain Rust form here")
        self.fail(node, f"indexing a {t} has no plain Rust form here")

    def as_usize(self, i: C) -> str:
        if i.kind == "usize":
            return i.code
        if i.lit:
            return i.code.removesuffix("_i64")
        return f"{par(i, CAST)} as usize"

    def is_swap(self, target: ast.Tuple, value: ast.expr) -> bool:
        """`xs[i], xs[j] = xs[j], xs[i]` on a list, with indexes that call nothing."""
        if not (isinstance(value, ast.Tuple) and len(target.elts) == len(value.elts) == 2):
            return False
        a, b = target.elts
        subs = [a, b, *value.elts]
        if not all(isinstance(x, ast.Subscript) and not isinstance(x.slice, ast.Slice) for x in subs):
            return False
        if not isinstance(self.types.get(a.value), ListT):
            return False
        same = ast.unparse(a.value) == ast.unparse(b.value)
        crossed = ast.unparse(a) == ast.unparse(value.elts[1]) and ast.unparse(b) == ast.unparse(value.elts[0])
        calls = any(isinstance(n, ast.Call) for x in subs for n in ast.walk(x))
        return same and crossed and not calls

    def index_code(self, idx_node: ast.expr, obj: C) -> str:
        """A usize index into a Vec, with Python's negative indexes."""
        k = const_int(idx_node)
        if k is not None and k < 0:
            if not obj.pure or not (obj.code.isidentifier() or obj.code.startswith("self.")):
                self.fail(idx_node, "a negative index into this expression has no plain Rust form here")
            return f"{par(obj, ATOM)}.len() - {-k}"
        i = self.expr(idx_node)
        if i.kind == "usize":
            return i.code
        if i.nonneg:
            return self.as_usize(i)
        return f"{self.need('index')}({self.int_code(i)}, {par(obj, ATOM)}.len())"

    def slice(self, node: ast.Subscript, obj: C) -> C:
        sl = node.slice
        t = obj.type
        lo = const_int(sl.lower) if sl.lower is not None else 0
        hi = const_int(sl.upper) if sl.upper is not None else None
        step = const_int(sl.step) if sl.step is not None else 1
        ok = lo is not None and lo >= 0 and (sl.upper is None or (hi is not None and hi >= 0)) and step in (1, -1) \
            and (step == 1 or (sl.lower is None and sl.upper is None))
        if not ok:
            self.fail(node, "this slice has no plain Rust form here (only constant, non-negative bounds and [::-1])")
        if t == STR:
            code = f"{self.recv_str(obj)}.chars()"
            if step == -1:
                code += ".rev()"
            if lo:
                code += f".skip({lo})"
            if hi is not None:
                code += f".take({max(hi - lo, 0)})"
            return C(f"{code}.collect::<String>()", STR)
        if isinstance(t, ListT):
            it = self.slice_iter(node)
            if shares(t.item):
                self.fail(node, "a slice of a list of lists or objects shares the items in Python")
            code = it.code + (".copied()" if t.item.copy else ".cloned()")
            return C(f"{code}.collect::<Vec<{rust_type(t.item)}>>()", t)
        self.fail(node, f"slicing a {t} has no plain Rust form here")

    # ------------------------------------------------------------ f-strings and print

    def e_JoinedStr(self, node: ast.JoinedStr) -> C:
        fmt, args = self.format_parts(node)
        if not args:
            return C(f"{rust_str(ast.literal_eval(chr(34) + fmt + chr(34)) if False else '')}", STR) \
                if False else C(f"format!({self.fmt_call(fmt, args)})", STR)
        return C(f"format!({self.fmt_call(fmt, args)})", STR)

    def fmt_call(self, fmt: str, args: list[str]) -> str:
        if not args:
            return f'"{fmt}"'
        return f'"{fmt}", ' + ", ".join(args)

    def format_parts(self, node: ast.expr) -> tuple[str, list[str]]:
        """A format string and its arguments for a str expression."""
        s = const_str(node)
        if s is not None:
            return fmt_text(s), []
        if isinstance(node, ast.JoinedStr):
            fmt, args = "", []
            for part in node.values:
                if isinstance(part, ast.Constant):
                    fmt += fmt_text(part.value)
                else:
                    f, a = self.format_value(part)
                    fmt += f
                    args += a
            return fmt, args
        c = self.expr(node)
        spec, arg = self.display(c, node)
        return self.placeholder(spec, arg)

    def placeholder(self, spec: str, arg: str) -> tuple[str, list[str]]:
        if is_ident(arg):
            return "{" + arg + spec + "}", []
        return "{" + spec + "}", [arg]

    def display(self, c: C, node) -> tuple[str, str]:
        """How `{}` shows a value the way Python's str() does: (spec, arg)."""
        t = c.type
        if t in (INT, STR):
            if c.kind == "ref" and t == INT:
                return "", f"*{par(c, UNARY)}"
            return "", c.code
        if t == FLOAT:
            return "", f"{self.need('fmt_float')}({c.code})"
        if t == BOOL:
            return "", f'if {c.code} {{ "True" }} else {{ "False" }}'
        if isinstance(t, ClassT):
            self.check_printable(t, node, repr_=False)
            self.displayed.add(t.name)
            return "", c.code
        if all_int(t):
            return ":?", c.code
        return "", self.repr_code(c, node)

    def repr_code(self, c: C, node) -> str:
        t = c.type
        if t == STR:
            return f"{self.need('repr_str')}({self.str_ref(c)})"
        if all_int(t):
            return f"format!(\"{{:?}}\", {c.code})"
        if t == INT:
            return c.code
        self.check_printable(t, node, repr_=True)
        if t == FLOAT:
            return f"{self.need('fmt_float')}({c.code})"
        if t == BOOL:
            return f"if {par(c, CMP)} {{ \"True\" }} else {{ \"False\" }}"
        self.need("Repr")
        return f"{par(c, ATOM)}.repr()"

    def check_printable(self, t: Type, node, repr_: bool) -> None:
        if isinstance(t, (DictT, SetT)):
            self.fail(node, "printing a dict or set shows its order, which Rust's HashMap and HashSet do not keep")
        if isinstance(t, ClassT):
            info = self.b.classes[t.name]
            if repr_:
                if "__str__" in info.methods and "__repr__" not in info.methods and not info.dataclass:
                    self.fail(node, f"repr() of {t.name} has no plain Rust form here")
                if "__str__" in info.methods and ("__repr__" in info.methods or info.dataclass):
                    self.fail(node, f"{t.name} prints differently with str() and repr()")
                self.repr_classes.add(t.name)
            for ft in info.fields.values():
                self.check_printable(ft, node, True)
        if isinstance(t, (ListT,)):
            self.check_printable(t.item, node, True)
        if isinstance(t, TupleT):
            for x in t.items:
                self.check_printable(x, node, True)

    def format_value(self, part: ast.FormattedValue) -> tuple[str, list[str]]:
        c = self.expr(part.value)
        conv = part.conversion
        if conv == ord("r"):
            return self.placeholder("", self.repr_code(c, part))
        if part.format_spec is None:
            spec, arg = self.display(c, part)
            return self.placeholder(spec, arg)
        spec = "".join(p.value for p in part.format_spec.values)
        parsed = parse_spec(spec)
        if parsed is None:
            self.fail(part, f"the format spec {spec!r} has no plain Rust form here")
        fill, align, sign, zero, width, grouping, precision, kind = parsed
        t = c.type
        if (grouping and (zero or kind not in ("", "d", "f"))) or sign == " " or align == "=" \
                or kind in ("%", "x", "X", "o", "b") and t != INT:
            self.fail(part, f"the format spec {spec!r} has no plain Rust form here")
        if fill and fill in "{}":
            self.fail(part, "a { or } fill has no plain Rust form here")
        w = str(width) if width is not None else ""
        if t == STR:
            if kind not in ("", "s") or zero or sign:
                self.fail(part, f"the format spec {spec!r} has no plain Rust form here")
            p = f".{precision}" if precision is not None else ""
            rs = f"{fill}{align}" if align else ""
            return self.placeholder(f":{rs}{w}{p}", c.code)
        if t == INT and kind in ("", "d", "x", "X", "o", "b"):
            if kind in ("x", "X", "o", "b") and not c.nonneg:
                self.fail(part, "hex, octal and binary of a negative number differ between Python and Rust")
            if sign == "-":
                sign = ""
            rs = f"{fill}{align or '>'}" if (fill or align) else ""
            z = "0" if zero and not fill and not align else ""
            if zero and (fill or align):
                rs = f"{fill or '0'}{align or '>'}"
            k = {"": "", "d": "", "x": "x", "X": "X", "o": "o", "b": "b"}[kind]
            arg = c.code if c.kind != "ref" else f"*{par(c, UNARY)}"
            if grouping:
                if sign:
                    self.fail(part, f"the format spec {spec!r} has no plain Rust form here")
                arg = f"{self.need('grouped')}({self.recv(self.to_i64(c))}.to_string(), '{grouping}')"
                return self.placeholder(f":{fill}{align or '>'}{w}" if w else "", arg)
            return self.placeholder(f":{rs}{sign}{z}{w}{k}", arg)
        if t in (INT, FLOAT) and kind in ("f", "F", ""):
            if kind == "" and precision is not None:
                self.fail(part, f"the format spec {spec!r} has no plain Rust form here")
            if sign or zero or kind == "F":
                self.fail(part, f"the format spec {spec!r} has no plain Rust form here")
            x = self.to_float(c) if t == INT else c.code
            if kind == "":
                if grouping:
                    self.fail(part, f"the format spec {spec!r} has no plain Rust form here")
                arg = f"{self.need('fmt_float')}({x})"
            else:
                arg = f"{self.need('fixed')}({x}, {6 if precision is None else precision})"
                if grouping:
                    arg = f"{self.need('grouped')}({arg}, '{grouping}')"
            rs = f"{fill}{align or '>'}" if (fill or align or w) else ""
            return self.placeholder(f":{rs}{w}" if (rs or w) else "", arg)
        self.fail(part, f"the format spec {spec!r} has no plain Rust form here")

    def print_call(self, node: ast.Call) -> str:
        sep, end = " ", "\n"
        for kw in node.keywords:
            v = const_str(kw.value)
            if kw.arg not in ("sep", "end") or v is None:
                self.fail(node, "print() with these arguments has no plain Rust form here")
            if kw.arg == "sep":
                sep = v
            else:
                end = v
        fmt, args = "", []
        for i, a in enumerate(node.args):
            if i:
                fmt += fmt_text(sep)
            f, aa = self.format_parts(a)
            fmt += f
            args += aa
        if end == "\n":
            if not fmt:
                return "println!()"
            return f"println!({self.fmt_call(fmt, args)})"
        return f"print!({self.fmt_call(fmt + fmt_text(end), args)})"

    # ------------------------------------------------------------ calls

    def e_Call(self, node: ast.Call) -> C:
        f = node.func
        if isinstance(f, ast.Name):
            name = f.id
            if name in self.b.functions and name not in self.fn.vars:
                return self.call_function(node, ("f", name))
            if name in self.b.classes:
                return self.construct(node, self.b.classes[name])
            if name in self.b.from_math:
                return self.math(self.b.from_math[name], node)
            if self.b.is_builtin(name):
                m = getattr(self, "b_" + name, None)
                if m is None:
                    self.fail(node, f"{name}() has no plain Rust form here")
                return m(node)
        if isinstance(f, ast.Attribute):
            if isinstance(f.value, ast.Name) and f.value.id == self.b.math_alias and f.value.id not in self.fn.vars:
                return self.math(f.attr, node)
            obj = self.expr(f.value)
            return self.method(obj, f.attr, node)
        self.fail(node, "this call has no plain Rust form here")

    def call_args(self, node: ast.Call, sig: Sig, key: tuple) -> list[str]:
        mp = self.mut_params.get(key, set())
        given: dict[str, ast.expr] = {}
        for p, a in zip(sig.params, node.args):
            given[p.name] = a
        for kw in node.keywords:
            given[kw.arg] = kw.value
        out = []
        mut_roots = set()
        for p in sig.params:
            a = given.get(p.name)
            if a is None:
                c = self.expr(p.default)
            else:
                c = self.expr(a)
            if p.type == STR:
                out.append(self.str_ref(c))
            elif is_container(p.type):
                if p.name in mp:
                    out.append(self.mborrow(c, a))
                    mut_roots.add(root(a))
                else:
                    out.append(self.borrow(c))
            else:
                out.append(self.own(c, a))
        if mut_roots - {None}:
            for p in sig.params:
                a = given.get(p.name)
                if a is not None and p.name not in mp and any(isinstance(n, ast.Name) and n.id in mut_roots
                                                              for n in ast.walk(a)):
                    self.fail(node, "this call changes a list that it also passes in another argument")
        return out

    def call_function(self, node: ast.Call, key: tuple) -> C:
        sig = self.all_fns[key][0]
        args = self.call_args(node, sig, key)
        name = self.fn_ident(sig.name)
        return C(f"{name}({', '.join(args)})", sig.ret, pure=False)

    def construct(self, node: ast.Call, info: ClassInfo) -> C:
        if info.dataclass:
            given: dict[str, tuple[C, ast.expr]] = {}
            order = []
            fields = list(info.fields)
            for f, a in zip(fields, node.args):
                given[f] = (self.expr(a), a)
                order.append(f)
            for kw in node.keywords:
                given[kw.arg] = (self.expr(kw.value), kw.value)
                order.append(kw.arg)
            for f in fields:
                if f not in given:
                    d = info.defaults[f]
                    given[f] = (self.expr(d), d)
                    order.append(f)
            parts = []
            for f in order:
                c, a = given[f]
                v = self.own(c, a)
                fi = self.b.member_ident(f)
                parts.append(fi if v == fi else f"{fi}: {v}")
            return C(f"{info.rust} {{ {', '.join(parts)} }}", info.type, pure=all(given[f][0].pure for f in order))
        sig = info.methods.get("__init__")
        if sig is None:
            self.fail(node, f"{info.name} has no __init__")
        args = self.call_args(node, sig, ("m", info.name, "__init__"))
        return C(f"{info.rust}::new({', '.join(args)})", info.type, pure=False)

    def math(self, name: str, node: ast.Call) -> C:
        args = [self.expr(a) for a in node.args]
        x = args[0] if args else None
        if name == "sqrt":
            return C(f"{self.need('sqrt')}({self.to_float(x)})", FLOAT, pure=x.pure)
        if name in ("floor", "ceil"):
            if x.type == INT:
                return x
            return C(f"{self.need('to_int')}({self.recv(x)}.{name}())", INT, pure=x.pure)
        if name == "fabs":
            return C(f"{self.recv(C(self.to_float(x), FLOAT, prec=x.prec if x.type == FLOAT else CAST))}.abs()",
                     FLOAT, pure=x.pure)
        if name in ("isnan", "isinf", "isfinite"):
            m = {"isnan": "is_nan", "isinf": "is_infinite", "isfinite": "is_finite"}[name]
            return C(f"{self.recv(x)}.{m}()", BOOL, pure=x.pure)
        self.fail(node, f"math.{name} has no plain Rust form here")

    def method(self, obj: C, name: str, node: ast.Call) -> C:
        t = obj.type
        if isinstance(t, ClassT):
            key = ("m", t.name, name)
            sig = self.all_fns[key][0]
            cargs = self.call_args(node, sig, key)
            if key in self.mut_self and obj.kind == "ref":
                self.fail(node, "this method changes an object that is only borrowed here")
            return C(f"{par(obj, ATOM)}.{self.b.member_ident(name)}({', '.join(cargs)})", sig.ret, pure=False)
        if t == STR:
            return self.str_method(obj, name, node)
        if isinstance(t, ListT):
            return self.list_method(obj, name, node)
        if isinstance(t, DictT):
            return self.dict_method(obj, name, node)
        if isinstance(t, SetT):
            return self.set_method(obj, name, node)
        self.fail(node, f".{name}() on a {t} has no plain Rust form here")

    def literal_text(self, node: ast.expr) -> str | None:
        """The value of a str expression known at translation time."""
        s = const_str(node)
        if s is not None:
            return s
        if isinstance(node, ast.Name):
            if node.id in self.b.consts and self.b.consts[node.id][0] == STR:
                stmt = next((x for x in self.tree.body if self.b.const_name(x) == node.id), None)
                return const_str(stmt.value) if stmt is not None else None
            rs = self.fn.refs.get(node.id, [])
            stores = [r for r in rs if r.ctx in ("store", "aug")]
            if len(stores) == 1 and isinstance(stores[0].stmt, (ast.Assign, ast.AnnAssign)):
                return const_str(stores[0].stmt.value)
        return None

    def plain_space(self, node: ast.expr) -> bool:
        """Rust's whitespace is Python's for this text (no U+001C..U+001F)."""
        text = self.literal_text(node)
        return text is not None and not any("\x1c" <= ch <= "\x1f" for ch in text)

    def split_iter(self, node: ast.Call) -> str:
        obj = self.expr(node.func.value)
        r = self.recv_str(obj)
        if node.keywords or len(node.args) > 1:
            self.fail(node, "split() with maxsplit has no plain Rust form here")
        if not node.args:
            if self.plain_space(node.func.value):
                return f"{r}.split_whitespace()"
            return f"{r}.split({self.need('is_space')}).filter(|w| !w.is_empty())"
        sep = const_str(node.args[0])
        if not sep:
            self.fail(node, "split() with a separator that is not a constant has no plain Rust form here")
        return f"{r}.split({rust_str(sep)})"

    def str_method(self, obj: C, name: str, node: ast.Call) -> C:
        if name == "join" and len(node.args) == 1 and isinstance(node.args[0], (ast.GeneratorExp, ast.ListComp)):
            it = self.comp_iter(node.args[0])
            return C(f"{it}.collect::<Vec<String>>().join({self.str_ref(obj)})", STR, pure=False)
        args = [self.expr(a) for a in node.args]
        r = self.recv_str(obj)
        pure = obj.pure and all(a.pure for a in args)
        if node.keywords:
            self.fail(node, f"str.{name}() with keyword arguments has no plain Rust form here")
        if name in ("upper", "lower") and not args:
            m = "to_uppercase" if name == "upper" else "to_lowercase"
            return C(f"{r}.{m}()", STR, pure=pure)
        if name in ("strip", "lstrip", "rstrip") and not args:
            m = {"strip": "trim", "lstrip": "trim_start", "rstrip": "trim_end"}[name]
            if self.plain_space(node.func.value):
                return C(f"{r}.{m}()", STR, "str", pure=pure)
            m = {"strip": "trim_matches", "lstrip": "trim_start_matches", "rstrip": "trim_end_matches"}[name]
            return C(f"{r}.{m}({self.need('is_space')})", STR, "str", pure=pure)
        if name == "split":
            it = self.split_iter(node)
            return C(f"{it}.map(String::from).collect::<Vec<String>>()", ListT(STR), pure=pure)
        if name == "join" and len(node.args) == 1:
            src = node.args[0]
            st = self.ty(src)
            if isinstance(src, (ast.GeneratorExp, ast.ListComp)):
                it = self.comp_iter(src)
                return C(f"{it}.collect::<Vec<String>>().join({self.str_ref(obj)})", STR, pure=pure)
            if isinstance(st, ListT) and st.item == STR:
                return C(f"{par(args[0], ATOM)}.join({self.str_ref(obj)})", STR, pure=pure)
            self.fail(node, "join() of this has no plain Rust form here")
        if name in ("startswith", "endswith") and len(args) == 1 and args[0].type == STR:
            m = "starts_with" if name == "startswith" else "ends_with"
            return C(f"{r}.{m}({self.pattern_arg(args[0])})", BOOL, pure=pure)
        if name == "replace" and len(args) == 2:
            return C(f"{r}.replace({self.pattern_arg(args[0])}, {self.str_ref(args[1])})", STR, pure=pure)
        if name == "count" and len(args) == 1:
            return C(f"{r}.matches({self.pattern_arg(args[0])}).count() as i64", INT, prec=CAST, cast=True,
                     nonneg=True, pure=pure)
        self.fail(node, f"str.{name}() has no plain Rust form here")

    def pattern_arg(self, c: C) -> str:
        ch = self.char_operand(c)
        if ch is not None:
            return ch
        if c.kind == "char":
            return c.code
        return self.str_ref(c)

    def list_method(self, obj: C, name: str, node: ast.Call) -> C:
        t = obj.type
        a = node.args
        o = par(obj, ATOM)
        if name == "append" and len(a) == 1:
            c = self.expr(a[0])
            return C(f"{o}.push({self.own(c, a[0])})", NONE, pure=False)
        if name == "extend" and len(a) == 1:
            c = self.expr(a[0])
            if not isinstance(c.type, ListT):
                self.fail(node, "extend() with this has no plain Rust form here")
            if shares(t.item):
                self.fail(node, "extending with lists or objects shares them in Python")
            if root(a[0]) is not None and root(a[0]) == root(node.func.value):
                self.fail(node, "extending a list with itself has no plain Rust form here")
            if c.kind == "val":
                return C(f"{o}.extend({c.code})", NONE, pure=False)
            return C(f"{o}.extend_from_slice({self.borrow(c)})", NONE, pure=False)
        if name == "pop":
            if not a:
                return C(f"{o}.pop().expect(\"IndexError: pop from empty list\")", t.item, pure=False)
            return C(f"{o}.remove({self.index_code(a[0], obj)})", t.item, pure=False)
        if name == "insert" and len(a) == 2:
            k = const_int(a[0])
            c = self.expr(a[1])
            if k == 0:
                return C(f"{o}.insert(0, {self.own(c, a[1])})", NONE, pure=False)
            self.fail(node, "insert() at a position other than 0 has no plain Rust form here "
                            "(Python allows positions past the end)")
        if name in ("sort",):
            return C(self.sort_code(o, t.item, node), NONE, pure=False)
        if name == "reverse" and not a:
            return C(f"{o}.reverse()", NONE, pure=False)
        if name == "clear" and not a:
            return C(f"{o}.clear()", NONE, pure=False)
        if name == "copy" and not a:
            if shares(t.item):
                self.fail(node, "copy() of a list of lists or objects shares the items in Python")
            return C(f"{o}.to_vec()", t, pure=obj.pure)
        if name in ("index", "count", "remove") and len(a) == 1:
            if has_float(t.item):
                self.fail(node, f"list.{name}() of floats has no plain Rust form (NaN)")
            c = self.expr(a[0])
            if not c.pure:
                self.fail(node, f"list.{name}() with a call inside has no plain Rust form here")
            if t.item.copy:
                test = f"|&x| x == {self.own(c)}" if not c.lit else f"|&x| x == {c.code}"
                cmp = f"|x| *x == {self.own(c)}"
            else:
                test = None
                rhs = self.own(c) if c.kind == "val" else "*" + c.code if c.kind == "ref" else c.code
                cmp = f"|x| *x == {rhs}"
            if name == "count":
                if test is not None:
                    return C(f"{o}.iter().filter({cmp}).count() as i64", INT, prec=CAST, cast=True, nonneg=True)
                return C(f"{o}.iter().filter({cmp}).count() as i64", INT, prec=CAST, cast=True, nonneg=True)
            pos = f"{o}.iter().position({cmp}).expect(\"ValueError: the item is not in the list\")"
            if name == "index":
                return C(pos, INT, "usize", nonneg=True)
            return C(f"{o}.remove({pos})", NONE, pure=False)
        self.fail(node, f"list.{name}() has no plain Rust form here")

    def sort_code(self, target: str, item: Type, node: ast.Call, ) -> str:
        key, reverse = None, False
        for kw in node.keywords:
            if kw.arg == "key":
                key = kw.value
            elif kw.arg == "reverse":
                if not isinstance(kw.value, ast.Constant):
                    self.fail(node, "reverse= must be True or False here")
                reverse = bool(kw.value.value)
        if key is None:
            if has_float(item):
                if not item == FLOAT:
                    self.fail(node, "sorting tuples or lists of floats has no plain Rust form here")
                cmp = "b.partial_cmp(a)" if reverse else "a.partial_cmp(b)"
                return f"{target}.sort_by(|a, b| {cmp}.expect(\"py2rs: stopped: sorting a NaN\"))"
            if reverse:
                return f"{target}.sort_by(|a, b| b.cmp(a))"
            return f"{target}.sort()"
        if not isinstance(key, ast.Lambda):
            self.fail(node, "key= that is not a lambda has no plain Rust form here")
        r = root(node.func.value) if isinstance(node.func, ast.Attribute) else None
        if r is not None and any(isinstance(n, ast.Name) and n.id == r for n in ast.walk(key.body)):
            self.fail(node, f"the sort key reads `{r}` while it is being sorted")
        if any(isinstance(n, ast.Call) and self.call_target(n) is not None for n in ast.walk(key.body)):
            self.fail(node, "a sort key that calls a function has no plain Rust form here")
        self.check_key(key, node)
        amp = "&" if item.copy else ""
        typed = self.spelled_type(node.args[0], item, "&") if node.args else ""
        if has_float(self.ty(key.body)):
            if self.ty(key.body) != FLOAT:
                self.fail(node, "a sort key that holds floats has no plain Rust form here")
            an, bn = self.pair_names(key)
            a, b = self.lambda_body(key, an, item), self.lambda_body(key, bn, item)
            cmp = f"{par(b, ATOM)}.partial_cmp(&{par(a, UNARY)})" if reverse else \
                f"{par(a, ATOM)}.partial_cmp(&{par(b, UNARY)})"
            args = f"{amp}{an}{typed}, {amp}{bn}{typed}"
            return f"{target}.sort_by(|{args}| {cmp}.expect(\"py2rs: stopped: sorting a NaN\"))"
        p = self.local_ident(key.args.args[0].arg)
        body = self.lambda_body(key, p, item).code
        if reverse:
            return f"{target}.sort_by_key(|{amp}{p}{typed}| std::cmp::Reverse({body}))"
        return f"{target}.sort_by_key(|{amp}{p}{typed}| {body})"

    @staticmethod
    def spelled_type(src: ast.expr, item: Type, amp: str) -> str:
        """`: &i64` for the closure's argument when the items are literals: Rust would not
        know which number type they are."""
        return f": {amp}{rust_type(item)}" if isinstance(src, (ast.List, ast.BinOp, ast.IfExp)) else ""

    def pair_names(self, lam: ast.Lambda) -> tuple[str, str]:
        """Names for two items to compare, that hide nothing the key reads."""
        param = lam.args.args[0].arg
        read = {self.local_ident(n.id) for n in ast.walk(lam.body) if isinstance(n, ast.Name) and n.id != param}
        read |= {self.b.ident(n.id) for n in ast.walk(lam.body) if isinstance(n, ast.Name) and n.id != param}
        names = []
        for name in ("a", "b"):
            while name in read:
                name += "_"
            names.append(name)
        return names[0], names[1]

    def check_key(self, lam: ast.Lambda, call: ast.Call) -> None:
        """Python calls the key once for every item, even for a single one; Rust's sort and
        reduce do not. A key that can raise an error would hide it."""
        param = lam.args.args[0].arg
        src = call.args[0] if call.args else None
        if isinstance(src, ast.Call) and isinstance(src.func, ast.Attribute) and src.func.attr == "keys":
            src = src.func.value
        own_dict = src.id if isinstance(src, ast.Name) and isinstance(self.ty(src), DictT) else None
        if not self.never_raises(lam.body, param, own_dict):
            self.fail(call, "this key could raise an error, and Rust does not call it for a list of one item")

    def never_raises(self, node: ast.expr, param: str, own_dict: str | None) -> bool:
        def ok(n: ast.expr) -> bool:
            return self.never_raises(n, param, own_dict)

        match node:
            case ast.Constant() | ast.Name():
                return True
            case ast.Attribute(value=v) | ast.UnaryOp(operand=v):
                return ok(v)
            case ast.Tuple(elts=parts) | ast.BoolOp(values=parts):
                return all(map(ok, parts))
            case ast.IfExp(test=a, body=b, orelse=c):
                return ok(a) and ok(b) and ok(c)
            case ast.Compare(left=a, comparators=rest):
                return ok(a) and all(map(ok, rest))
            case ast.BinOp(left=a, op=op, right=b):
                if isinstance(op, (ast.Add, ast.Sub, ast.Mult, ast.BitAnd, ast.BitOr, ast.BitXor)):
                    return ok(a) and ok(b)
                by = isinstance(b, ast.Constant) and type(b.value) in (int, float) and b.value > 0
                return ok(a) and by and (isinstance(op, (ast.Div, ast.FloorDiv, ast.Mod))
                                         or isinstance(op, ast.Pow) and self.ty(a) == INT and self.ty(b) == INT)
            case ast.Subscript(value=v, slice=ast.Slice(lower=lo, upper=hi, step=None)):
                return ok(v) and all(x is None or ok(x) for x in (lo, hi))
            case ast.Subscript(value=v, slice=k):
                if isinstance(self.ty(v), TupleT):
                    return ok(v)
                return isinstance(v, ast.Name) and v.id == own_dict and isinstance(k, ast.Name) and k.id == param
            case ast.Call(func=ast.Name(id=name), args=args, keywords=[]):
                return name in ("len", "abs", "bool") and name not in self.b.functions and all(map(ok, args))
            case ast.Call(func=ast.Attribute(value=v, attr=name), args=args, keywords=[]):
                safe = {STR: ("lower", "upper", "strip", "lstrip", "rstrip", "startswith", "endswith", "find", "count",
                              "isdigit", "isalpha", "isupper", "islower", "isspace", "isalnum", "replace")}
                t = self.ty(v)
                return (name in safe.get(t, ()) or isinstance(t, DictT) and name == "get") \
                    and ok(v) and all(map(ok, args))
        return False

    def lambda_body(self, lam: ast.Lambda, rust_name: str, item: Type) -> C:
        """The key of a lambda, as an owned value, for the item named rust_name (a T that
        copies, or a &T)."""
        param = lam.args.args[0].arg
        saved = self.fn.vars.get(param)
        self.fn.vars[param] = Var(rust_name, item, "place" if item.copy else "ref")
        try:
            c = self.expr(lam.body)
            if shares(c.type) or not c.pure:
                self.fail(lam, "this key has no plain Rust form")
            code = self.own(c, lam.body)
        finally:
            if saved is None:
                self.fn.vars.pop(param, None)
            else:
                self.fn.vars[param] = saved
        prec = CAST if c.kind == "usize" else c.prec if code == c.code else ATOM
        return C(code, c.type, prec=prec, cast=c.kind == "usize" or c.cast)

    def dict_method(self, obj: C, name: str, node: ast.Call) -> C:
        t = obj.type
        a = node.args
        o = par(obj, ATOM)
        if name == "get" and len(a) == 2:
            k = self.expr(a[0])
            d = self.expr(a[1])
            if t.value.copy:
                return C(f"{o}.get({self.key_ref(k)}).copied().unwrap_or({self.own(d, a[1])})", t.value,
                         pure=k.pure and d.pure)
            return C(f"{o}.get({self.key_ref(k)}).cloned().unwrap_or_else(|| {self.own(d, a[1])})"
                     if shares(t.value) is False else self.fail(node, "get() of lists or objects shares them"),
                     t.value)
        if name == "pop" and len(a) in (1, 2):
            k = self.expr(a[0])
            if len(a) == 1:
                return C(f"{o}.remove({self.key_ref(k)}).expect(\"KeyError\")", t.value, pure=False)
            d = self.expr(a[1])
            return C(f"{o}.remove({self.key_ref(k)}).unwrap_or({self.own(d, a[1])})", t.value, pure=False)
        if name == "clear" and not a:
            return C(f"{o}.clear()", NONE, pure=False)
        if name == "copy" and not a and not shares(t.value):
            return C(f"{o}.clone()", t, pure=obj.pure)
        self.fail(node, f"dict.{name}() has no plain Rust form here")

    def set_method(self, obj: C, name: str, node: ast.Call) -> C:
        a = node.args
        o = par(obj, ATOM)
        if name == "add" and len(a) == 1:
            c = self.expr(a[0])
            return C(f"{o}.insert({self.own(c, a[0])})", NONE, pure=False)
        if name == "discard" and len(a) == 1:
            c = self.expr(a[0])
            return C(f"{o}.remove({self.key_ref(c)})", NONE, pure=False)
        if name == "remove" and len(a) == 1:
            c = self.expr(a[0])
            return C(f"assert!({o}.remove({self.key_ref(c)}), \"KeyError\")", NONE, pure=False)
        if name == "clear" and not a:
            return C(f"{o}.clear()", NONE, pure=False)
        self.fail(node, f"set.{name}() has no plain Rust form here")

    # ------------------------------------------------------------ builtins

    def b_print(self, node: ast.Call) -> C:
        self.fail(node, "print() inside an expression has no plain Rust form here")

    def b_len(self, node: ast.Call) -> C:
        c = self.expr(node.args[0])
        if c.type == STR:
            if c.kind == "char":
                return C("1", INT, lit=True, amb=True, nonneg=True)
            return C(f"{self.recv_str(c)}.chars().count()", INT, "usize", nonneg=True, pure=c.pure)
        if isinstance(c.type, (ListT, DictT, SetT)):
            return C(f"{par(c, ATOM)}.len()", INT, "usize", nonneg=True, pure=c.pure)
        if isinstance(c.type, TupleT):
            return C(str(len(c.type.items)), INT, lit=True, amb=True, nonneg=True)
        self.fail(node, f"len() of a {c.type} has no plain Rust form here")

    def b_int(self, node: ast.Call) -> C:
        if len(node.args) != 1 or node.keywords:
            self.fail(node, "int() with a base has no plain Rust form here")
        c = self.expr(node.args[0])
        if c.type == INT:
            return c
        if c.type == BOOL:
            return C(f"{par(c, CAST)} as i64", INT, prec=CAST, cast=True, nonneg=True, pure=c.pure)
        if c.type == FLOAT:
            return C(f"{self.need('to_int')}({c.code})", INT, pure=c.pure)
        if c.type == STR:
            return C(f"{self.need('parse_int')}({self.str_ref(c)})", INT, pure=c.pure)
        self.fail(node, "int() of this has no plain Rust form here")

    def b_float(self, node: ast.Call) -> C:
        c = self.expr(node.args[0])
        if c.type == FLOAT:
            return c
        if c.type == INT:
            if c.lit:
                return C(self.to_float(c), FLOAT, lit=True)
            return C(f"{par(c, CAST)} as f64", FLOAT, prec=CAST, cast=True, pure=c.pure)
        if c.type == STR:
            return C(f"{self.need('parse_float')}({self.str_ref(c)})", FLOAT, pure=c.pure)
        self.fail(node, "float() of this has no plain Rust form here")

    def b_str(self, node: ast.Call) -> C:
        c = self.expr(node.args[0])
        t = c.type
        if t == STR:
            return c
        if t == INT:
            return C(f"{self.recv(self.to_i64(c)) if c.kind != 'usize' else c.code}.to_string()", STR, pure=c.pure)
        if t == FLOAT:
            return C(f"{self.need('fmt_float')}({c.code})", STR, pure=c.pure)
        if t == BOOL:
            return C(f'if {c.code} {{ "True" }} else {{ "False" }}', STR, "str", prec=LOW, pure=c.pure)
        spec, arg = self.display(c, node)
        return C(f"format!(\"{{{spec}}}\", {arg})", STR, pure=c.pure)

    def b_repr(self, node: ast.Call) -> C:
        c = self.expr(node.args[0])
        return C(self.repr_code(c, node) if c.type != INT else f"{c.code}.to_string()", STR, pure=c.pure)

    def b_abs(self, node: ast.Call) -> C:
        c = self.to_i64(self.expr(node.args[0]))
        return C(f"{self.recv(c)}.abs()", c.type, nonneg=c.type == INT, pure=c.pure)

    def b_round(self, node: ast.Call) -> C:
        c = self.expr(node.args[0])
        if len(node.args) == 1:
            if c.type == INT:
                return c
            return C(f"{self.need('round')}({c.code})", INT, pure=c.pure)
        n = self.expr(node.args[1])
        if c.type == INT:
            k = const_int(node.args[1])
            if k is not None and k >= 0:
                return c
            self.fail(node, "round() of an int to tens has no plain Rust form here")
        return C(f"{self.need('round_to')}({c.code}, {self.int_code(n)})", FLOAT, pure=c.pure and n.pure)

    def b_input(self, node: ast.Call) -> C:
        prompt = self.str_ref(self.expr(node.args[0])) if node.args else '""'
        return C(f"{self.need('input')}({prompt})", STR, pure=False)

    def b_chr(self, node: ast.Call) -> C:
        c = self.to_i64(self.expr(node.args[0]))
        return C(f"char::from_u32({par(c, CAST)} as u32).expect(\"ValueError: chr() arg not in range\")", STR,
                 "char", pure=c.pure)

    def b_ord(self, node: ast.Call) -> C:
        c = self.expr(node.args[0])
        if c.kind == "char":
            return C(f"{par(c, CAST)} as i64", INT, prec=CAST, cast=True, nonneg=True, pure=c.pure)
        ch = self.char_operand(c)
        if ch is not None:
            return C(f"{ch} as i64", INT, prec=CAST, cast=True, nonneg=True)
        self.fail(node, "ord() of a string that may not be one character has no plain Rust form here")

    def b_list(self, node: ast.Call) -> C:
        t = self.ty(node)
        if not node.args:
            return C("Vec::new()", t)
        a = node.args[0]
        if isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "range":
            it = self.range_iter(a, None)
            return C(f"({it.code}).collect::<Vec<i64>>()", t, pure=True)
        c = self.expr(a)
        if isinstance(c.type, ListT):
            if shares(c.type.item):
                self.fail(node, "list() of a list of lists or objects shares the items in Python")
            return C(f"{par(c, ATOM)}.to_vec()", t, pure=c.pure)
        if c.type == STR:
            return C(f"{self.recv_str(c)}.chars().map(String::from).collect::<Vec<String>>()", t, pure=c.pure)
        self.fail(node, "list() of this has no plain Rust form here")

    def is_sorted_call(self, node: ast.expr) -> bool:
        return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sorted" \
            and self.b.is_builtin("sorted")

    def b_sorted(self, node: ast.Call) -> C:
        t = self.ty(node)
        v = "sorted"
        code, sort = self.sorted_parts(node, v)
        return C(f"{{\n{'    ' * (self.ind + 1)}let mut {v} = {code};\n{'    ' * (self.ind + 1)}{sort};\n"
                 f"{'    ' * (self.ind + 1)}{v}\n{'    ' * self.ind}}}", t, prec=LOW)

    def sorted_parts(self, node: ast.Call, v: str) -> tuple[str, str]:
        """(the items as a new Vec, the statement that sorts the Vec named v)"""
        t = self.ty(node)
        src = node.args[0]
        st = self.ty(src)
        item = t.item
        if shares(item):
            self.fail(node, "sorted() of lists or objects shares the items in Python")
        injective_key = self.dict_key_in_key(node, src)
        if isinstance(src, ast.Call) and isinstance(src.func, ast.Attribute) \
                and src.func.attr in ("items", "keys", "values") \
                and isinstance(self.ty(src.func.value), DictT):
            d = self.expr(src.func.value)
            m = src.func.attr
            dt = d.type
            if m == "values" and any(kw.arg == "key" for kw in node.keywords):
                self.fail(node, "sorting a dict's values by a key keeps the dict's order for ties; "
                                "Rust's HashMap has no order")
            if m != "values" and any(kw.arg == "key" for kw in node.keywords) and not injective_key:
                self.fail(node, "sorting a dict by a key that can tie keeps the dict's order for ties; "
                                "Rust's HashMap has no order")
            if m == "items":
                kc = "k.clone()" if not dt.key.copy else "*k"
                vc = "v.clone()" if not dt.value.copy else "*v"
                code = f"{par(d, ATOM)}.iter().map(|(k, v)| ({kc}, {vc})).collect::<Vec<{rust_type(item)}>>()"
            elif m == "keys":
                take = "copied" if dt.key.copy else "cloned"
                code = f"{par(d, ATOM)}.keys().{take}().collect::<Vec<{rust_type(item)}>>()"
            else:
                take = "copied" if dt.value.copy else "cloned"
                code = f"{par(d, ATOM)}.values().{take}().collect::<Vec<{rust_type(item)}>>()"
        elif isinstance(st, (DictT, SetT)):
            d = self.expr(src)
            if any(kw.arg == "key" for kw in node.keywords) and not (isinstance(st, DictT) and injective_key):
                self.fail(node, "sorting by a key that can tie keeps the original order for ties; "
                                "Rust's HashMap and HashSet have no order")
            it = d.type.key if isinstance(st, DictT) else d.type.item
            meth = ".keys()" if isinstance(st, DictT) else ".iter()"
            code = f"{par(d, ATOM)}{meth}.{'copied' if it.copy else 'cloned'}().collect::<Vec<{rust_type(item)}>>()"
        elif isinstance(st, ListT):
            d = self.expr(src)
            code = f"{par(d, ATOM)}.to_vec()" if d.kind != "val" else d.code
        elif isinstance(src, (ast.GeneratorExp, ast.ListComp)):
            code = f"{self.comp_iter(src)}.collect::<Vec<{rust_type(item)}>>()"
        elif st == STR:
            d = self.expr(src)
            code = f"{self.recv_str(d)}.chars().map(String::from).collect::<Vec<String>>()"
        else:
            self.fail(node, "sorted() of this has no plain Rust form here")
        return code, self.sort_code(v, item, node)

    def dict_key_in_key(self, node: ast.Call, src: ast.expr) -> bool:
        """The sort key includes the dict key itself, so it never ties."""
        key = next((kw.value for kw in node.keywords if kw.arg == "key"), None)
        if not isinstance(key, ast.Lambda):
            return False
        p = key.args.args[0].arg
        body = key.body
        parts = body.elts if isinstance(body, ast.Tuple) else [body]
        items = isinstance(src, ast.Call) and isinstance(src.func, ast.Attribute) and src.func.attr == "items"
        for e in parts:
            if items and isinstance(e, ast.Subscript) and isinstance(e.value, ast.Name) and e.value.id == p \
                    and const_int(e.slice) == 0:
                return True
            if not items and isinstance(e, ast.Name) and e.id == p:
                return True
        return False

    def b_sum(self, node: ast.Call) -> C:
        if len(node.args) != 1 or node.keywords:
            self.fail(node, "sum() with a start value has no plain Rust form here")
        t = self.ty(node)
        it = self.values_iter(node.args[0])
        if t == INT:
            return C(f"{it}.sum::<i64>()", INT, pure=False)
        if t == FLOAT:
            return C(f"{self.need('sum_floats')}({it})", FLOAT, pure=False)
        self.fail(node, "sum() of this has no plain Rust form here")

    def values_iter(self, src: ast.expr) -> str:
        """An iterator of owned Copy values (for sum, min, max, any, all)."""
        if isinstance(src, (ast.GeneratorExp, ast.ListComp)):
            return self.comp_iter(src)
        st = self.ty(src)
        if isinstance(src, ast.Subscript) and isinstance(src.slice, ast.Slice) and isinstance(st, ListT) \
                and st.item.copy:
            it = self.slice_iter(src)
            if it is not None:
                return f"{it.code}.copied()"
        if isinstance(st, ListT) and st.item.copy:
            c = self.expr(src)
            if c.kind == "val":
                return f"{par(c, ATOM)}.into_iter()"
            return f"{par(c, ATOM)}.iter().copied()"
        if isinstance(st, SetT) and st.item == INT:
            c = self.expr(src)
            return f"{par(c, ATOM)}.iter().copied()"
        if isinstance(src, ast.Call) and isinstance(src.func, ast.Name) and src.func.id == "range":
            return f"({self.range_iter(src, None).code})"
        self.fail(src, "this has no plain Rust form here")

    def b_min(self, node: ast.Call) -> C:
        return self.min_max(node, "min")

    def b_max(self, node: ast.Call) -> C:
        return self.min_max(node, "max")

    def min_max(self, node: ast.Call, which: str) -> C:
        t = self.ty(node)
        better = "<" if which == "min" else ">"
        key = next((kw.value for kw in node.keywords if kw.arg == "key"), None)
        default = next((kw.value for kw in node.keywords if kw.arg == "default"), None)
        if len(node.args) >= 2:
            if key is not None:
                self.fail(node, f"{which}() of several values with key= has no plain Rust form here")
            cs = [self.to_i64(self.expr(a)) for a in node.args]
            if t == INT:
                code = self.recv(cs[0])
                for c in cs[1:]:
                    code += f".{which}({c.code})"
                return C(code, INT, pure=all(c.pure for c in cs))
            if t == FLOAT and len(cs) == 2 and all(c.pure for c in cs) and all(c.type == FLOAT for c in cs):
                a, b = cs
                return C(f"if {par(b, CMP + 1)} {better} {par(a, CMP + 1)} {{ {b.code} }} else {{ {a.code} }}",
                         FLOAT, prec=LOW)
            self.fail(node, f"{which}() of these values has no plain Rust form here")
        src = node.args[0]
        end = f".expect(\"ValueError: {which}() arg is an empty sequence\")"
        if default is not None:
            d = self.expr(default)
            if not d.pure or not self.never_raises(default, "", None):
                self.fail(default, "this default= has no plain Rust form here")
            end = f".unwrap_or({self.own(d, default)})" if t.copy else f".unwrap_or_else(|| {self.own(d, default)})"

        def picked(option: str, pure: bool) -> C:
            """The item out of an Option<&T>."""
            if default is not None:
                return C(f"{option}.{'copied' if t.copy else 'cloned'}(){end}", t, pure=pure)
            if t.copy:
                return C(f"*{option}{end}", t, prec=UNARY, pure=pure)
            return C(f"{option}{end}.clone()", t, pure=pure)

        if key is not None:
            st = self.ty(src)
            if not isinstance(st, ListT) or shares(st.item):
                self.fail(node, f"{which}() with key= of this has no plain Rust form here")
            c = self.expr(src)
            if not isinstance(key, ast.Lambda):
                self.fail(node, "key= that is not a lambda has no plain Rust form here")
            self.check_key(key, node)
            an, bn = self.pair_names(key)
            ka = par(self.lambda_body(key, an, st.item), CMP + 1)
            kb = self.lambda_body(key, bn, st.item)
            kb = f"({kb.code})" if kb.cast else par(kb, CMP + 1)  # `x as i64 < y` reads as a generic
            kt = self.ty(key.body)
            if has_float(kt) and kt != FLOAT:
                self.fail(node, "a key that holds floats has no plain Rust form here")
            typed = self.spelled_type(src, st.item, "" if t.copy else "&")
            pick = f"reduce(|{an}{typed}, {bn}{typed}| if {kb} {better} {ka} {{ {bn} }} else {{ {an} }})"
            if t.copy:
                return C(f"{par(c, ATOM)}.iter().copied().{pick}{end}", t, pure=c.pure)
            return picked(f"{par(c, ATOM)}.iter().{pick}", c.pure)
        if t in (INT, STR) or (isinstance(t, TupleT) and not has_float(t)):
            if isinstance(src, (ast.GeneratorExp, ast.ListComp)):
                return C(f"{self.comp_iter(src)}.{which}(){end}", t, pure=False)
            c = self.expr(src)
            st = c.type
            if isinstance(st, ListT):
                return picked(f"{par(c, ATOM)}.iter().{which}()", c.pure)
            if st == STR and default is None:
                return C(f"{self.recv_str(c)}.chars().{which}(){end}", STR, "char", pure=c.pure)
            self.fail(node, f"{which}() of this has no plain Rust form here")
        if t == FLOAT:
            it = self.values_iter(src)
            return C(f"{it}.reduce(|a, b| if b {better} a {{ b }} else {{ a }}){end}", FLOAT, pure=False)
        self.fail(node, f"{which}() of this has no plain Rust form here")

    def b_any(self, node: ast.Call) -> C:
        return self.any_all(node, "any")

    def b_all(self, node: ast.Call) -> C:
        return self.any_all(node, "all")

    def any_all(self, node: ast.Call, which: str) -> C:
        src = node.args[0]
        if isinstance(src, ast.GeneratorExp) and len(src.generators) == 1 and not src.generators[0].ifs:
            g = src.generators[0]
            it = self.iterable(g.iter, consume=True)
            body = self.closure(g, src.elt, it, truth=True)
            return C(f"{self.chain(it.code)}.{which}({body})", BOOL, pure=False)
        st = self.ty(src)
        if isinstance(st, ListT) and st.item == BOOL:
            c = self.expr(src)
            return C(f"{par(c, ATOM)}.iter().{which}(|&x| x)", BOOL, pure=c.pure)
        self.fail(node, f"{which}() of this has no plain Rust form here")

    def b_abs_(self, node):  # pragma: no cover
        pass

    def b_divmod(self, node: ast.Call) -> C:
        a, b = (self.to_i64(self.expr(x)) for x in node.args)
        if a.type != INT or b.type != INT or not (a.pure and b.pure):
            self.fail(node, "divmod() of this has no plain Rust form here")
        return C(f"({self.need('floor_div')}({a.code}, {b.code}), {self.need('py_mod')}({a.code}, {b.code}))",
                 TupleT((INT, INT)))

    def b_bool(self, node: ast.Call) -> C:
        return self.condition(node.args[0])

    # ------------------------------------------------------------ comprehensions

    def e_ListComp(self, node: ast.ListComp) -> C:
        t = self.ty(node)
        return C(f"{self.comp_iter(node)}.collect::<Vec<{rust_type(t.item)}>>()", t, pure=False)

    def e_SetComp(self, node: ast.SetComp) -> C:
        t = self.ty(node)
        self.uses.add("HashSet")
        return C(f"{self.comp_iter(node)}.collect::<HashSet<{rust_type(t.item)}>>()", t, pure=False)

    def e_DictComp(self, node: ast.DictComp) -> C:
        t = self.ty(node)
        self.uses.add("HashMap")
        return C(f"{self.comp_iter(node)}.collect::<HashMap<{rust_type(t.key)}, {rust_type(t.value)}>>()", t,
                 pure=False)

    def e_GeneratorExp(self, node) -> C:
        self.fail(node, "a generator expression here has no plain Rust form")

    def comp_iter(self, node) -> str:
        """An iterator chain for a comprehension's items (or key/value pairs)."""
        if len(node.generators) != 1:
            self.fail(node, "a comprehension with more than one `for` has no plain Rust form here")
        g = node.generators[0]
        it = self.iterable(g.iter, consume=True)
        code = self.chain(it.code)
        for cond in g.ifs:
            code += f".filter({self.closure(g, cond, it, truth=True, filter_=True)})"
        if isinstance(node, ast.DictComp):
            body = ast.Tuple(elts=[node.key, node.value], ctx=ast.Load())
            ast.copy_location(body, node)
            self.types[body] = TupleT((self.ty(node.key), self.ty(node.value)))
            code += f".map({self.closure(g, body, it)})"
            return code
        elt = node.elt
        if isinstance(elt, ast.Name) and isinstance(g.target, ast.Name) and elt.id == g.target.id \
                and it.shape == "val":
            return code
        code += f".map({self.closure(g, elt, it)})"
        return code

    def closure(self, g: ast.comprehension, body: ast.expr, it: It, truth: bool = False,
                filter_: bool = False) -> str:
        """`|x| body` with the comprehension's target bound."""
        saved = dict(self.fn.vars)
        try:
            pat = self.pattern(g.target, it.shape, it.item_type, set(), g.target)
            if it.nonneg and isinstance(g.target, ast.Name) and it.shape in ("val", "usize"):
                self.fn.vars[g.target.id] = Var(self.fn.vars[g.target.id].rust, it.item_type,
                                                self.fn.vars[g.target.id].kind, nonneg=True)
            if filter_:
                # filter gets &Item
                if it.shape in ("val", "usize", "char") or isinstance(it.shape, tuple):
                    if all_copyish(it):
                        pat = f"&{pat}"
                    else:
                        self.fail(g, "this filter has no plain Rust form here")
                else:
                    pat = f"&{pat}" if not pat.startswith("&") else f"&{pat}"
                    if it.shape == "ref" and it.item_type.copy:
                        pass
            code = self.condition(body).code if truth else self.own(self.expr(body), body)
        finally:
            self.fn.vars = saved
        if pat.startswith("&") and not filter_ and it.shape == "ref" and not it.item_type.copy:
            pass
        return f"|{pat}| {code}"

    # ------------------------------------------------------------ misc

    def b_range(self, node) -> C:
        self.fail(node, "range() used as a value has no plain Rust form here")


def all_copyish(it) -> bool:
    t = it.item_type
    return t.copy or it.shape == "char"
