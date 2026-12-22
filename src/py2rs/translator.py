"""Translate a typed subset of Python into Rust.

The translator walks the AST once per function, giving every expression a
static type and Rust code. Whatever it cannot translate exactly is refused
with an `Unsupported` error that names the line and the construct.
"""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass, field

from . import clean_helpers, runtime
from .errors import Unsupported
from .scan import annotated_only, bindings, contains, name_nodes, target_names, walk_scope
from .pytypes import (BOOL, FLOAT, INT, NONE, STR, ClassT, DictT, IterT, ListT, Scalar, SetT,
                    TupleT, Type, hashable, orderable)

RUST_KEYWORDS = {
    "as", "break", "const", "continue", "crate", "else", "enum", "extern", "false", "fn", "for",
    "if", "impl", "in", "let", "loop", "match", "mod", "move", "mut", "pub", "ref", "return",
    "self", "Self", "static", "struct", "super", "trait", "true", "type", "unsafe", "use", "where",
    "while", "async", "await", "dyn", "abstract", "become", "box", "do", "final", "macro",
    "override", "priv", "typeof", "unsized", "virtual", "yield", "try", "gen", "union",
}
NOT_RAW = {"crate", "self", "Self", "super", "_"}
# Names the generated code itself uses at the top level.
RESERVED = {
    "py", "main", "run_module", "std", "core", "alloc", "String", "Vec", "Option", "Some", "None",
    "Ok", "Err", "Result", "Box", "Rc", "RefCell", "Ordering", "i64", "f64", "bool", "str", "char",
    "u8", "u32", "u64", "usize", "i32", "Repr", "PyEq", "PyOrd", "Truth", "Copy", "Clone",
    "Iterator", "IntoIterator", "Drop", "Fn", "FnMut", "FnOnce", "Default", "Send", "Sync",
}

# Type names the plain-Rust output defines or imports at the top level, which
# a class must not take.
TOP_TYPES = set(clean_helpers.HELPERS) | {"Depth", "DEPTH", "HashMap", "HashSet", "Cell", "fmt", "io", "Write"}

EXCEPTIONS = {
    "Exception", "ValueError", "TypeError", "KeyError", "IndexError", "RuntimeError",
    "ZeroDivisionError", "AssertionError", "NotImplementedError", "ArithmeticError",
    "LookupError", "OverflowError",
}

MATH_FUNCS = {"sqrt", "floor", "ceil", "fabs", "isqrt", "isnan", "isinf", "isfinite"}
MATH_CONSTS = {"pi": "std::f64::consts::PI", "e": "std::f64::consts::E",
               "inf": "f64::INFINITY", "nan": "f64::NAN", "tau": "std::f64::consts::TAU"}
TYPING_NAMES = {"List", "Dict", "Set", "Tuple"}
# Inherent method names of a class wrapper, and the runtime's trait methods.
MEMBER_RESERVED = {"blank", "new", "init", "clone", "repr", "str", "truth", "py_eq", "py_eq_item",
                   "py_lt", "py_le", "py_gt", "py_ge", "has_nan", "borrow", "borrow_mut", "to_string"}

CMP_OPS = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!="}
CMP_TRAIT = {ast.Lt: "py_lt", ast.LtE: "py_le", ast.Gt: "py_gt", ast.GtE: "py_ge"}


@dataclass
class Ex:
    """A translated expression."""

    code: str
    type: Type
    place: bool = False  # a variable: reading it as a value needs .clone()
    atom: bool = True  # can be used as an operand without parentheses
    unordered: bool = False  # items of a set, in no defined order
    lit: bool = False  # a numeric literal (needs a type suffix before a method call)

    @property
    def own(self) -> str:
        if self.place and not self.type.copy:
            return f"{self.code}.clone()"
        return self.code

    @property
    def ref(self) -> str:
        return f"&{self.code}" if self.atom else f"&({self.code})"

    @property
    def paren(self) -> str:
        if self.lit and self.type in (FLOAT, INT) and not self.code.startswith(("f64::", "std::")):
            suffix = "_f64" if self.type == FLOAT else "_i64"
            code = self.code if self.code.endswith(suffix) else self.code + suffix
            return f"({code})" if code.startswith("-") else code
        return self.code if self.atom else f"({self.code})"


@dataclass
class Var:
    type: Type
    rust: str


@dataclass
class Param:
    name: str
    type: Type
    default: ast.expr | None


@dataclass
class Sig:
    name: str
    rust: str
    params: list[Param]
    ret: Type
    node: ast.FunctionDef


@dataclass
class ClassInfo:
    name: str
    rust: str
    node: ast.ClassDef
    dataclass: bool
    fields: dict[str, Type] = field(default_factory=dict)
    defaults: dict[str, ast.expr] = field(default_factory=dict)
    methods: dict[str, Sig] = field(default_factory=dict)

    @property
    def type(self) -> ClassT:
        return ClassT(self.name, self.rust)


@dataclass
class Loop:
    flag: str | None  # set before `break` when the loop has an else branch
    is_forever: bool
    break_states: list = field(default_factory=list)


class Scope:
    """One function body (or the module's top-level code)."""

    def __init__(self, sig: Sig | None, cls: ClassInfo | None, body: list[ast.stmt], params: list[str]):
        self.sig = sig
        self.cls = cls
        self.vars: dict[str, Var] = {}
        self.counts: Counter = bindings(body)
        for p in params:
            self.counts[p] += 1
        self.locals = set(self.counts) | annotated_only(body) | set(params)
        self.declared: dict[str, Type] = {}  # `x: T` annotations
        self.hoisted: list[str] = []
        self.direct_loop_vars: set[str] = set()
        self.loops: list[Loop] = []
        self.depth = 0  # block nesting below the function body
        self.body = body


class Translator:
    def __init__(self, source: str, filename: str = "<input>"):
        self.source = source
        self.filename = filename
        self.lines: list[str] = []
        self.indent = 0
        self.sections: set[str] = set()
        self.unicode: set[str] = set()
        self.nonascii = False
        self.functions: dict[str, Sig] = {}
        self.classes: dict[str, ClassInfo] = {}
        self.consts: dict[str, tuple[Type, str]] = {}
        self.math_alias: str | None = None
        self.from_math: dict[str, str] = {}
        self.dataclass_names: set[str] = set()
        self.field_names: set[str] = set()  # what dataclasses.field is called here
        self.rust_names: dict[str, str] = {}
        self.used_idents: set[str] = set()
        self.tmp_counter = 0
        self.scope: Scope | None = None
        self.assigned: set[str] | None = set()  # definitely assigned; None = unreachable
        self.uses_classes = False
        self.current: ast.AST | None = None
        self.module_names: set[str] = set()
        self.rebound: set[str] = set()  # names the module's own code assigns
        # The type of every expression and bound name, for the clean emitter.
        self.types: dict[ast.AST, Type] = {}

    # ------------------------------------------------------------ helpers

    def fail(self, node, message: str):
        raise Unsupported(node if node is not None else self.current, message)

    def emit(self, line: str) -> None:
        self.lines.append("    " * self.indent + line if line else "")

    def tmp(self, base: str = "t") -> str:
        while True:
            self.tmp_counter += 1
            name = f"{base}{self.tmp_counter}"
            if name not in self.used_idents:
                self.used_idents.add(name)
                return name

    def class_ident(self, name: str) -> str:
        rust = self.ident(name)
        if rust in TOP_TYPES:
            self.used_idents.discard(rust)
            rust += "_"
            while rust in self.used_idents or rust in self.program_names:
                rust += "_"
            self.rust_names[name] = rust
            self.used_idents.add(rust)
        return rust

    def ident(self, name: str) -> str:
        """A Rust identifier for a Python name."""
        if name in self.rust_names:
            return self.rust_names[name]
        rust = name
        if rust in RUST_KEYWORDS and rust not in NOT_RAW:
            rust = f"r#{rust}"
        elif rust in RESERVED or rust in NOT_RAW or rust.startswith("__"):
            rust = rust.strip("_") + "_" if rust.strip("_") else "underscore_"
            while rust in self.used_idents:
                rust += "_"
        self.rust_names[name] = rust
        self.used_idents.add(rust)
        return rust

    def need(self, *sections: str) -> None:
        self.sections.update(sections)

    def need_unicode(self, *names: str) -> None:
        self.unicode.update(names)

    def note_text(self, text: str) -> None:
        if not text.isascii():
            self.nonascii = True
        if any(0xD800 <= ord(c) <= 0xDFFF for c in text):
            raise Unsupported(None, "surrogate code points in a string (Rust strings cannot hold them)")

    # ------------------------------------------------------------ types

    def parse_type(self, node: ast.expr | None, allow_none: bool = False) -> Type:
        if node is None:
            self.fail(node, "a type annotation is required here")
        if isinstance(node, ast.Constant) and node.value is None:
            if allow_none:
                return NONE
            self.fail(node, "None values are not supported (only `-> None` for functions)")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                inner = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                self.fail(node, f"cannot read the type annotation {node.value!r}")
            ast.copy_location(inner, node)
            return self.parse_type(inner, allow_none)
        if isinstance(node, ast.Name):
            n = node.id
            if n in ("int", "float", "bool", "str"):
                return Scalar(n)
            if n in self.classes:
                return self.classes[n].type
            if n in ("list", "dict", "set", "tuple", "List", "Dict", "Set", "Tuple"):
                self.fail(node, f"`{n}` needs item types, for example list[int] or dict[str, int]")
            if n == "Any" or n == "object":
                self.fail(node, f"`{n}` has no fixed type; py2rs needs a concrete type")
            self.fail(node, f"unknown type `{n}`")
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            base = node.value.id
            args = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            if base in ("list", "List") and len(args) == 1:
                return ListT(self.parse_type(args[0]))
            if base in ("set", "Set") and len(args) == 1:
                t = self.parse_type(args[0])
                if not hashable(t):
                    self.fail(node, f"set items must be int, str, bool or tuples of them, not {t}")
                return SetT(t)
            if base in ("dict", "Dict") and len(args) == 2:
                k = self.parse_type(args[0])
                if not hashable(k):
                    self.fail(node, f"dict keys must be int, str, bool or tuples of them, not {k}")
                return DictT(k, self.parse_type(args[1]))
            if base in ("tuple", "Tuple"):
                if any(isinstance(a, ast.Constant) and a.value is Ellipsis for a in args):
                    self.fail(node, "variable-length tuples (tuple[int, ...]) are not supported; use a list")
                if not 1 <= len(args) <= 8:
                    self.fail(node, "tuples must have 1 to 8 items")
                return TupleT(tuple(self.parse_type(a) for a in args))
            if base == "Optional":
                self.fail(node, "None values (Optional) are not supported")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            self.fail(node, "union types are not supported; a value needs one type")
        self.fail(node, f"unsupported type annotation `{ast.unparse(node)}`")

    def placeholder(self, t: Type, seen: tuple = ()) -> str:
        """A value of type t, used before __init__ sets the real one."""
        if t == INT:
            return "0"
        if t == FLOAT:
            return "0.0"
        if t == BOOL:
            return "false"
        if t == STR:
            return "String::new()"
        if isinstance(t, ListT):
            return "py::List::new(Vec::new())"
        if isinstance(t, DictT):
            return "py::Dict::new(Vec::new())"
        if isinstance(t, SetT):
            return "py::Set::new(Vec::new())"
        if isinstance(t, TupleT):
            inner = ", ".join(self.placeholder(x, seen) for x in t.items)
            return f"({inner},)" if len(t.items) == 1 else f"({inner})"
        if isinstance(t, ClassT):
            return f"{t.rust_name}::blank()"
        raise AssertionError(t)

    # ------------------------------------------------------------ module

    def translate(self, tree: ast.Module) -> str:
        for n in ast.walk(tree):
            if isinstance(n, ast.Name):
                self.used_idents.add(n.id)
            elif isinstance(n, ast.arg):
                self.used_idents.add(n.arg)
            elif isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                self.used_idents.add(n.name)
        body = tree.body
        executable: list[ast.stmt] = []
        defs_order: list[tuple[int, str]] = []
        seen_code = False
        for i, stmt in enumerate(body):
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                self.do_import(stmt)
            elif isinstance(stmt, ast.FunctionDef):
                if stmt.name in self.functions or stmt.name in self.classes:
                    self.fail(stmt, f"`{stmt.name}` is defined twice")
                self.functions[stmt.name] = None  # type: ignore[assignment]
                defs_order.append((i, stmt.name))
            elif isinstance(stmt, ast.ClassDef):
                if stmt.name in self.functions or stmt.name in self.classes:
                    self.fail(stmt, f"`{stmt.name}` is defined twice")
                self.classes[stmt.name] = None  # type: ignore[assignment]
                defs_order.append((i, stmt.name))
            elif isinstance(stmt, ast.AsyncFunctionDef):
                self.fail(stmt, "async functions are not supported")
            else:
                if (not seen_code and self.is_const_def(stmt, body)):
                    defs_order.append((i, self.const_name(stmt)))
                    self.consts[self.const_name(stmt)] = None  # type: ignore[assignment]
                    executable.append(stmt)
                    continue
                if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str)):
                    seen_code = True
                executable.append(stmt)

        # Class and function signatures first, so code can use them in any order.
        self.program_names = {n.id for s in body for n in ast.walk(s) if isinstance(n, ast.Name)} | \
            {d.name for s in body for d in ast.walk(s) if isinstance(d, (ast.ClassDef, ast.FunctionDef))}
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                self.classes[stmt.name] = ClassInfo(stmt.name, self.class_ident(stmt.name), stmt, False)
        self.rebound = set(bindings(executable))
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                self.scan_class(stmt)
        for stmt in body:
            if isinstance(stmt, ast.FunctionDef):
                self.functions[stmt.name] = self.signature(stmt, None)
        for name in list(self.consts):
            stmt = next(s for s in body if self.const_name(s) == name and self.is_const_def(s, body))
            self.consts[name] = self.const_value(stmt)
        self.check_class_cycles()
        self.check_definition_order(body)

        out_items: list[str] = []
        for name, (t, code) in self.consts.items():
            rust_t = "&str" if t == STR else t.rust()
            out_items.append(f"const {self.ident(name)}: {rust_t} = {code};")
        if self.consts:
            out_items.append("")
        for stmt in body:
            if isinstance(stmt, ast.FunctionDef):
                out_items.append(self.function(self.functions[stmt.name], None))
            elif isinstance(stmt, ast.ClassDef):
                out_items.append(self.class_def(self.classes[stmt.name]))
        self.module_names = set(bindings(executable))
        main_code = [s for s in executable if not (self.const_name(s) in self.consts and self.is_const_def(s, body))]
        out_items.append(self.module_main(main_code, tree))

        header = [
            "// Translated from Python by py2rs. Build: rustc --edition 2024 -O <file>.rs",
            "#![allow(unused_mut, unused_variables, unused_parens, unused_imports, unused_assignments,",
            "    non_snake_case, non_camel_case_types, non_upper_case_globals, dead_code, unreachable_code,",
            "    uncommon_codepoints, confusable_idents, mixed_script_confusables, irrefutable_let_patterns)]",
            "",
            "use py::{PyEq, PyOrd, Repr, Truth};",
        ]
        if self.uses_classes:
            header.append("use std::cell::RefCell;")
            header.append("use std::rc::Rc;")
        header.append("")
        rt = runtime.build(self.sections, (self.unicode | {"printable"}) if self.nonascii else set())
        return "\n".join(header) + "\n" + "\n".join(out_items).rstrip() + "\n\n" + rt

    def do_import(self, stmt: ast.stmt) -> None:
        if isinstance(stmt, ast.Import):
            for a in stmt.names:
                if a.name == "math":
                    self.math_alias = a.asname or "math"
                elif a.name in ("typing", "dataclasses", "__future__"):
                    pass
                else:
                    self.fail(stmt, f"import of `{a.name}`: only math, typing and dataclasses can be imported")
            return
        assert isinstance(stmt, ast.ImportFrom)
        mod = stmt.module
        for a in stmt.names:
            local = a.asname or a.name
            if mod == "math":
                if a.name in MATH_FUNCS or a.name in MATH_CONSTS:
                    self.from_math[local] = a.name
                else:
                    known = ", ".join(sorted(MATH_FUNCS | set(MATH_CONSTS)))
                    self.fail(stmt, f"math.{a.name} is not supported (only {known}): "
                                    "other math functions can differ in the last bit between C libraries")
            elif mod == "dataclasses" and a.name == "dataclass":
                self.dataclass_names.add(local)
            elif mod == "dataclasses" and a.name == "field":
                self.field_names.add(local)
            elif mod == "typing" and (a.name in TYPING_NAMES or a.name in ("Optional", "Any")):
                pass
            elif mod == "__future__":
                pass
            else:
                self.fail(stmt, f"`from {mod} import {a.name}` is not supported")

    def const_name(self, stmt: ast.stmt) -> str | None:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            return stmt.targets[0].id
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            return stmt.target.id
        return None

    def is_const_def(self, stmt: ast.stmt, body: list[ast.stmt]) -> bool:
        """`NAME = literal` at the top, bound only once in the whole module."""
        name = self.const_name(stmt)
        if name is None:
            return False
        value = stmt.value
        if isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.USub):
            value = value.operand
        if not (isinstance(value, ast.Constant) and type(value.value) in (int, float, str, bool)):
            return False
        return bindings(body)[name] == 1 and not any(
            isinstance(n, ast.Global) for n in ast.walk(ast.Module(body=body, type_ignores=[])))

    def const_value(self, stmt: ast.stmt) -> tuple[Type, str]:
        self.scope = Scope(None, None, [], [])
        ex = self.expr(stmt.value)
        if isinstance(stmt, ast.AnnAssign):
            t = self.parse_type(stmt.annotation)
            self.check_assignable(t, ex, stmt, "the constant")
        self.scope = None
        code = ex.code
        if ex.type == STR:
            code = code.removesuffix(".to_string()")
        return ex.type, code

    def scan_class(self, node: ast.ClassDef) -> None:
        info = self.classes[node.name]
        if node.bases or node.keywords:
            self.fail(node, "class inheritance is not supported")
        for d in node.decorator_list:
            if isinstance(d, ast.Name) and d.id in self.dataclass_names:
                info.dataclass = True
            elif isinstance(d, ast.Call) and isinstance(d.func, ast.Name) and d.func.id in self.dataclass_names:
                self.fail(d, "dataclass options (order=, frozen=, ...) are not supported")
            else:
                self.fail(d, "class decorators other than @dataclass are not supported")
        for stmt in node.body:
            if isinstance(stmt, ast.FunctionDef):
                if stmt.name in info.methods:
                    self.fail(stmt, f"method `{stmt.name}` is defined twice")
                if stmt.name.startswith("__") and stmt.name not in ("__init__", "__repr__", "__str__", "__eq__"):
                    self.fail(stmt, f"special method `{stmt.name}` is not supported "
                                    "(only __init__, __repr__, __str__, __eq__)")
                info.methods[stmt.name] = None  # type: ignore[assignment]
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                if not info.dataclass:
                    self.fail(stmt, "class-level attributes are only supported in a @dataclass; "
                                    "set instance attributes in __init__")
                info.fields[stmt.target.id] = self.parse_type(stmt.annotation)
                if stmt.value is not None:
                    info.defaults[stmt.target.id] = self.field_default(stmt.value, info.fields[stmt.target.id])
                elif info.defaults:
                    self.fail(stmt, "a dataclass field without a default cannot follow one with a default")
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                pass  # docstring
            elif isinstance(stmt, ast.Pass):
                pass
            else:
                self.fail(stmt, "only methods (and dataclass fields) are supported in a class body")
        if info.dataclass and "__init__" in info.methods:
            self.fail(node, "a @dataclass with its own __init__ is not supported")
        if not info.dataclass:
            init = next((s for s in node.body if isinstance(s, ast.FunctionDef) and s.name == "__init__"), None)
            if init is not None:
                self.scan_init_fields(info, init)
        for stmt in node.body:
            if isinstance(stmt, ast.FunctionDef):
                info.methods[stmt.name] = self.signature(stmt, info)
        for f in info.fields:
            if f in info.methods or f"set_{f}" in info.methods:
                self.fail(node, f"field `{f}` clashes with a method name")

    def field_default(self, node: ast.expr, t: Type) -> ast.expr:
        """The default of a dataclass field: a literal, or a new empty container for
        `field(default_factory=list)`."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.field_names:
            kw = {k.arg: k.value for k in node.keywords}
            if node.args or len(kw) != 1 or not set(kw) <= {"default", "default_factory"}:
                self.fail(node, "field() is only supported with default= or default_factory=, and nothing else")
            if "default_factory" in kw:
                f = kw["default_factory"]
                made = {"list": (ListT, ast.List([], ast.Load())), "dict": (DictT, ast.Dict([], [])),
                        "set": (SetT, ast.Set([]))}.get(f.id if isinstance(f, ast.Name) else "")
                if made is None or f.id in self.classes or f.id in self.functions or f.id in self.rebound:
                    self.fail(f, "default_factory must be list, dict or set")
                if not isinstance(t, made[0]):
                    self.fail(f, f"this field is {t}, but default_factory makes a {f.id}")
                return ast.copy_location(made[1], f)
            node = kw["default"]
        if not self.is_literal(node):
            self.fail(node, "dataclass defaults must be int, float, str or bool literals, "
                            "or field(default_factory=list), dict or set")
        self.check_default(node, t)
        return node

    def check_default(self, node: ast.expr, t: Type) -> None:
        got = {int: INT, float: FLOAT, str: STR, bool: BOOL}[type(self.literal_value(node))]
        if got != t:
            hint = ""
            if (got, t) == (INT, FLOAT):
                hint = f" (Python would keep the int; write {self.literal_value(node)}.0)"
            self.fail(node, f"the default is {got} where {t} is declared{hint}")

    def scan_init_fields(self, info: ClassInfo, init: ast.FunctionDef) -> None:
        params = {a.arg: a.annotation for a in init.args.args[1:]}
        for n in walk_scope(init):
            target, value, ann = None, None, None
            if isinstance(n, ast.AnnAssign):
                target, value, ann = n.target, n.value, n.annotation
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, (ast.Tuple, ast.List)) and any(
                            isinstance(e, ast.Attribute) for e in t.elts):
                        self.fail(t, "assign attributes one at a time in __init__")
                if len(n.targets) == 1:
                    target, value = n.targets[0], n.value
            if not (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                    and target.value.id == "self"):
                continue
            name = target.attr
            if ann is not None:
                t = self.parse_type(ann)
            elif isinstance(value, ast.Name) and value.id in params and params[value.id] is not None:
                t = self.parse_type(params[value.id])
            elif value is not None and self.is_literal(value):
                t = {int: INT, float: FLOAT, str: STR, bool: BOOL}[type(self.literal_value(value))]
            else:
                if name in info.fields:
                    continue
                self.fail(n, f"annotate the attribute where it is first set: self.{name}: <type> = ...")
            if name in info.fields and info.fields[name] != t:
                self.fail(n, f"attribute `{name}` is {info.fields[name]} elsewhere, here {t}")
            info.fields[name] = t

    def is_literal(self, node: ast.expr) -> bool:
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            node = node.operand
            return isinstance(node, ast.Constant) and type(node.value) in (int, float)
        return isinstance(node, ast.Constant) and type(node.value) in (int, float, str, bool)

    def literal_value(self, node: ast.expr):
        if isinstance(node, ast.UnaryOp):
            return -node.operand.value
        return node.value

    def signature(self, node: ast.FunctionDef, cls: ClassInfo | None) -> Sig:
        a = node.args
        if a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs:
            self.fail(node, "*args, **kwargs, keyword-only and positional-only parameters are not supported")
        for d in node.decorator_list:
            self.fail(d, "function decorators are not supported")
        args = list(a.args)
        if cls is not None:
            if not args or args[0].arg != "self":
                self.fail(node, "methods must take `self` first (static and class methods are not supported)")
            args = args[1:]
        defaults: list[ast.expr | None] = [None] * (len(args) - len(a.defaults)) + list(a.defaults)
        params = []
        for arg, d in zip(args, defaults):
            if arg.annotation is None:
                self.fail(arg, f"parameter `{arg.arg}` needs a type annotation")
            t = self.parse_type(arg.annotation)
            if d is not None and not self.is_literal(d):
                self.fail(d, "default values must be int, float, str or bool literals "
                             "(a mutable default like [] is shared between calls in Python)")
            if d is not None:
                self.check_default(d, t)
            params.append(Param(arg.arg, t, d))
        if node.returns is None and node.name != "__init__":
            self.fail(node, f"function `{node.name}` needs a return annotation (use -> None if it returns nothing)")
        ret = NONE if node.returns is None else self.parse_type(node.returns, allow_none=True)
        if cls is None:
            rust = self.ident(node.name)
        else:
            rust = {"__init__": "init", "__repr__": "dunder_repr", "__str__": "dunder_str",
                    "__eq__": "dunder_eq"}.get(node.name)
            rust = rust or self.member_ident(node.name)
            if node.name == "__repr__" or node.name == "__str__":
                if params or ret != STR:
                    self.fail(node, f"{node.name} must be (self) -> str")
            if node.name == "__eq__":
                if len(params) != 1 or params[0].type != cls.type or ret != BOOL:
                    self.fail(node, f"__eq__ must be (self, other: {cls.name}) -> bool")
            if node.name == "__init__" and ret != NONE:
                self.fail(node, "__init__ must return None")
        return Sig(node.name, rust, params, ret, node)

    def check_class_cycles(self) -> None:
        def visit(name: str, stack: tuple) -> None:
            if name in stack:
                self.fail(self.classes[name].node,
                          "classes whose attributes contain each other directly are not supported")
            for t in self.classes[name].fields.values():
                if isinstance(t, ClassT):
                    visit(t.name, stack + (name,))
                elif isinstance(t, TupleT):
                    for x in t.items:
                        if isinstance(x, ClassT):
                            visit(x.name, stack + (name,))
        for name in self.classes:
            visit(name, ())

    def check_definition_order(self, body: list[ast.stmt]) -> None:
        """Python raises NameError if top-level code calls a function before its
        `def` statement has run. A Rust program would just work, so refuse."""
        globals_ = set(self.functions) | set(self.classes) | set(self.consts)

        def refs(node: ast.AST) -> set[str]:
            return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and n.id in globals_}

        graph: dict[str, set[str]] = {}
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.ClassDef)):
                graph[stmt.name] = refs(stmt) - {stmt.name}
        defined: set[str] = set()
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.ClassDef)):
                defined.add(stmt.name)
                continue
            if self.const_name(stmt) in self.consts and self.is_const_def(stmt, body):
                defined.add(self.const_name(stmt))
                continue
            reach, todo = set(), list(refs(stmt))
            while todo:
                n = todo.pop()
                if n not in reach:
                    reach.add(n)
                    todo.extend(graph.get(n, ()))
            missing = sorted(reach - defined)
            if missing:
                self.fail(stmt, f"this uses `{missing[0]}` before its definition has run "
                                "(Python would raise NameError); move the definition up")

    # ------------------------------------------------------------ functions

    def function(self, sig: Sig, cls: ClassInfo | None) -> str:
        node = sig.node
        saved_lines, saved_indent = self.lines, self.indent
        self.lines, self.indent = [], 1
        scope = Scope(sig, cls, node.body, [p.name for p in sig.params] + (["self"] if cls else []))
        self.scope = scope
        self.assigned = set(p.name for p in sig.params) | ({"self"} if cls else set())
        for p in sig.params:
            scope.vars[p.name] = Var(p.type, self.local_ident(p.name))
        if cls:
            scope.vars["self"] = Var(cls.type, "self")
        self.block(node.body, top=True)
        if sig.ret != NONE and self.assigned is not None:
            self.fail(node, f"`{sig.name}` can reach its end without returning a value (Python would return None)")
        body_lines = self.lines
        self.lines, self.indent = saved_lines, saved_indent
        params = []
        if cls:
            params.append("&self")
        for p in sig.params:
            mut = "mut " if scope.counts[p.name] > 1 else ""
            params.append(f"{mut}{scope.vars[p.name].rust}: {p.type.rust()}")
        ret = "" if sig.ret == NONE else f" -> {sig.ret.rust()}"
        pub = "pub " if cls else ""
        head = [f"{pub}fn {sig.rust}({', '.join(params)}){ret} {{", "    let _frame = py::enter();"]
        for name in scope.hoisted:
            v = scope.vars[name]
            head.append(f"    let mut {v.rust}: {v.type.rust()};")
        self.scope = None
        return "\n".join(head + body_lines + ["}", ""])

    def local_ident(self, name: str) -> str:
        if name in self.functions or name in self.classes or name in self.consts:
            # A local that shadows a global keeps the Python name but must not
            # collide with the Rust item.
            base = name + "_"
            while base in self.used_idents:
                base += "_"
            self.used_idents.add(base)
            return base
        return self.ident(name)

    def module_main(self, stmts: list[ast.stmt], tree: ast.Module) -> str:
        saved_lines = self.lines
        self.lines, self.indent = [], 1
        scope = Scope(None, None, stmts, [])
        self.scope = scope
        self.assigned = set()
        self.block(stmts, top=True)
        body = self.lines
        self.lines = saved_lines
        head = ["fn main() {", "    py::run(run_module);", "}", "", "fn run_module() {"]
        for name in scope.hoisted:
            v = scope.vars[name]
            head.append(f"    let mut {v.rust}: {v.type.rust()};")
        self.scope = None
        return "\n".join(head + body + ["}"])

    def class_def(self, info: ClassInfo) -> str:
        self.uses_classes = True
        r = info.rust
        fields = [f"    {self.field_ident(f)}: {t.rust()}," for f, t in info.fields.items()]
        out = ["#[derive(Clone)]", f"pub struct {r}(Rc<RefCell<{r}Fields>>);", "",
               f"pub struct {r}Fields {{", *fields, "}", "", f"impl {r} {{"]
        blank = ", ".join(f"{self.field_ident(f)}: {self.placeholder(t)}" for f, t in info.fields.items())
        out.append(f"    fn blank() -> {r} {{")
        out.append(f"        {r}(Rc::new(RefCell::new({r}Fields {{ {blank} }})))")
        out.append("    }")
        out.append("")
        # Constructor
        if info.dataclass:
            params = []
            for f, t in info.fields.items():
                params.append(f"{self.field_ident(f)}: {t.rust()}")
            out.append(f"    pub fn new({', '.join(params)}) -> {r} {{")
            out.append("        let _frame = py::enter();")
            out.append(f"        {r}(Rc::new(RefCell::new({r}Fields {{ "
                       + ", ".join(self.field_ident(f) for f in info.fields) + " })))")
            out.append("    }")
        else:
            init = info.methods.get("__init__")
            if init:
                params = ", ".join(f"{self.ident(p.name)}: {p.type.rust()}" for p in init.params)
                args = ", ".join(self.ident(p.name) for p in init.params)
                out.append(f"    pub fn new({params}) -> {r} {{")
                out.append(f"        let this = {r}::blank();")
                out.append(f"        this.init({args});")
                out.append("        this")
            else:
                out.append(f"    pub fn new() -> {r} {{")
                out.append(f"        {r}::blank()")
            out.append("    }")
        out.append("")
        for f, t in info.fields.items():
            fi = self.field_ident(f)
            get = f"self.0.borrow().{fi}" + ("" if t.copy else ".clone()")
            out.append(f"    pub fn {fi}(&self) -> {t.rust()} {{")
            out.append(f"        {get}")
            out.append("    }")
            out.append(f"    pub fn set_{self.setter(f)}(&self, value: {t.rust()}) {{")
            out.append(f"        self.0.borrow_mut().{fi} = value;")
            out.append("    }")
        out.append("")
        for name, sig in info.methods.items():
            if name == "__init__":
                self.init_fields_check(info, sig)
            text = self.function(sig, info)
            out.extend("    " + line if line else "" for line in text.splitlines())
        out.append("}")
        out.append("")
        out.extend(self.class_traits(info))
        return "\n".join(out)

    def field_ident(self, name: str) -> str:
        return self.member_ident(name)

    @staticmethod
    def member_ident(name: str) -> str:
        if name in RUST_KEYWORDS and name not in NOT_RAW:
            return f"r#{name}"
        if name in NOT_RAW or name in MEMBER_RESERVED or name.startswith("dunder_"):
            return name + "_"
        return name

    @staticmethod
    def setter(field_name: str) -> str:
        return field_name

    def init_fields_check(self, info: ClassInfo, sig: Sig) -> None:
        """__init__ must set every attribute before reading attributes or
        using `self`, and before it ends (else Python raises AttributeError)."""
        fields = set(info.fields)
        state: set[str] | None = set()

        def uses_self(node: ast.AST) -> bool:
            for n in ast.walk(node):
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self":
                    if isinstance(n.ctx, ast.Load) and n.attr in fields and n.attr not in (state or set()):
                        return True
                    if isinstance(n.ctx, ast.Load) and n.attr not in fields:
                        return True
            for n in ast.walk(node):
                if isinstance(n, ast.Name) and n.id == "self":
                    parent_ok = any(isinstance(p, ast.Attribute) and p.value is n for p in ast.walk(node))
                    if not parent_ok:
                        return True
            return False

        def run(stmts: list[ast.stmt], st: set[str] | None) -> set[str] | None:
            nonlocal state
            for s in stmts:
                if st is None:
                    return None
                state = st
                if isinstance(s, (ast.Assign, ast.AnnAssign)):
                    targets = s.targets if isinstance(s, ast.Assign) else [s.target]
                    value = s.value
                    if value is not None and uses_self(value):
                        if not fields <= st:
                            self.fail(s, "set every attribute before using self in __init__")
                    for t in targets:
                        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                            st = st | {t.attr}
                        elif uses_self(t) and not fields <= st:
                            self.fail(s, "set every attribute before using self in __init__")
                elif isinstance(s, ast.If):
                    if uses_self(s.test) and not fields <= st:
                        self.fail(s, "set every attribute before using self in __init__")
                    a = run(s.body, set(st))
                    b = run(s.orelse, set(st))
                    st = b if a is None else a if b is None else a & b
                elif isinstance(s, (ast.Return,)):
                    if not fields <= st:
                        self.fail(s, "__init__ returns before setting every attribute")
                    return None
                else:
                    if uses_self(s) and not fields <= st:
                        self.fail(s, "set every attribute before using self in __init__")
            return st

        end = run(sig.node.body, set())
        if end is not None and not fields <= end:
            missing = sorted(fields - end)[0]
            self.fail(sig.node, f"__init__ does not always set self.{missing}")

    def class_traits(self, info: ClassInfo) -> list[str]:
        r = info.rust
        out = []
        has_repr = "__repr__" in info.methods
        has_str = "__str__" in info.methods
        if has_repr or has_str or info.dataclass:
            out.append(f"impl py::Repr for {r} {{")
            out.append("    fn repr(&self) -> String {")
            if has_repr:
                out.append("        self.dunder_repr()")
            elif not self.printable(info.type):
                out.append(f'        py::stop("repr() of {info.name}: it holds a value that is not printed")')
            elif info.dataclass:
                out.append("        let id = Rc::as_ptr(&self.0) as *const u8 as usize;")
                out.append("        if !py::repr_enter(id) {")
                out.append('            return "...".to_string();')
                out.append("        }")
                parts = []
                args = []
                for f in info.fields:
                    parts.append(f"{f}={{}}")
                    args.append(f"self.{self.field_ident(f)}().repr()")
                fmt = f'"{info.name}({", ".join(parts)})"'
                out.append(f"        let text = format!({', '.join([fmt] + args)});")
                out.append("        py::repr_leave(id);")
                out.append("        text")
            else:
                out.append(f'        py::stop("repr() of {info.name}: Python would print its memory address")')
            out.append("    }")
            if has_str:
                out.append("    fn str(&self) -> String {")
                out.append("        self.dunder_str()")
                out.append("    }")
            out.append("}")
            out.append("")
        out.append(f"impl py::PyEq for {r} {{")
        out.append("    fn py_eq(&self, other: &Self) -> bool {")
        if "__eq__" in info.methods:
            out.append("        self.dunder_eq(other.clone())")
        elif info.dataclass and info.fields:
            checks = " && ".join(f"self.{self.field_ident(f)}().py_eq_item(&other.{self.field_ident(f)}())"
                                 for f in info.fields)
            out.append(f"        {checks}")
        elif info.dataclass:
            out.append("        true")
        else:
            out.append("        Rc::ptr_eq(&self.0, &other.0)")
        out.append("    }")
        out.append("    fn py_eq_item(&self, other: &Self) -> bool {")
        out.append("        Rc::ptr_eq(&self.0, &other.0) || self.py_eq(other)")
        out.append("    }")
        out.append("}")
        out.append("")
        out.append(f"impl py::Truth for {r} {{")
        out.append("    fn truth(&self) -> bool {")
        out.append("        true")
        out.append("    }")
        out.append("}")
        out.append("")
        return out

    # ------------------------------------------------------------ statements

    def block(self, stmts: list[ast.stmt], top: bool = False) -> None:
        if not top:
            self.scope.depth += 1
        for s in stmts:
            if self.assigned is None:
                break  # unreachable code after return/break/raise
            self.stmt(s)
        if not top:
            self.scope.depth -= 1

    def stmt(self, s: ast.stmt) -> None:
        self.current = s
        method = getattr(self, "s_" + type(s).__name__, None)
        if method is None:
            self.fail(s, self.unsupported_stmt(s))
        method(s)

    def unsupported_stmt(self, s: ast.stmt) -> str:
        return {
            "Try": "try/except is not supported",
            "TryStar": "try/except* is not supported",
            "With": "`with` statements are not supported",
            "Global": "`global` is not supported; pass values as parameters",
            "Nonlocal": "`nonlocal` is not supported",
            "Match": "`match` statements are not supported",
            "FunctionDef": "nested functions are not supported",
            "ClassDef": "classes must be defined at the top level",
            "Import": "imports must be at the top level",
            "ImportFrom": "imports must be at the top level",
            "AsyncFunctionDef": "async functions are not supported",
            "AsyncFor": "async for is not supported",
            "AsyncWith": "async with is not supported",
            "TypeAlias": "type aliases are not supported",
        }.get(type(s).__name__, f"the `{type(s).__name__}` statement is not supported")

    def s_Pass(self, s: ast.Pass) -> None:
        pass

    def s_Expr(self, s: ast.Expr) -> None:
        v = s.value
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            return  # docstring or bare string
        if isinstance(v, (ast.Yield, ast.YieldFrom, ast.Await)):
            self.fail(v, "generators and coroutines are not supported")
        ex = self.expr(v)
        if isinstance(v, ast.Call):
            if ex.type == NONE or ex.code.startswith("py::raise"):
                self.emit(f"{ex.code};")
            else:
                self.emit(f"let _ = {ex.code};")
        else:
            self.emit(f"let _ = {ex.code};")

    def s_Assert(self, s: ast.Assert) -> None:
        cond = self.condition(s.test).code
        if s.msg is None:
            msg = '""'
        else:
            m = self.expr(s.msg)
            msg = self.str_of(m, ref=True)
        self.emit(f"if !{self.wrap(cond)} {{")
        self.emit(f'    py::raise("AssertionError", {msg});')
        self.emit("}")

    def s_Raise(self, s: ast.Raise) -> None:
        if s.exc is None:
            self.fail(s, "a bare `raise` is not supported (there is no try/except)")
        if s.cause is not None:
            self.fail(s, "`raise ... from ...` is not supported")
        e = s.exc
        name, args = None, []
        if isinstance(e, ast.Name):
            name = e.id
        elif isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and not e.keywords:
            name, args = e.func.id, e.args
        if name not in EXCEPTIONS or self.lookup_local(name) is not None:
            self.fail(s, f"only built-in exceptions can be raised ({', '.join(sorted(EXCEPTIONS))})")
        if len(args) > 1:
            self.fail(s, "exceptions with more than one argument are not supported")
        if not args:
            msg = '""'
        else:
            a = self.expr(args[0])
            if name == "KeyError":
                msg = f"&{self.repr_of(a)}"
            else:
                msg = self.str_of(a, ref=True)
        self.emit(f'py::raise("{name}", {msg});')
        self.assigned = None

    def s_Return(self, s: ast.Return) -> None:
        sig = self.scope.sig
        if sig is None:
            self.fail(s, "`return` outside a function")
        if s.value is None or (isinstance(s.value, ast.Constant) and s.value.value is None):
            if sig.ret != NONE:
                self.fail(s, f"`{sig.name}` must return a {sig.ret} here (Python would return None)")
            self.emit("return;")
        else:
            if sig.ret == NONE:
                self.fail(s, f"`{sig.name}` is declared -> None but returns a value")
            ex = self.expr(s.value, expect=sig.ret)
            self.check_assignable(sig.ret, ex, s, "the return value")
            self.emit(f"return {ex.own};")
        self.assigned = None

    def s_Break(self, s: ast.Break) -> None:
        loop = self.scope.loops[-1]
        loop.break_states.append(self.assigned)
        if loop.flag:
            self.emit(f"{loop.flag} = true;")
        self.emit("break;")
        self.assigned = None

    def s_Continue(self, s: ast.Continue) -> None:
        self.emit("continue;")
        self.assigned = None

    def s_Delete(self, s: ast.Delete) -> None:
        for t in s.targets:
            if isinstance(t, ast.Subscript) and not isinstance(t.slice, ast.Slice):
                obj = self.expr(t.value)
                if isinstance(obj.type, ListT):
                    i = self.expect_type(self.expr(t.slice), INT, t.slice, "a list index")
                    self.emit(f"{obj.paren}.del({i.code});")
                    continue
                if isinstance(obj.type, DictT):
                    k = self.expr(t.slice, expect=obj.type.key)
                    self.check_assignable(obj.type.key, k, t.slice, "the key")
                    self.emit(f"{obj.paren}.del({k.ref});")
                    continue
            self.fail(t, "only `del list[i]` and `del dict[key]` are supported")

    def s_If(self, s: ast.If) -> None:
        if self.is_main_guard(s.test):
            self.block(s.body, top=self.scope.depth == 0)
            return
        branches = []
        node = s
        while True:
            branches.append((node.test, node.body))
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If) \
                    and not self.is_main_guard(node.orelse[0].test):
                node = node.orelse[0]
                continue
            else_body = node.orelse
            break
        before = set(self.assigned)
        states = []
        for i, (test, body) in enumerate(branches):
            self.assigned = set(before)
            cond = self.condition(test).code
            self.emit(f"{'if' if i == 0 else '} else if'} {cond} {{")
            self.indent += 1
            self.block(body)
            self.indent -= 1
            states.append(self.assigned)
        if else_body:
            self.emit("} else {")
            self.assigned = set(before)
            self.indent += 1
            self.block(else_body)
            self.indent -= 1
            states.append(self.assigned)
        else:
            states.append(set(before))
        self.emit("}")
        result = None
        for st in states:
            result = self.meet(result, st)
        self.assigned = result

    def is_main_guard(self, test: ast.expr) -> bool:
        return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"
                and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
                and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value == "__main__")

    @staticmethod
    def meet(a: set[str] | None, b: set[str] | None) -> set[str] | None:
        if a is None:
            return b
        if b is None:
            return a
        return a & b

    def s_While(self, s: ast.While) -> None:
        forever = isinstance(s.test, ast.Constant) and s.test.value is True
        if forever and s.orelse:
            self.fail(s, "`while True` with an else branch is not supported")
        flag = self.tmp("broke") if s.orelse else None
        if flag:
            self.emit(f"let mut {flag} = false;")
        before = set(self.assigned)
        if forever:
            self.emit("loop {")
        else:
            cond = self.condition(s.test).code
            self.emit(f"while {cond} {{")
        loop = Loop(flag, forever)
        self.scope.loops.append(loop)
        self.indent += 1
        self.block(s.body)
        self.indent -= 1
        self.scope.loops.pop()
        self.emit("}")
        if forever:
            state = None
            for b in loop.break_states:
                state = self.meet(state, b)
            self.assigned = state
        else:
            self.assigned = before
            for b in loop.break_states:
                self.assigned = self.meet(self.assigned, b) if b is not None else self.assigned
        if s.orelse:
            after = self.assigned
            self.emit(f"if !{flag} {{")
            self.indent += 1
            self.block(s.orelse)
            self.indent -= 1
            self.emit("}")
            self.assigned = after

    def s_For(self, s: ast.For) -> None:
        names = target_names(s.target)
        self.check_target(s.target)
        it = self.iterate(s.iter, s)
        direct = all(self.direct_loop_var(n, s) for n in names)
        flag = self.tmp("broke") if s.orelse else None
        if flag:
            self.emit(f"let mut {flag} = false;")
        before = set(self.assigned)
        if direct:
            for n in names:
                self.scope.direct_loop_vars.add(n)
            pattern = self.bind_pattern(s.target, it.type.item, s, direct=True)
            self.emit(f"for {pattern} in {it.code} {{")
            self.indent += 1
        else:
            item = self.tmp("item")
            self.emit(f"for {item} in {it.code} {{")
            self.indent += 1
            self.scope.depth += 1
            self.assign_to(s.target, Ex(item, it.type.item), s)
            self.scope.depth -= 1
        self.assigned = before | set(names)
        loop = Loop(flag, False)
        self.scope.loops.append(loop)
        self.block(s.body)
        self.scope.loops.pop()
        self.indent -= 1
        self.emit("}")
        self.assigned = before
        for b in loop.break_states:
            if b is not None:
                self.assigned = self.meet(self.assigned, b)
        if direct:
            for n in names:
                self.scope.vars.pop(n, None)
        if s.orelse:
            after = self.assigned
            self.emit(f"if !{flag} {{")
            self.indent += 1
            self.block(s.orelse)
            self.indent -= 1
            self.emit("}")
            self.assigned = after

    def check_target(self, t: ast.expr) -> None:
        if isinstance(t, ast.Name):
            return
        if isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                if isinstance(e, ast.Starred):
                    self.fail(e, "starred assignment (*rest) is not supported")
                self.check_target(e)
            return
        self.fail(t, "a for-loop target must be a name or a tuple of names")

    def direct_loop_var(self, name: str, loop: ast.For) -> bool:
        """Whether the loop variable can be a plain Rust loop binding: it is
        used only inside this loop and not assigned anywhere else."""
        scope = self.scope
        if name in scope.vars or name not in scope.locals:
            return False
        if scope.sig and name in [p.name for p in scope.sig.params]:
            return False
        if scope.counts[name] != 2:
            return False
        holder = ast.Module(body=scope.body, type_ignores=[])
        for n in name_nodes(holder, name):
            inside = contains(loop.target, n) or any(contains(b, n) for b in loop.body)
            if not inside:
                return False
        return True

    def bind_pattern(self, target: ast.expr, t: Type, node: ast.AST, direct: bool) -> str:
        if isinstance(target, ast.Name):
            rust = self.local_ident(target.id) if target.id not in self.scope.vars else self.scope.vars[target.id].rust
            self.scope.vars[target.id] = Var(t, rust)
            self.types[target] = t
            return rust
        if not isinstance(t, TupleT) or len(t.items) != len(target.elts):
            self.fail(node, f"cannot unpack {t} into {len(target.elts)} names")
        parts = [self.bind_pattern(e, it, node, direct) for e, it in zip(target.elts, t.items)]
        return "(" + ", ".join(parts) + ("," if len(parts) == 1 else "") + ")"

    def s_Assign(self, s: ast.Assign) -> None:
        if len(s.targets) > 1:
            value = self.expr(s.value)
            t = self.tmp("value")
            self.emit(f"let {t} = {value.own};")
            for target in s.targets:
                self.assign_to(target, Ex(t, value.type, place=True), s)
            return
        target = s.targets[0]
        expect = self.target_type(target)
        value = self.expr(s.value, expect=expect)
        self.assign_to(target, value, s)

    def s_AnnAssign(self, s: ast.AnnAssign) -> None:
        if not isinstance(s.target, ast.Name):
            if isinstance(s.target, ast.Attribute) and isinstance(s.target.value, ast.Name) \
                    and s.target.value.id == "self" and s.value is not None:
                t = self.parse_type(s.annotation)
                value = self.expr(s.value, expect=t)
                self.assign_to(s.target, value, s)
                return
            self.fail(s, "annotated assignment to this target is not supported")
        name = s.target.id
        t = self.parse_type(s.annotation)
        known = self.scope.vars.get(name)
        if known is not None and known.type != t:
            self.fail(s, f"`{name}` is already a {known.type}; a variable keeps one type")
        if name in self.scope.declared and self.scope.declared[name] != t:
            self.fail(s, f"`{name}` was annotated as {self.scope.declared[name]} before")
        self.scope.declared[name] = t
        if s.value is None:
            return
        value = self.expr(s.value, expect=t)
        self.assign_to(s.target, value, s)

    def s_AugAssign(self, s: ast.AugAssign) -> None:
        target = s.target
        if isinstance(target, ast.Name):
            cur = self.name_load(target)
            op_node = ast.BinOp(left=target, op=s.op, right=s.value)
            ast.copy_location(op_node, s)
            if isinstance(cur.type, ListT) and isinstance(s.op, ast.Add):
                right = self.expr(s.value, expect=cur.type)
                if right.type != cur.type:
                    self.fail(s, f"cannot extend a {cur.type} with a {right.type}")
                self.need("list")
                self.emit(f"{cur.code}.extend({right.paren}.snapshot());")
                return
            value = self.binop(op_node, cur, self.expr(s.value))
            self.assign_to(target, value, s)
            return
        if isinstance(target, ast.Attribute):
            obj = self.expr(target.value)
            tmp = self.tmp("obj")
            self.emit(f"let {tmp} = {obj.own};")
            cur = self.attribute(Ex(tmp, obj.type, place=True), target)
            if isinstance(cur.type, ListT) and isinstance(s.op, ast.Add):
                right = self.expr(s.value)
                self.emit(f"{cur.paren}.extend({right.paren}.snapshot());")
                return
            value = self.binop(s, cur, self.expr(s.value))
            self.set_attribute(Ex(tmp, obj.type, place=True), target, value, s)
            return
        if isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            obj = self.expr(target.value)
            o = self.tmp("obj")
            self.emit(f"let {o} = {obj.own};")
            key = self.expr(target.slice)
            k = self.tmp("key")
            self.emit(f"let {k} = {key.own};")
            objx = Ex(o, obj.type, place=True)
            keyx = Ex(k, key.type, place=True)
            cur = self.subscript_load(objx, keyx, target)
            if isinstance(cur.type, ListT) and isinstance(s.op, ast.Add):
                right = self.expr(s.value)
                self.emit(f"{cur.paren}.extend({right.paren}.snapshot());")
                return
            value = self.binop(s, cur, self.expr(s.value))
            self.subscript_store(objx, keyx, value, target)
            return
        self.fail(s, "this augmented assignment target is not supported")

    def target_type(self, target: ast.expr) -> Type | None:
        if isinstance(target, ast.Name):
            v = self.scope.vars.get(target.id)
            if v:
                return v.type
            return self.scope.declared.get(target.id)
        return None

    def check_assignable(self, want: Type, ex: Ex, node, what: str) -> None:
        if ex.type == want:
            return
        if want == FLOAT and ex.type == INT:
            self.fail(node, f"{what} is a float but gets an int; Python keeps it an int "
                            "(it would print without .0), so write a float such as 1.0 or use float(...)")
        if want == INT and ex.type == BOOL:
            self.fail(node, f"{what} is an int but gets a bool; Python keeps it a bool (it prints True)")
        self.fail(node, f"{what} should be {want} but is {ex.type}")

    def assign_to(self, target: ast.expr, value: Ex, node: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self.assign_name(target, value, node)
        elif isinstance(target, (ast.Tuple, ast.List)):
            if any(isinstance(e, ast.Starred) for e in target.elts):
                self.fail(target, "starred assignment (*rest) is not supported")
            if not isinstance(value.type, TupleT) or len(value.type.items) != len(target.elts):
                self.fail(node, f"cannot unpack {value.type} into {len(target.elts)} targets")
            tmp = self.tmp("pair")
            self.emit(f"let {tmp} = {value.own};")
            for i, (e, t) in enumerate(zip(target.elts, value.type.items)):
                self.assign_to(e, Ex(f"{tmp}.{i}", t, place=True), node)
        elif isinstance(target, ast.Attribute):
            obj = self.expr(target.value)
            self.set_attribute(obj, target, value, node)
        elif isinstance(target, ast.Subscript):
            if isinstance(target.slice, ast.Slice):
                self.fail(target, "assigning to a slice is not supported")
            v = self.tmp("value")
            self.emit(f"let {v} = {value.own};")
            obj = self.expr(target.value)
            key = self.expr(target.slice, expect=obj.type.key if isinstance(obj.type, DictT) else None)
            self.subscript_store(obj, key, Ex(v, value.type, place=True), target)
        elif isinstance(target, ast.Starred):
            self.fail(target, "starred assignment (*rest) is not supported")
        else:
            self.fail(target, "this assignment target is not supported")

    def assign_name(self, target: ast.Name, value: Ex, node: ast.AST) -> None:
        name = target.id
        scope = self.scope
        if value.type == NONE:
            self.fail(node, "None values are not supported")
        if isinstance(value.type, IterT):
            self.fail(node, "store this as a list first, for example list(...)")
        var = scope.vars.get(name)
        if var is not None:
            self.types[target] = var.type
            self.check_assignable(var.type, value, node, f"`{name}`")
            if name in scope.direct_loop_vars:
                self.fail(node, f"assigning to the loop variable `{name}` is not supported")
            self.emit(f"{var.rust} = {value.own};")
            self.assigned = (self.assigned or set()) | {name}
            return
        t = scope.declared.get(name, value.type)
        self.check_assignable(t, value, node, f"`{name}`")
        rust = self.local_ident(name)
        scope.vars[name] = Var(t, rust)
        self.types[target] = t
        if scope.depth == 0:
            mut = "mut " if scope.counts[name] > 1 else ""
            self.emit(f"let {mut}{rust}: {t.rust()} = {value.own};")
        else:
            scope.hoisted.append(name)
            self.emit(f"{rust} = {value.own};")
        self.assigned = (self.assigned or set()) | {name}

    # ------------------------------------------------------------ iteration

    def iterate(self, node: ast.expr, ctx: ast.AST) -> Ex:
        """A Rust iterator expression over a Python iterable, with the item type."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and self.is_builtin(node.func.id):
            fn = node.func.id
            if fn == "range":
                return self.range_iter(node)
        ex = self.expr(node)
        return self.iter_of(ex, node)

    def iter_of(self, ex: Ex, node: ast.AST) -> Ex:
        t = ex.type
        if isinstance(t, IterT):
            if not t.ordered:
                self.fail(node, "the order of a set's items is a CPython detail; iterate sorted(...) instead")
            return Ex(ex.code, IterT(t.item), atom=ex.atom)
        if isinstance(t, ListT):
            self.need("list")
            return Ex(f"{ex.paren}.iter()", IterT(t.item))
        if isinstance(t, DictT):
            self.need("dict")
            return Ex(f"{ex.paren}.keys()", IterT(t.key))
        if t == STR:
            return Ex(f"py::chars({ex.ref})", IterT(STR))
        if isinstance(t, SetT):
            self.fail(node, "the order of a set's items is a CPython detail; iterate sorted(...) instead")
        if isinstance(t, TupleT):
            if len(set(t.items)) != 1:
                self.fail(node, "iterating a tuple needs all items to have the same type")
            tmp = self.tmp("tuple")
            items = ", ".join(f"{tmp}.{i}" for i in range(len(t.items)))
            return Ex(f"{{ let {tmp} = {ex.own}; [{items}] }}.into_iter()", IterT(t.items[0]))
        self.fail(node, f"a {t} cannot be iterated")

    def range_iter(self, node: ast.Call) -> Ex:
        if node.keywords or not 1 <= len(node.args) <= 3:
            self.fail(node, "range() takes 1 to 3 int arguments")
        args = [self.expect_type(self.expr(a), INT, a, "a range() argument") for a in node.args]
        if len(args) == 1:
            start, stop, step = Ex("0", INT), args[0], Ex("1", INT)
        elif len(args) == 2:
            start, stop, step = args[0], args[1], Ex("1", INT)
        else:
            start, stop, step = args
        step_val = self.const_int(node.args[2]) if len(node.args) == 3 else 1
        if step_val == 1:
            return Ex(f"({start.own}..{stop.own})", IterT(INT))
        if step_val is not None and step_val > 1:
            return Ex(f"({start.own}..{stop.own}).step_by({step_val})", IterT(INT))
        self.need("core")
        return Ex(f"py::range({start.own}, {stop.own}, {step.own})", IterT(INT))

    def const_int(self, node: ast.expr) -> int | None:
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
                and type(node.operand.value) is int:
            return -node.operand.value
        return None

    def collect(self, node: ast.expr, ctx: ast.AST, allow_unordered: bool = False,
                item: Type | None = None) -> Ex:
        """A Rust Vec with the items of an iterable (for list(), sorted()...)."""
        if isinstance(node, ast.List) and not node.elts and item is not None:
            return Ex("Vec::new()", ListT(item))
        if isinstance(node, (ast.GeneratorExp, ast.ListComp)):
            comp = self.comprehension(node, "list")
            return Ex(f"{comp.paren}.snapshot()", ListT(comp.type.item))
        if isinstance(node, ast.SetComp) and allow_unordered:
            comp = self.comprehension(node, "set")
            return Ex(f"{comp.paren}.unordered()", ListT(comp.type.item), unordered=True)
        ex = self.expr(node)
        t = ex.type
        if isinstance(t, ListT):
            self.need("list")
            return Ex(f"{ex.paren}.snapshot()", t)
        if isinstance(t, SetT):
            if not allow_unordered:
                self.fail(node, "the order of a set's items is a CPython detail; use sorted(...) instead")
            return Ex(f"{ex.paren}.unordered()", ListT(t.item), unordered=True)
        if isinstance(t, DictT):
            return Ex(f"{ex.paren}.keys_vec()", ListT(t.key))
        if isinstance(t, IterT) and not t.ordered and not allow_unordered:
            self.fail(node, "the order of a set's items is a CPython detail; use sorted(...) instead")
        it = self.iter_of(ex, node)
        return Ex(f"{it.paren}.collect::<Vec<_>>()", ListT(it.type.item), atom=True)

    def comprehension(self, node: ast.expr, kind: str, expect: Type | None = None) -> Ex:
        """[x for ...], {x for ...}, {k: v for ...}, and generator expressions
        consumed right away. The variables are local to the comprehension."""
        saved_vars = dict(self.scope.vars)
        saved_assigned = self.assigned
        saved_lines, saved_indent = self.lines, self.indent
        saved_direct = set(self.scope.direct_loop_vars)
        self.lines, self.indent = [], 1
        out = self.tmp("out")
        loops = 0
        for i, gen in enumerate(node.generators):
            if gen.is_async:
                self.fail(node, "async comprehensions are not supported")
            self.check_target(gen.target)
            if i == 0:
                # The first iterable is evaluated outside, in the enclosing scope.
                self.scope.vars, self.assigned = saved_vars, saved_assigned
                it = self.iterate(gen.iter, node)
                self.scope.vars = dict(saved_vars)
                for n in target_names(gen.target):
                    self.scope.vars.pop(n, None)
            else:
                it = self.iterate(gen.iter, node)
            names = target_names(gen.target)
            pattern = self.bind_pattern(gen.target, it.type.item, node, direct=True)
            self.assigned = (self.assigned or set()) | set(names)
            self.scope.direct_loop_vars |= set(names)
            self.emit(f"for {pattern} in {it.code} {{")
            self.indent += 1
            loops += 1
            for cond in gen.ifs:
                c = self.condition(cond).code
                self.emit(f"if {c} {{")
                self.indent += 1
                loops += 1
        if kind == "dict":
            k = self.expr(node.key)
            v = self.expr(node.value)
            if not hashable(k.type):
                self.fail(node.key, f"dict keys must be int, str, bool or tuples of them, not {k.type}")
            kt = self.tmp("k")
            self.emit(f"let {kt} = {k.own};")
            self.emit(f"{out}.set({kt}, {v.own});")
            result_t: Type = DictT(k.type, v.type)
        else:
            e = self.expr(node.elt)
            if e.type == NONE:
                self.fail(node.elt, "None values are not supported")
            if kind == "set":
                if not hashable(e.type):
                    self.fail(node.elt, f"set items must be int, str, bool or tuples of them, not {e.type}")
                self.emit(f"{out}.add({e.own});")
                result_t = SetT(e.type)
            else:
                self.emit(f"{out}.append({e.own});")
                result_t = ListT(e.type)
        for _ in range(loops):
            self.indent -= 1
            self.emit("}")
        body = self.lines
        self.lines, self.indent = saved_lines, saved_indent
        self.scope.vars, self.assigned = saved_vars, saved_assigned
        self.scope.direct_loop_vars = saved_direct
        ctor = {"list": "py::List::new(Vec::new())", "set": "py::Set::new(Vec::new())",
                "dict": "py::Dict::new(Vec::new())"}[kind]
        self.need({"list": "list", "set": "set", "dict": "dict"}[kind])
        pad = "    " * self.indent
        text = "{\n" + f"{pad}    let {out}: {result_t.rust()} = {ctor};\n"
        text += "\n".join(pad + line for line in body) + "\n"
        text += f"{pad}    {out}\n{pad}}}"
        return Ex(text, result_t)

    # ------------------------------------------------------------ expressions

    def expr(self, node: ast.expr, expect: Type | None = None) -> Ex:
        method = getattr(self, "e_" + type(node).__name__, None)
        if method is None:
            self.fail(node, self.unsupported_expr(node))
        saved = self.current
        self.current = node
        ex = method(node, expect)
        self.current = saved
        self.types[node] = ex.type
        return ex

    def unsupported_expr(self, node: ast.expr) -> str:
        return {
            "Lambda": "lambda is only supported as key= of sort, sorted, min and max",
            "NamedExpr": "the walrus operator := is not supported",
            "Yield": "generators are not supported",
            "YieldFrom": "generators are not supported",
            "Await": "async code is not supported",
            "Starred": "*args unpacking is not supported",
            "Slice": "slices are only supported inside [...]",
        }.get(type(node).__name__, f"the `{type(node).__name__}` expression is not supported")

    def e_Constant(self, node: ast.Constant, expect=None) -> Ex:
        v = node.value
        if v is True or v is False:
            return Ex("true" if v else "false", BOOL)
        if type(v) is int:
            if not -(2 ** 63) <= v < 2 ** 63:
                self.fail(node, "this int does not fit in 64 bits (py2rs uses i64)")
            return Ex(str(v), INT, lit=True)
        if type(v) is float:
            return self.float_ex(v)
        if type(v) is str:
            self.note_text(v)
            return Ex(f"{self.rust_str(v)}.to_string()", STR, lit=True)
        if v is None:
            self.fail(node, "None values are not supported")
        if isinstance(v, complex):
            self.fail(node, "complex numbers are not supported")
        if isinstance(v, bytes):
            self.fail(node, "bytes are not supported")
        self.fail(node, f"the constant {v!r} is not supported")

    def float_ex(self, v: float) -> Ex:
        code = self.float_lit(v)
        return Ex(code, FLOAT, atom=not code.startswith("-"), lit=True)

    @staticmethod
    def float_lit(v: float) -> str:
        if v != v:
            return "f64::NAN"
        if v in (float("inf"), float("-inf")):
            return "f64::INFINITY" if v > 0 else "f64::NEG_INFINITY"
        r = repr(v)
        if "e" not in r and "." not in r:
            r += ".0"
        if "e" in r and "." not in r.split("e")[0]:
            m, e = r.split("e")
            r = f"{m}.0e{e}"
        return r + "_f64" if "e" in r else r

    def rust_str(self, s: str) -> str:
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

    def lookup_local(self, name: str) -> Var | None:
        return self.scope.vars.get(name) if self.scope else None

    def is_builtin(self, name: str) -> bool:
        if self.scope and name in self.scope.locals:
            return False
        return name not in self.functions and name not in self.classes and name not in self.consts

    def name_load(self, node: ast.Name) -> Ex:
        name = node.id
        scope = self.scope
        if name in scope.locals or name in scope.vars:
            var = scope.vars.get(name)
            if var is None or (self.assigned is not None and name not in self.assigned):
                self.fail(node, f"`{name}` may be used before it is assigned here "
                                "(Python would raise UnboundLocalError or NameError)")
            return Ex(var.rust, var.type, place=True)
        if scope.sig is None and scope.cls is None and name in self.consts and name not in scope.locals:
            pass
        if name in self.consts:
            t, _ = self.consts[name]
            if t == STR:
                return Ex(f"{self.ident(name)}.to_string()", STR)
            return Ex(self.ident(name), t)
        if name in self.from_math and self.from_math[name] in MATH_CONSTS:
            return Ex(MATH_CONSTS[self.from_math[name]], FLOAT)
        if name in self.functions:
            self.fail(node, f"functions are only supported when called; `{name}` is used as a value")
        if name in self.classes:
            self.fail(node, f"classes are only supported when called; `{name}` is used as a value")
        if scope.sig is not None and self.module_var(name):
            self.fail(node, f"`{name}` is a module-level variable: functions can only read module constants "
                            "(NAME = literal, set once before other code); pass it as a parameter")
        self.fail(node, f"unknown name `{name}`")

    def module_var(self, name: str) -> bool:
        return name in self.module_names

    def e_Name(self, node: ast.Name, expect=None) -> Ex:
        return self.name_load(node)

    def e_List(self, node: ast.List, expect=None) -> Ex:
        self.need("list")
        if not node.elts:
            if not isinstance(expect, ListT):
                self.fail(node, "an empty list needs a type: write `name: list[int] = []`")
            return Ex("py::List::new(Vec::new())", expect)
        item_expect = expect.item if isinstance(expect, ListT) else self.peek_type(node.elts)
        items = [self.expr(e, expect=item_expect) for e in node.elts]
        t = item_expect or items[0].type
        for e, ex in zip(node.elts, items):
            if isinstance(e, ast.Starred):
                self.fail(e, "*unpacking in a list is not supported")
            self.check_assignable(t, ex, e, "an item of this list")
        if t == NONE:
            self.fail(node, "None values are not supported")
        return Ex(f"py::List::new(vec![{', '.join(i.own for i in items)}])", ListT(t))

    def e_Tuple(self, node: ast.Tuple, expect=None) -> Ex:
        if not node.elts:
            self.fail(node, "the empty tuple is not supported")
        if len(node.elts) > 8:
            self.fail(node, "tuples must have 1 to 8 items")
        same_size = isinstance(expect, TupleT) and len(expect.items) == len(node.elts)
        expects = expect.items if same_size else [None] * len(node.elts)
        items = [self.expr(e, expect=x) for e, x in zip(node.elts, expects)]
        for e, ex in zip(node.elts, items):
            if isinstance(e, ast.Starred):
                self.fail(e, "*unpacking in a tuple is not supported")
            if ex.type == NONE or isinstance(ex.type, IterT):
                self.fail(e, f"a tuple item cannot be {ex.type}")
        code = ", ".join(i.own for i in items)
        if len(items) == 1:
            code += ","
        return Ex(f"({code})", TupleT(tuple(i.type for i in items)))

    def e_Dict(self, node: ast.Dict, expect=None) -> Ex:
        self.need("dict")
        if not node.keys:
            if not isinstance(expect, DictT):
                self.fail(node, "an empty dict needs a type: write `name: dict[str, int] = {}`")
            return Ex("py::Dict::new(Vec::new())", expect)
        kx = expect.key if isinstance(expect, DictT) else self.peek_type(node.keys)
        vx = expect.value if isinstance(expect, DictT) else self.peek_type(node.values)
        pairs = []
        kt = vt = None
        for k, v in zip(node.keys, node.values):
            if k is None:
                self.fail(v, "**unpacking in a dict is not supported")
            ke, ve = self.expr(k, expect=kx), self.expr(v, expect=vx)
            kt = kt or kx or ke.type
            vt = vt or vx or ve.type
            self.check_assignable(kt, ke, k, "this dict's keys")
            self.check_assignable(vt, ve, v, "this dict's values")
            pairs.append(f"({ke.own}, {ve.own})")
        if not hashable(kt):
            self.fail(node, f"dict keys must be int, str, bool or tuples of them, not {kt}")
        return Ex(f"py::Dict::new(vec![{', '.join(pairs)}])", DictT(kt, vt))

    def e_Set(self, node: ast.Set, expect=None) -> Ex:
        self.need("set")
        ix = expect.item if isinstance(expect, SetT) else None
        items = [self.expr(e, expect=ix) for e in node.elts]
        t = ix or items[0].type
        for e, ex in zip(node.elts, items):
            if isinstance(e, ast.Starred):
                self.fail(e, "*unpacking in a set is not supported")
            self.check_assignable(t, ex, e, "an item of this set")
        if not hashable(t):
            self.fail(node, f"set items must be int, str, bool or tuples of them, not {t}")
        return Ex(f"py::Set::new(vec![{', '.join(i.own for i in items)}])", SetT(t))

    def e_ListComp(self, node, expect=None) -> Ex:
        return self.comprehension(node, "list")

    def e_SetComp(self, node, expect=None) -> Ex:
        return self.comprehension(node, "set")

    def e_DictComp(self, node, expect=None) -> Ex:
        return self.comprehension(node, "dict")

    def e_GeneratorExp(self, node, expect=None) -> Ex:
        self.fail(node, "generator expressions are only supported as the argument of sum, min, max, any, all, "
                        "sorted, list, set or str.join; use a list comprehension")

    def peek_type(self, nodes: list[ast.expr]) -> Type | None:
        """The type of the first of these expressions that has one on its own
        (an empty [] or {} has none). Expressions emit no code, so this is safe."""
        for n in nodes:
            saved = (self.assigned, self.current, set(self.sections), set(self.unicode), self.nonascii)
            try:
                return self.expr(n).type
            except Unsupported:
                pass
            finally:
                self.assigned, self.current = saved[0], saved[1]
                self.sections, self.unicode, self.nonascii = saved[2], saved[3], saved[4]
        return None

    def e_IfExp(self, node: ast.IfExp, expect=None) -> Ex:
        expect = expect or self.peek_type([node.body, node.orelse])
        cond = self.condition(node.test).code
        before = self.assigned
        a = self.expr(node.body, expect=expect)
        self.assigned = before
        b = self.expr(node.orelse, expect=expect or a.type)
        self.assigned = before
        if a.type != b.type:
            self.fail(node, f"both branches must have the same type ({a.type} and {b.type})")
        return Ex(f"if {cond} {{ {a.own} }} else {{ {b.own} }}", a.type, atom=False)

    def e_JoinedStr(self, node: ast.JoinedStr, expect=None) -> Ex:
        fmt, args = [], []
        for part in node.values:
            if isinstance(part, ast.Constant):
                self.note_text(part.value)
                fmt.append(self.rust_str(part.value)[1:-1].replace("{", "{{").replace("}", "}}"))
            elif isinstance(part, ast.FormattedValue):
                ex = self.expr(part.value)
                args.append(self.format_value(ex, part))
                fmt.append("{}")
            else:
                self.fail(part, "unsupported f-string part")
        if not args:
            return Ex(f'"{"".join(fmt)}".to_string()', STR)
        return Ex(f'format!("{"".join(fmt)}", {", ".join(args)})', STR)

    def format_value(self, ex: Ex, part: ast.FormattedValue) -> str:
        conv = part.conversion
        if conv == ord("r"):
            ex = Ex(self.repr_of(ex), STR)
        elif conv == ord("a"):
            self.fail(part, "the !a conversion is not supported")
        elif conv == ord("s"):
            ex = Ex(self.str_of(ex), STR)
        if part.format_spec is None:
            return self.display_arg(ex)
        spec_parts = part.format_spec.values
        if not all(isinstance(p, ast.Constant) for p in spec_parts):
            self.fail(part, "format specs with {...} inside are not supported")
        spec = "".join(p.value for p in spec_parts)
        self.note_text(spec)
        return self.format_with_spec(ex, spec, part)

    def display_arg(self, ex: Ex) -> str:
        """An argument for format!'s `{}` that prints like Python's str()."""
        if ex.type in (INT, STR):
            return ex.code
        return self.str_of(ex)

    def format_with_spec(self, ex: Ex, spec: str, node) -> str:
        parsed = parse_spec(spec)
        if parsed is None:
            self.fail(node, f"the format spec {spec!r} is not supported")
        fill, align, sign, zero, width, grouping, precision, kind = parsed
        t = ex.type
        self.need("format")
        if t == STR:
            if kind not in ("", "s") or sign or grouping or align == "=":
                self.fail(node, f"the format spec {spec!r} is not valid for a str (Python raises ValueError)")
            fn = "format_str"
        elif t == INT:
            if kind not in ("", "d", "f", "F", "%", "x", "X", "o", "b"):
                self.fail(node, f"the format type {kind!r} is not supported for an int")
            if precision is not None and kind not in ("f", "F", "%"):
                self.fail(node, "precision is not allowed for an int (Python raises ValueError)")
            fn = "format_int"
        elif t == FLOAT:
            if kind not in ("", "f", "F", "%"):
                self.fail(node, f"the format type {kind!r} is not supported for a float (only f, F, % or none)")
            if kind == "" and precision is not None:
                self.fail(node, "a float precision without a type (like .3) is not supported; use .3f")
            fn = "format_float"
        else:
            if spec:
                self.fail(node, f"format specs are only supported for int, float and str, not {t}")
            return self.display_arg(ex)
        default_align = "<" if t == STR else ">"
        if zero and not fill:
            fill = "0"
            if not align and default_align == ">":
                align = "="
        fill = fill or " "
        align = align or default_align
        prec = "None" if precision is None else f"Some({precision})"
        group = {"": "'\\0'", ",": "','", "_": "'_'"}[grouping]
        fill_lit = "'\\''" if fill == "'" else ("'\\\\'" if fill == "\\" else f"'{fill}'")
        spec_code = (f"&py::Spec {{ fill: {fill_lit}, align: '{align}', sign: '{sign or '-'}', width: {width or 0}, "
                     f"grouping: {group}, precision: {prec}, kind: '{kind or ' '}' }}")
        arg = ex.ref if t == STR else ex.own
        return f"py::{fn}({arg}, {spec_code})"

    def str_of(self, ex: Ex, ref: bool = False) -> str:
        """Rust code for str(x) (a String, or a &str when ref)."""
        t = ex.type
        if t == STR:
            return ex.ref if ref else ex.own
        self.check_printable(t, ex)
        if t == INT:
            code = f"{ex.paren}.to_string()"
        else:
            code = f"{ex.paren}.str()"
        return f"&{code}" if ref else code

    def repr_of(self, ex: Ex) -> str:
        self.check_printable(ex.type, ex, repr_=True)
        if ex.type == STR:
            self.need_unicode("printable")
        return f"{ex.paren}.repr()"

    def printable(self, t: Type) -> bool:
        saved = set(self.unicode)
        try:
            self.check_printable(t, None, repr_=True)
        except Unsupported:
            return False
        finally:
            self.unicode = saved
        return True

    def check_printable(self, t: Type, node, repr_: bool = False, seen: tuple = ()) -> None:
        if t == STR and repr_:
            self.need_unicode("printable")
        if isinstance(t, SetT):
            self.fail(getattr(node, "node", None),
                      "printing a set shows CPython's internal order; print sorted(...) instead")
        if isinstance(t, IterT):
            self.fail(None, "printing an iterator shows a memory address in Python; make a list first")
        if t == NONE:
            self.fail(None, "None values are not supported")
        if isinstance(t, ClassT):
            info = self.classes[t.name]
            ok = info.dataclass or "__repr__" in info.methods or (not repr_ and "__str__" in info.methods)
            if not ok:
                self.fail(None, f"printing a {t.name} shows its memory address in Python; "
                                "define __repr__ or __str__, or make it a @dataclass")
            if "__repr__" not in info.methods and (repr_ or "__str__" not in info.methods) and t.name not in seen:
                for f in info.fields.values():
                    self.check_printable(f, node, True, (*seen, t.name))
        for sub in self.subtypes(t):
            if sub is not t:
                self.check_printable(sub, node, True, seen)
        if t == STR or any(s == STR for s in self.subtypes(t)):
            self.need_unicode("printable")
        if isinstance(t, ListT):
            self.need("list")
        if isinstance(t, DictT):
            self.need("dict")

    def subtypes(self, t: Type) -> list[Type]:
        if isinstance(t, ListT):
            return [t.item]
        if isinstance(t, SetT):
            return [t.item]
        if isinstance(t, DictT):
            return [t.key, t.value]
        if isinstance(t, TupleT):
            return list(t.items)
        return []

    def truth(self, ex: Ex) -> str:
        t = ex.type
        if t == BOOL:
            return ex.code
        if t == INT:
            return f"{ex.paren} != 0"
        if t == FLOAT:
            return f"{ex.paren} != 0.0"
        if t == STR:
            return f"!{ex.paren}.is_empty()"
        if isinstance(t, (ListT, DictT, SetT, TupleT, ClassT)):
            return f"{ex.paren}.truth()"
        self.fail(None, f"a {t} cannot be used as a condition")

    def condition(self, node: ast.expr) -> Ex:
        """The expression where only its truth matters: in `if`, `while`, `not`, `assert`...
        There `line and n > 3` may mix types, because the operand it returns is not used."""
        if isinstance(node, ast.BoolOp):
            saved = self.current
            self.current = node
            parts = [self.condition(v) for v in node.values]
            self.current = saved
            self.types[node] = BOOL
            sym = " && " if isinstance(node.op, ast.And) else " || "
            return Ex(sym.join(p.paren for p in parts), BOOL, atom=False)
        x = self.expr(node)
        if x.type == BOOL:
            return x
        saved = self.current
        self.current = node
        code = self.truth(x)
        self.current = saved
        return Ex(code, BOOL, atom=False)

    def wrap(self, code: str) -> str:
        return code if code.replace("_", "").replace(".", "").isalnum() else f"({code})"

    def expect_type(self, ex: Ex, t: Type, node, what: str) -> Ex:
        if ex.type != t:
            self.fail(node, f"{what} must be {t}, not {ex.type}")
        return ex

    # ------------------------------------------------------------ operators

    def e_UnaryOp(self, node: ast.UnaryOp, expect=None) -> Ex:
        if isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) \
                and type(node.operand.value) in (int, float):
            v = -node.operand.value
            if type(v) is int:
                if not -(2 ** 63) <= v < 2 ** 63:
                    self.fail(node, "this int does not fit in 64 bits (py2rs uses i64)")
                return Ex(str(v), INT, atom=False, lit=True)
            return self.float_ex(v)
        op = node.op
        if isinstance(op, ast.Not):
            return Ex(f"!{self.wrap(self.condition(node.operand).code)}", BOOL, atom=False)
        x = self.expr(node.operand)
        if x.type == INT:
            if isinstance(op, ast.USub):
                return Ex(f"py::neg({x.code})", INT)
            if isinstance(op, ast.UAdd):
                return x
            if isinstance(op, ast.Invert):
                return Ex(f"!{x.paren}", INT, atom=False)
        if x.type == FLOAT:
            if isinstance(op, ast.USub):
                return Ex(f"-{x.paren}", FLOAT, atom=False)
            if isinstance(op, ast.UAdd):
                return x
        if x.type == BOOL:
            self.fail(node, "arithmetic on bools is not supported (Python treats True as 1)")
        self.fail(node, f"the operator {type(op).__name__} is not supported for {x.type}")

    def e_BinOp(self, node: ast.BinOp, expect=None) -> Ex:
        if isinstance(node.op, ast.Mod) and isinstance(node.left, (ast.Constant, ast.JoinedStr)) \
                and isinstance(getattr(node.left, "value", None), str):
            self.fail(node, "%-formatting of strings is not supported; use an f-string")
        if isinstance(node.op, ast.Pow):
            return self.power(node, self.expr(node.left), node.right)
        left = self.expr(node.left, expect=expect if isinstance(expect, ListT) else None)
        right = self.expr(node.right, expect=left.type if isinstance(left.type, ListT) else None)
        return self.binop(node, left, right)

    def power(self, node, base: Ex, exp_node: ast.expr) -> Ex:
        exp = self.expr(exp_node)
        if base.type == INT and exp.type == INT:
            k = self.const_int(exp_node)
            if k is None:
                self.fail(node, "int ** int needs a constant exponent: its result is an int for a positive "
                                "exponent and a float for a negative one")
            if k >= 0:
                return Ex(f"py::pow({base.code}, {exp.code})", INT)
            return Ex(f"py::fpow({base.paren} as f64, {exp.code}.0)", FLOAT)
        b = self.as_float(base, node)
        e = self.as_float(exp, node)
        return Ex(f"py::fpow({b}, {e})", FLOAT)

    def as_float(self, ex: Ex, node) -> str:
        if ex.type == FLOAT:
            return ex.code
        if ex.type == INT:
            return f"({ex.paren} as f64)"
        self.fail(node, f"expected a number, got {ex.type}")

    def binop(self, node, left: Ex, right: Ex) -> Ex:
        op = node.op
        lt, rt = left.type, right.type
        if isinstance(op, ast.Pow):
            return self.power(node, left, node.value if isinstance(node, ast.AugAssign) else node.right) \
                if False else self._pow_ex(node, left, right)
        if BOOL in (lt, rt) and not (isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor)) and lt == rt == BOOL):
            self.fail(node, "arithmetic on bools is not supported (Python treats True as 1)")
        if lt == rt == BOOL:
            sym = {ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^"}[type(op)]
            return Ex(f"{left.paren} {sym} {right.paren}", BOOL, atom=False)
        if lt == INT and rt == INT:
            fn = {ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.FloorDiv: "floordiv",
                  ast.Mod: "modulo", ast.LShift: "lshift", ast.RShift: "rshift"}.get(type(op))
            if fn:
                return Ex(f"py::{fn}({left.code}, {right.code})", INT)
            if isinstance(op, ast.Div):
                return Ex(f"py::truediv({left.code}, {right.code})", FLOAT)
            sym = {ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^"}.get(type(op))
            if sym:
                return Ex(f"{left.paren} {sym} {right.paren}", INT, atom=False)
        if lt in (INT, FLOAT) and rt in (INT, FLOAT):
            a, b = self.as_float(left, node), self.as_float(right, node)
            a = a if left.type == INT else left.paren
            b = b if right.type == INT else right.paren
            sym = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}.get(type(op))
            if sym:
                return Ex(f"{a} {sym} {b}", FLOAT, atom=False)
            fn = {ast.Div: "fdiv", ast.FloorDiv: "ffloordiv", ast.Mod: "fmod"}.get(type(op))
            if fn:
                return Ex(f"py::{fn}({a}, {b})", FLOAT)
        if lt == STR and rt == STR and isinstance(op, ast.Add):
            return Ex(f"{left.own} + {right.ref}", STR, atom=False)
        if isinstance(op, ast.Mult) and {lt, rt} == {STR, INT}:
            s, n = (left, right) if lt == STR else (right, left)
            if lt != STR and not self.pure(left) and not self.pure(right):
                self.fail(node, "write the string first: s * n (Python evaluates the operands left to right)")
            return Ex(f"py::str_repeat({s.ref}, {n.code})", STR)
        if isinstance(lt, ListT) and lt == rt and isinstance(op, ast.Add):
            self.need("list")
            return Ex(f"{left.paren}.concat({right.ref})", lt)
        list_times_int = (isinstance(lt, ListT) and rt == INT) or (isinstance(rt, ListT) and lt == INT)
        if isinstance(op, ast.Mult) and list_times_int:
            self.need("list")
            if isinstance(lt, ListT):
                return Ex(f"{left.paren}.repeat({right.code})", lt)
            if not self.pure(left):
                self.fail(node, "write the list first: [..] * n")
            return Ex(f"{right.paren}.repeat({left.code})", rt)
        if isinstance(lt, SetT) and lt == rt:
            fn = {ast.BitOr: "union", ast.BitAnd: "intersection", ast.Sub: "difference",
                  ast.BitXor: "symmetric_difference"}.get(type(op))
            if fn:
                self.need("set")
                return Ex(f"{left.paren}.{fn}({right.ref})", lt)
        if lt == STR and isinstance(op, ast.Mod):
            self.fail(node, "%-formatting of strings is not supported; use an f-string")
        sym = type(op).__name__
        self.fail(node, f"the operator {sym} is not supported between {lt} and {rt}")

    def _pow_ex(self, node, base: Ex, exp: Ex) -> Ex:
        exp_node = node.value if isinstance(node, ast.AugAssign) else node.right
        if base.type == INT and exp.type == INT:
            k = self.const_int(exp_node)
            if k is None:
                self.fail(node, "int ** int needs a constant exponent: its result is an int for a positive "
                                "exponent and a float for a negative one")
            if k >= 0:
                return Ex(f"py::pow({base.code}, {exp.code})", INT)
            return Ex(f"py::fpow({base.paren} as f64, {exp.code} as f64)", FLOAT)
        return Ex(f"py::fpow({self.as_float(base, node)}, {self.as_float(exp, node)})", FLOAT)

    def pure(self, ex: Ex) -> bool:
        return ex.place or ex.lit or ex.code.lstrip("-").replace(".", "").replace("_", "").isalnum()

    def e_BoolOp(self, node: ast.BoolOp, expect=None) -> Ex:
        values = []
        before = self.assigned
        expect = expect or self.peek_type(node.values)
        for i, v in enumerate(node.values):
            values.append(self.expr(v, expect=expect))
            if i == 0:
                after_first = self.assigned
        self.assigned = after_first if before is not None else before
        is_and = isinstance(node.op, ast.And)
        if all(v.type == BOOL for v in values):
            sym = " && " if is_and else " || "
            return Ex(sym.join(v.paren for v in values), BOOL, atom=False)
        t = values[0].type
        for v, n in zip(values, node.values):
            if v.type != t:
                self.fail(n, f"`{'and' if is_and else 'or'}` returns one of its operands, so they must have "
                             f"the same type ({t} and {v.type})")
        # x or y: x if x is true, else y.
        code = values[-1].own
        for v in reversed(values[:-1]):
            tmp = self.tmp("v")
            test = self.truth(Ex(tmp, t, place=True))
            if is_and:
                code = f"{{ let {tmp} = {v.own}; if {test} {{ {code} }} else {{ {tmp} }} }}"
            else:
                code = f"{{ let {tmp} = {v.own}; if {test} {{ {tmp} }} else {{ {code} }} }}"
        return Ex(code, t)

    def e_Compare(self, node: ast.Compare, expect=None) -> Ex:
        if self.is_main_guard(node):
            return Ex("true", BOOL)
        operands = [node.left] + node.comparators
        expect = self.peek_type(operands) if any(
            isinstance(o, (ast.List, ast.Dict)) and not (o.elts if isinstance(o, ast.List) else o.keys)
            for o in operands) else None
        exs = [self.expr(operands[0], expect=expect)]
        before = self.assigned
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn)) and self.is_range_call(operands[1]):
            self.expect_type(exs[0], INT, node.left, "the value tested against a range")
            r = operands[1]
            args = [self.expect_type(self.expr(a), INT, a, "a range() argument").code for a in r.args]
            if not 1 <= len(args) <= 3 or r.keywords:
                self.fail(r, "range() takes 1 to 3 int arguments")
            if len(args) == 1:
                args = ["0", args[0], "1"]
            elif len(args) == 2:
                args.append("1")
            code = f"py::range_contains({', '.join(args)}, {exs[0].code})"
            if isinstance(node.ops[0], ast.NotIn):
                code = f"!{code}"
            return Ex(code, BOOL, atom=False)
        if len(node.ops) == 1:
            exs.append(self.expr(operands[1], expect=expect))
            return Ex(self.compare(node.ops[0], exs[0], exs[1], node), BOOL, atom=False)
        # a < b < c: each operand evaluated once, stop at the first false.
        first = self.tmp("c")
        lets = [f"let {first} = {exs[0].own};"]
        prev = Ex(first, exs[0].type, place=True)
        chain = []
        for op, right_node in zip(node.ops, node.comparators):
            r = self.expr(right_node)
            tmp = self.tmp("c")
            chain.append((op, tmp, r, prev))
            prev = Ex(tmp, r.type, place=True)
        self.assigned = before
        # Build nested: { let c1 = a; let c2 = b; c1 < c2 && { let c3 = c; c2 < c3 } }
        code = None
        for op, tmp, r, left in reversed(chain):
            test = self.compare(op, left, Ex(tmp, r.type, place=True), node)
            inner = f"let {tmp} = {r.own}; {test}"
            if code is not None:
                inner = f"{inner} && {code}"
            code = f"{{ {inner} }}"
        return Ex(f"{{ {lets[0]} {code} }}", BOOL)

    def is_range_call(self, node: ast.expr) -> bool:
        return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "range" \
            and self.is_builtin("range")

    def compare(self, op: ast.cmpop, a: Ex, b: Ex, node) -> str:
        at, bt = a.type, b.type
        if isinstance(op, (ast.Is, ast.IsNot)):
            self.fail(node, "`is` is not supported (it compares object identity); use ==")
        if isinstance(op, (ast.In, ast.NotIn)):
            code = self.membership(a, b, node)
            return code if isinstance(op, ast.In) else f"!({code})"
        sym = CMP_OPS[type(op)]
        if at == bt and at in (INT, FLOAT, BOOL, STR):
            return f"{a.paren} {sym} {b.paren}"
        if {at, bt} == {INT, FLOAT}:
            if at == INT:
                o = f"py::cmp_int_float({a.code}, {b.code})"
            else:
                o = f"py::cmp_int_float({b.code}, {a.code}).map(std::cmp::Ordering::reverse)"
            check = {ast.Lt: "Some(std::cmp::Ordering::Less)", ast.Gt: "Some(std::cmp::Ordering::Greater)",
                     ast.Eq: "Some(std::cmp::Ordering::Equal)"}
            t = type(op)
            if t in check:
                return f"{o} == {check[t]}"
            if t is ast.NotEq:
                return f"{o} != Some(std::cmp::Ordering::Equal)"
            if t is ast.LtE:
                return f"matches!({o}, Some(std::cmp::Ordering::Less | std::cmp::Ordering::Equal))"
            return f"matches!({o}, Some(std::cmp::Ordering::Greater | std::cmp::Ordering::Equal))"
        if at != bt:
            self.fail(node, f"comparing {at} with {bt} is not supported")
        if isinstance(op, (ast.Eq, ast.NotEq)):
            if isinstance(at, IterT):
                self.fail(node, "comparing iterators is not supported")
            self.need_for_type(at)
            code = f"{a.paren}.py_eq({b.ref})"
            return code if isinstance(op, ast.Eq) else f"!{code}"
        if not orderable(at):
            self.fail(node, f"`{sym}` is not supported for {at}")
        self.need_for_type(at)
        return f"{a.paren}.{CMP_TRAIT[type(op)]}({b.ref})"

    def need_for_type(self, t: Type) -> None:
        if isinstance(t, ListT):
            self.need("list")
        elif isinstance(t, DictT):
            self.need("dict")
        elif isinstance(t, SetT):
            self.need("set")
        for s in self.subtypes(t):
            self.need_for_type(s)

    def membership(self, item: Ex, container: Ex, node) -> str:
        ct = container.type
        if ct == STR:
            if item.type != STR:
                self.fail(node, f"`in` a str needs a str, not {item.type}")
            return f"{container.paren}.contains({item.ref})"
        if isinstance(ct, ListT):
            self.check_assignable(ct.item, item, node, "the item")
            self.need("list")
            return f"{container.paren}.contains({item.ref})"
        if isinstance(ct, DictT):
            self.check_assignable(ct.key, item, node, "the key")
            self.need("dict")
            return f"{container.paren}.contains({item.ref})"
        if isinstance(ct, SetT):
            self.check_assignable(ct.item, item, node, "the item")
            self.need("set")
            return f"{container.paren}.contains({item.ref})"
        if isinstance(ct, TupleT):
            if any(t != item.type for t in ct.items):
                self.fail(node, "`in` a tuple needs all items to have the item's type")
            tmp, x = self.tmp("tuple"), self.tmp("x")
            checks = " || ".join(f"{tmp}.{i}.py_eq_item(&{x})" for i in range(len(ct.items)))
            return f"{{ let {x} = {item.own}; let {tmp} = {container.own}; {checks} }}"
        if isinstance(ct, IterT) and ct.item == item.type and container.code.startswith("py::range_args"):
            pass
        self.fail(node, f"`in` is not supported for {ct}")

    # ------------------------------------------------------------ subscripts and attributes

    def e_Subscript(self, node: ast.Subscript, expect=None) -> Ex:
        obj = self.expr(node.value)
        if isinstance(node.slice, ast.Slice):
            return self.slice(obj, node.slice, node)
        if isinstance(obj.type, TupleT):
            k = self.const_int(node.slice)
            if k is None:
                self.fail(node, "tuple indexes must be int constants (the item type depends on the index)")
            n = len(obj.type.items)
            if not -n <= k < n:
                self.fail(node, "tuple index out of range (Python raises IndexError)")
            k %= n
            return Ex(f"{obj.paren}.{k}", obj.type.items[k], place=obj.place)
        key = self.expr(node.slice, expect=obj.type.key if isinstance(obj.type, DictT) else None)
        return self.subscript_load(obj, key, node)

    def subscript_load(self, obj: Ex, key: Ex, node) -> Ex:
        t = obj.type
        if isinstance(t, ListT):
            self.expect_type(key, INT, node, "a list index")
            self.need("list")
            return Ex(f"{obj.paren}.get({key.code})", t.item)
        if isinstance(t, DictT):
            self.check_assignable(t.key, key, node, "the key")
            self.need("dict")
            if t.key == STR:
                self.need_unicode("printable")
            return Ex(f"{obj.paren}.get({key.ref})", t.value)
        if t == STR:
            self.expect_type(key, INT, node, "a string index")
            return Ex(f"py::str_index({obj.ref}, {key.code})", STR)
        self.fail(node, f"a {t} cannot be indexed")

    def subscript_store(self, obj: Ex, key: Ex, value: Ex, node) -> None:
        t = obj.type
        if isinstance(t, ListT):
            self.expect_type(key, INT, node, "a list index")
            self.check_assignable(t.item, value, node, "the list item")
            self.emit(f"{obj.paren}.set({key.code}, {value.own});")
            return
        if isinstance(t, DictT):
            self.check_assignable(t.key, key, node, "the key")
            self.check_assignable(t.value, value, node, "the value")
            self.emit(f"{obj.paren}.set({key.own}, {value.own});")
            return
        if t == STR:
            self.fail(node, "strings cannot be changed in place (Python raises TypeError)")
        self.fail(node, f"cannot assign an item of a {t}")

    def slice(self, obj: Ex, s: ast.Slice, node) -> Ex:
        def part(n):
            if n is None:
                return "None"
            ex = self.expect_type(self.expr(n), INT, n, "a slice bound")
            return f"Some({ex.code})"
        a, b, c = part(s.lower), part(s.upper), part(s.step)
        if isinstance(obj.type, ListT):
            self.need("list")
            return Ex(f"{obj.paren}.slice({a}, {b}, {c})", obj.type)
        if obj.type == STR:
            return Ex(f"py::str_slice({obj.ref}, {a}, {b}, {c})", STR)
        self.fail(node, f"a {obj.type} cannot be sliced")

    def e_Attribute(self, node: ast.Attribute, expect=None) -> Ex:
        if isinstance(node.value, ast.Name) and node.value.id == self.math_alias and self.is_builtin(node.value.id):
            if node.attr in MATH_CONSTS:
                return Ex(MATH_CONSTS[node.attr], FLOAT)
            self.fail(node, f"math.{node.attr} is only supported when called" if node.attr in MATH_FUNCS
                      else f"math.{node.attr} is not supported")
        obj = self.expr(node.value)
        return self.attribute(obj, node)

    def attribute(self, obj: Ex, node: ast.Attribute) -> Ex:
        t = obj.type
        if isinstance(t, ClassT):
            info = self.classes[t.name]
            if node.attr in info.fields:
                return Ex(f"{obj.paren}.{self.field_ident(node.attr)}()", info.fields[node.attr])
            if node.attr in info.methods:
                self.fail(node, "methods are only supported when called")
            self.fail(node, f"`{t.name}` has no attribute `{node.attr}` (Python raises AttributeError)")
        self.fail(node, f"attribute `{node.attr}` of a {t} is not supported")

    def set_attribute(self, obj: Ex, target: ast.Attribute, value: Ex, node) -> None:
        t = obj.type
        if not isinstance(t, ClassT):
            self.fail(node, f"cannot set attributes on a {t}")
        info = self.classes[t.name]
        if target.attr not in info.fields:
            self.fail(node, f"`{t.name}` has no attribute `{target.attr}`; set every attribute in __init__")
        want = info.fields[target.attr]
        self.check_assignable(want, value, node, f"`{target.attr}`")
        if value.place or value.code.replace("_", "").isalnum():
            self.emit(f"{obj.paren}.set_{self.setter(target.attr)}({value.own});")
        else:
            tmp = self.tmp("value")
            self.emit(f"let {tmp} = {value.own};")
            self.emit(f"{obj.paren}.set_{self.setter(target.attr)}({tmp});")

    # ------------------------------------------------------------ calls

    def e_Call(self, node: ast.Call, expect=None) -> Ex:
        for a in node.args:
            if isinstance(a, ast.Starred):
                self.fail(a, "*args unpacking is not supported")
        for k in node.keywords:
            if k.arg is None:
                self.fail(k.value, "**kwargs unpacking is not supported")
        f = node.func
        if isinstance(f, ast.Name):
            name = f.id
            if name in self.functions and self.is_global(name):
                return self.call_function(self.functions[name], node)
            if name in self.classes and self.is_global(name):
                return self.construct(self.classes[name], node)
            if name in self.from_math and self.is_global(name):
                return self.call_math(self.from_math[name], node)
            if self.is_builtin(name):
                return self.call_builtin(name, node, expect)
            v = self.lookup_local(name)
            self.fail(node, f"`{name}` is a {v.type if v else 'variable'}, not a function")
        if isinstance(f, ast.Attribute):
            if isinstance(f.value, ast.Name) and f.value.id == self.math_alias and self.is_builtin(f.value.id):
                return self.call_math(f.attr, node)
            if isinstance(f.value, ast.Constant) and isinstance(f.value.value, str) and f.attr == "format":
                self.fail(node, "str.format is not supported; use an f-string")
            obj = self.expr(f.value)
            return self.call_method(obj, f.attr, node, expect)
        self.fail(node, "only calls of named functions and methods are supported")

    def is_global(self, name: str) -> bool:
        return not (self.scope and name in self.scope.locals)

    def bind_args(self, params: list[Param], node: ast.Call, what: str) -> list[str]:
        """Rust arguments in parameter order, evaluated in Python's order."""
        if len(node.args) > len(params):
            self.fail(node, f"{what} takes {len(params)} arguments but gets {len(node.args)} (Python raises TypeError)")
        given: dict[str, tuple[int, ast.expr]] = {}
        order: list[tuple[str, ast.expr]] = []
        for p, a in zip(params, node.args):
            given[p.name] = (len(order), a)
            order.append((p.name, a))
        names = [p.name for p in params]
        for k in node.keywords:
            if k.arg not in names:
                self.fail(k.value, f"{what} has no parameter `{k.arg}` (Python raises TypeError)")
            if k.arg in given:
                self.fail(k.value, f"{what} gets `{k.arg}` twice (Python raises TypeError)")
            given[k.arg] = (len(order), k.value)
            order.append((k.arg, k.value))
        ptypes = {p.name: p.type for p in params}
        values: dict[str, Ex] = {}
        for pname, a in order:
            ex = self.expr(a, expect=ptypes[pname])
            self.check_assignable(ptypes[pname], ex, a, f"parameter `{pname}`")
            values[pname] = ex
        result = []
        in_order = [n for n, _ in order] == [n for n in names if n in given]
        lets = []
        for p in params:
            if p.name in values:
                ex = values[p.name]
                if in_order or self.pure(ex):
                    result.append(ex.own)
                else:
                    result.append(None)
            elif p.default is not None:
                result.append(self.expr(p.default, expect=p.type).own)
            else:
                self.fail(node, f"{what} is missing the argument `{p.name}` (Python raises TypeError)")
        if not in_order and None in result:
            # Keyword arguments in a different order: evaluate into temps first.
            tmps = {}
            for pname, _ in order:
                tmps[pname] = self.tmp("arg")
                lets.append(f"let {tmps[pname]} = {values[pname].own};")
            result = [tmps[p.name] if p.name in tmps else r for p, r in zip(params, result)]
        return result, lets

    @staticmethod
    def with_lets(code: str, lets: list[str]) -> str:
        if not lets:
            return code
        return "{ " + " ".join(lets) + f" {code} }}"

    def call_function(self, sig: Sig, node: ast.Call) -> Ex:
        args, lets = self.bind_args(sig.params, node, f"{sig.name}()")
        return Ex(self.with_lets(f"{sig.rust}({', '.join(args)})", lets), sig.ret)

    def construct(self, info: ClassInfo, node: ast.Call) -> Ex:
        if info.dataclass:
            params = [Param(f, t, info.defaults.get(f)) for f, t in info.fields.items()]
        elif "__init__" in info.methods:
            params = info.methods["__init__"].params
        else:
            params = []
        args, lets = self.bind_args(params, node, f"{info.name}()")
        return Ex(self.with_lets(f"{info.rust}::new({', '.join(args)})", lets), info.type)

    def call_method(self, obj: Ex, name: str, node: ast.Call, expect) -> Ex:
        t = obj.type
        if isinstance(t, ClassT):
            info = self.classes[t.name]
            if name not in info.methods or name.startswith("__"):
                self.fail(node, f"`{t.name}` has no method `{name}`")
            sig = info.methods[name]
            args, lets = self.bind_args(sig.params, node, f"{t.name}.{name}()")
            return Ex(self.with_lets(f"{obj.paren}.{sig.rust}({', '.join(args)})", lets), sig.ret)
        if isinstance(t, ListT):
            return self.list_method(obj, name, node)
        if isinstance(t, DictT):
            return self.dict_method(obj, name, node)
        if isinstance(t, SetT):
            return self.set_method(obj, name, node)
        if t == STR:
            return self.str_method(obj, name, node)
        self.fail(node, f"method `{name}` of a {t} is not supported")

    def args_exact(self, node: ast.Call, lo: int, hi: int, what: str, keywords: tuple = ()) -> None:
        if not lo <= len(node.args) <= hi:
            self.fail(node, f"{what} takes {lo if lo == hi else f'{lo} to {hi}'} positional arguments here")
        for k in node.keywords:
            if k.arg not in keywords:
                self.fail(k.value, f"the keyword argument `{k.arg}` of {what} is not supported")

    def list_method(self, obj: Ex, name: str, node: ast.Call) -> Ex:
        t: ListT = obj.type
        self.need("list")
        o = obj.paren
        if name == "append":
            self.args_exact(node, 1, 1, "append()")
            x = self.expr(node.args[0], expect=t.item)
            self.check_assignable(t.item, x, node.args[0], "the item")
            return Ex(f"{o}.append({x.own})", NONE)
        if name == "extend":
            self.args_exact(node, 1, 1, "extend()")
            a = node.args[0]
            if isinstance(a, ast.GeneratorExp):
                self.fail(a, "extend() with a generator is not supported; use a list comprehension")
            items = self.collect(a, node)
            if items.type.item != t.item:
                self.fail(a, f"cannot extend a {t} with items of type {items.type.item}")
            return Ex(f"{o}.extend({items.code})", NONE)
        if name == "insert":
            self.args_exact(node, 2, 2, "insert()")
            i = self.expect_type(self.expr(node.args[0]), INT, node.args[0], "the index")
            x = self.expr(node.args[1], expect=t.item)
            self.check_assignable(t.item, x, node.args[1], "the item")
            return Ex(f"{o}.insert({i.code}, {x.own})", NONE)
        if name == "pop":
            self.args_exact(node, 0, 1, "pop()")
            if node.args:
                i = self.expect_type(self.expr(node.args[0]), INT, node.args[0], "the index")
                return Ex(f"{o}.pop_at({i.code})", t.item)
            return Ex(f"{o}.pop()", t.item)
        if name in ("remove", "index", "count"):
            self.args_exact(node, 1, 1, f"{name}()")
            x = self.expr(node.args[0], expect=t.item)
            self.check_assignable(t.item, x, node.args[0], "the item")
            self.need_for_type(t.item)
            ret = NONE if name == "remove" else INT
            return Ex(f"{o}.{name}({x.ref})", ret)
        if name == "sort":
            self.args_exact(node, 0, 0, "sort()", ("key", "reverse"))
            return self.sort_call(obj, node, in_place=True)
        if name == "reverse":
            self.args_exact(node, 0, 0, "reverse()")
            return Ex(f"{o}.reverse()", NONE)
        if name == "clear":
            self.args_exact(node, 0, 0, "clear()")
            return Ex(f"{o}.clear()", NONE)
        if name == "copy":
            self.args_exact(node, 0, 0, "copy()")
            return Ex(f"{o}.copy()", t)
        self.fail(node, f"list.{name}() is not supported")

    def sort_call(self, items: Ex, node: ast.Call, in_place: bool) -> Ex:
        kw = {k.arg: k.value for k in node.keywords}
        reverse = "false"
        if "reverse" in kw:
            r = self.expr(kw["reverse"])
            reverse = self.expect_type(r, BOOL, kw["reverse"], "reverse=").code
        item_t = items.type.item
        if "key" in kw:
            if items.unordered:
                self.fail(node, "sorting a set with key= keeps ties in CPython's internal set order; "
                                "sort without key= first")
            key_fn, key_t = self.key_function(kw["key"], item_t)
            if not orderable(key_t):
                self.fail(kw["key"], f"sorting by {key_t} is not supported")
            self.need_for_type(key_t)
            if in_place:
                return Ex(f"{items.paren}.sort_by_key({reverse}, {key_fn})", NONE)
            return Ex(f"py::sorted_by_key({items.code}, {reverse}, {key_fn})", ListT(item_t))
        if not orderable(item_t):
            self.fail(node, f"sorting {item_t} values is not supported (Python raises TypeError); use key=")
        self.need_for_type(item_t)
        if in_place:
            return Ex(f"{items.paren}.sort({reverse})", NONE)
        return Ex(f"py::sorted({items.code}, {reverse})", ListT(item_t))

    def key_function(self, node: ast.expr, item_t: Type) -> tuple[str, Type]:
        """key= as a Rust closure taking &item."""
        x = self.tmp("x")
        if isinstance(node, ast.Lambda):
            a = node.args
            if len(a.args) != 1 or a.vararg or a.kwarg or a.kwonlyargs or a.defaults:
                self.fail(node, "key= lambdas must take exactly one argument")
            pname = a.args[0].arg
            self.types[a.args[0]] = item_t
            saved_vars = dict(self.scope.vars)
            saved_assigned = self.assigned
            saved_direct = set(self.scope.direct_loop_vars)
            self.scope.vars[pname] = Var(item_t, x)
            self.scope.direct_loop_vars.add(pname)
            self.assigned = (self.assigned or set()) | {pname}
            body = self.expr(node.body)
            self.scope.vars, self.assigned = saved_vars, saved_assigned
            self.scope.direct_loop_vars = saved_direct
            return f"|{x}: &{item_t.rust()}| {{ let {x}: {item_t.rust()} = {x}.clone(); {body.own} }}", body.type
        if isinstance(node, ast.Name):
            fake = ast.Call(func=node, args=[ast.Name(id="\0item", ctx=ast.Load())], keywords=[])
            ast.copy_location(fake, node)
            ast.copy_location(fake.args[0], node)
            self.scope.vars["\0item"] = Var(item_t, x)
            if self.assigned is not None:
                self.assigned.add("\0item")
            self.scope.locals.add("\0item")
            try:
                body = self.expr(fake)
            finally:
                self.scope.vars.pop("\0item", None)
                self.scope.locals.discard("\0item")
                if self.assigned is not None:
                    self.assigned.discard("\0item")
            return f"|{x}: &{item_t.rust()}| {{ let {x}: {item_t.rust()} = {x}.clone(); {body.own} }}", body.type
        self.fail(node, "key= must be a lambda or a function name")

    def dict_method(self, obj: Ex, name: str, node: ast.Call) -> Ex:
        t: DictT = obj.type
        self.need("dict")
        o = obj.paren
        if name == "get":
            self.args_exact(node, 1, 2, "get()")
            if len(node.args) == 1:
                self.fail(node, "dict.get(key) without a default can return None, which is not supported; "
                                "use get(key, default)")
            k = self.expr(node.args[0], expect=t.key)
            self.check_assignable(t.key, k, node.args[0], "the key")
            d = self.expr(node.args[1], expect=t.value)
            self.check_assignable(t.value, d, node.args[1], "the default")
            return Ex(f"{o}.get_or({k.ref}, {d.own})", t.value)
        if name in ("keys", "values", "items"):
            self.args_exact(node, 0, 0, f"{name}()")
            it = {"keys": t.key, "values": t.value, "items": TupleT((t.key, t.value))}[name]
            return Ex(f"{o}.{name}()", IterT(it))
        if name == "pop":
            self.args_exact(node, 1, 2, "pop()")
            k = self.expr(node.args[0], expect=t.key)
            self.check_assignable(t.key, k, node.args[0], "the key")
            if t.key == STR:
                self.need_unicode("printable")
            if len(node.args) == 2:
                d = self.expr(node.args[1], expect=t.value)
                self.check_assignable(t.value, d, node.args[1], "the default")
                return Ex(f"{o}.pop_or({k.ref}, {d.own})", t.value)
            return Ex(f"{o}.pop({k.ref})", t.value)
        if name == "setdefault":
            self.args_exact(node, 2, 2, "setdefault()")
            k = self.expr(node.args[0], expect=t.key)
            self.check_assignable(t.key, k, node.args[0], "the key")
            d = self.expr(node.args[1], expect=t.value)
            self.check_assignable(t.value, d, node.args[1], "the default")
            return Ex(f"{o}.setdefault({k.own}, {d.own})", t.value)
        if name in ("clear", "copy"):
            self.args_exact(node, 0, 0, f"{name}()")
            return Ex(f"{o}.{name}()", NONE if name == "clear" else t)
        if name == "update":
            self.args_exact(node, 1, 1, "update()")
            other = self.expr(node.args[0], expect=t)
            self.check_assignable(t, other, node.args[0], "the argument")
            return Ex(f"{o}.update({other.ref})", NONE)
        self.fail(node, f"dict.{name}() is not supported")

    def set_method(self, obj: Ex, name: str, node: ast.Call) -> Ex:
        t: SetT = obj.type
        self.need("set")
        o = obj.paren
        if name in ("add", "remove", "discard"):
            self.args_exact(node, 1, 1, f"{name}()")
            x = self.expr(node.args[0], expect=t.item)
            self.check_assignable(t.item, x, node.args[0], "the item")
            if name == "remove" and t.item == STR:
                self.need_unicode("printable")
            arg = x.own if name == "add" else x.ref
            return Ex(f"{o}.{name}({arg})", NONE)
        if name in ("clear", "copy"):
            self.args_exact(node, 0, 0, f"{name}()")
            return Ex(f"{o}.{name}()", NONE if name == "clear" else t)
        if name in ("union", "intersection", "difference", "symmetric_difference", "issubset", "issuperset"):
            self.args_exact(node, 1, 1, f"{name}()")
            other = self.expr(node.args[0], expect=t)
            if other.type != t:
                self.fail(node.args[0], f"{name}() needs another {t} here, not {other.type}")
            ret = BOOL if name.startswith("is") else t
            return Ex(f"{o}.{name}({other.ref})", ret)
        if name == "update":
            self.args_exact(node, 1, 1, "update()")
            items = self.collect(node.args[0], node, allow_unordered=True)
            if items.type.item != t.item:
                self.fail(node.args[0], f"cannot add {items.type.item} items to a {t}")
            return Ex(f"{o}.update({items.code})", NONE)
        if name == "pop":
            self.fail(node, "set.pop() removes an item chosen by CPython's internal order; not supported")
        self.fail(node, f"set.{name}() is not supported")

    def str_method(self, obj: Ex, name: str, node: ast.Call) -> Ex:
        self.need("strmethods")
        o = obj.ref

        def str_arg(i: int, what: str) -> Ex:
            return self.expect_type(self.expr(node.args[i]), STR, node.args[i], what)

        def int_arg(i: int, what: str) -> Ex:
            return self.expect_type(self.expr(node.args[i]), INT, node.args[i], what)

        if name in ("upper", "lower"):
            self.args_exact(node, 0, 0, f"{name}()")
            if name == "upper":
                self.need_unicode("to_upper")
            else:
                self.need_unicode("to_lower", "cased", "case_ignorable")
            return Ex(f"py::{name}({o})", STR)
        if name in ("strip", "lstrip", "rstrip"):
            self.args_exact(node, 0, 1, f"{name}()")
            if node.args:
                c = str_arg(0, "the characters to strip")
                return Ex(f"py::{name}_chars({o}, {c.ref})", STR)
            self.need_unicode("space")
            return Ex(f"py::{name}({o})", STR)
        if name == "split":
            self.args_exact(node, 0, 2, "split()", ("sep", "maxsplit"))
            kw = {k.arg: k.value for k in node.keywords}
            sep_node = node.args[0] if node.args else kw.get("sep")
            max_node = node.args[1] if len(node.args) > 1 else kw.get("maxsplit")
            if len(node.args) >= 1 and "sep" in kw or len(node.args) == 2 and "maxsplit" in kw:
                self.fail(node, "split() gets an argument twice")
            maxsplit = "-1"
            if max_node is not None:
                maxsplit = self.expect_type(self.expr(max_node), INT, max_node, "maxsplit").code
            self.need("list")
            if sep_node is None or (isinstance(sep_node, ast.Constant) and sep_node.value is None):
                self.need_unicode("space")
                return Ex(f"py::split_ws({o}, {maxsplit})", ListT(STR))
            sep = self.expect_type(self.expr(sep_node), STR, sep_node, "the separator")
            return Ex(f"py::split({o}, {sep.ref}, {maxsplit})", ListT(STR))
        if name == "join":
            self.args_exact(node, 1, 1, "join()")
            items = self.collect(node.args[0], node, item=STR)
            if items.type.item != STR:
                self.fail(node.args[0], f"join() needs str items, not {items.type.item}")
            return Ex(f"py::join({o}, {items.code})", STR)
        if name == "replace":
            self.args_exact(node, 2, 3, "replace()")
            a, b = str_arg(0, "old"), str_arg(1, "new")
            n = int_arg(2, "count").code if len(node.args) == 3 else "-1"
            return Ex(f"py::replace({o}, {a.ref}, {b.ref}, {n})", STR)
        if name in ("startswith", "endswith"):
            self.args_exact(node, 1, 1, f"{name}()")
            if isinstance(node.args[0], ast.Tuple):
                self.fail(node.args[0], f"{name}() with a tuple is not supported")
            a = str_arg(0, "the prefix" if name == "startswith" else "the suffix")
            rust = "starts_with" if name == "startswith" else "ends_with"
            return Ex(f"{obj.paren}.{rust}({a.ref})", BOOL)
        if name in ("find", "rfind", "count", "index"):
            self.args_exact(node, 1, 1, f"{name}()")
            a = str_arg(0, "the substring")
            fn = {"index": "str_find_index"}.get(name, name)
            return Ex(f"py::{fn}({o}, {a.ref})", INT)
        if name in ("isdigit", "isalpha", "isalnum", "isspace", "isupper", "islower", "isdecimal", "isnumeric"):
            self.args_exact(node, 0, 0, f"{name}()")
            uni = {"isdigit": ["digit"], "isalpha": ["alpha"], "isalnum": ["alpha", "decimal", "digit", "numeric"],
                   "isspace": ["space"], "isupper": ["upper", "lower", "title"], "islower": ["upper", "lower", "title"],
                   "isdecimal": ["decimal"], "isnumeric": ["numeric"]}[name]
            self.need_unicode(*uni)
            return Ex(f"py::{name}({o})", BOOL)
        if name in ("ljust", "rjust", "center"):
            self.args_exact(node, 1, 2, f"{name}()")
            w = int_arg(0, "the width")
            fill = str_arg(1, "the fill character").ref if len(node.args) == 2 else '" "'
            return Ex(f"py::{name}({o}, {w.code}, {fill})", STR)
        if name == "zfill":
            self.args_exact(node, 1, 1, "zfill()")
            w = int_arg(0, "the width")
            return Ex(f"py::zfill({o}, {w.code})", STR)
        if name == "format":
            self.fail(node, "str.format is not supported; use an f-string")
        self.fail(node, f"str.{name}() is not supported")

    def call_math(self, name: str, node: ast.Call) -> Ex:
        if name not in MATH_FUNCS:
            self.fail(node, f"math.{name} is not supported: results of other math functions can differ in the "
                            "last bit between C libraries")
        self.args_exact(node, 1, 1, f"math.{name}()")
        x = self.expr(node.args[0])
        if name == "isqrt":
            self.expect_type(x, INT, node.args[0], "the argument")
            return Ex(f"py::isqrt({x.code})", INT)
        if x.type not in (INT, FLOAT):
            self.fail(node.args[0], f"math.{name}() needs a number, not {x.type}")
        if name in ("floor", "ceil") and x.type == INT:
            return x
        f = self.as_float(x, node) if x.type == INT else x.paren
        if name in ("floor", "ceil", "sqrt"):
            return Ex(f"py::{name}({f})", INT if name != "sqrt" else FLOAT)
        if name == "fabs":
            return Ex(f"{f}.abs()", FLOAT)
        rust = {"isnan": "is_nan", "isinf": "is_infinite", "isfinite": "is_finite"}[name]
        return Ex(f"{f}.{rust}()", BOOL)

    def call_builtin(self, name: str, node: ast.Call, expect) -> Ex:
        method = getattr(self, "b_" + name, None)
        if method is None:
            hints = {
                "isinstance": "isinstance() is not needed: every value has one static type",
                "type": "type() is not supported", "id": "id() exposes memory addresses",
                "hash": "hash() of str is randomised per run in Python",
                "eval": "eval() runs code only known at run time", "exec": "exec() runs code only known at run time",
                "open": "file access is not supported", "getattr": "getattr() is not supported",
                "setattr": "setattr() is not supported", "iter": "iter() is not supported",
                "next": "next() is not supported", "map": "map() is not supported; use a list comprehension",
                "filter": "filter() is not supported; use a list comprehension",
                "tuple": "tuple() is not supported (the length must be known); write the tuple out",
                "super": "inheritance is not supported", "format": "format() is not supported; use an f-string",
            }
            self.fail(node, hints.get(name, f"`{name}` is not defined or not supported"))
        return method(node, expect)

    def b_print(self, node: ast.Call, expect) -> Ex:
        kw = {k.arg: k.value for k in node.keywords}
        for k in kw:
            if k not in ("sep", "end"):
                self.fail(kw[k], f"print(..., {k}=...) is not supported")
        sep = " "
        if "sep" in kw:
            if not (isinstance(kw["sep"], ast.Constant) and isinstance(kw["sep"].value, str)):
                self.fail(kw["sep"], "sep= must be a string literal")
            sep = kw["sep"].value
            self.note_text(sep)
        args = [self.expr(a) for a in node.args]
        lets = []
        scalar = (INT, FLOAT, BOOL, STR)
        if any(args[i].type not in scalar and not all(self.pure(x) for x in args[i + 1:])
               for i in range(len(args) - 1)):
            # Python evaluates every argument before converting any to text, so a
            # later argument can change what an earlier list or object prints.
            # (Numbers and strings are values: their text cannot change.)
            bound = []
            for a in args:
                t = self.tmp("arg")
                lets.append(f"let {t} = {a.own};")
                bound.append(Ex(t, a.type, place=True))
            args = bound
        end_code = None
        if "end" in kw:
            e = self.expr(kw["end"])
            self.expect_type(e, STR, kw["end"], "end=")
            end_code = e.ref
        if len(args) == 1 and args[0].type == STR:
            line = args[0].own
        elif len(args) == 1 and args[0].type == INT:
            line = f"{args[0].paren}.to_string()"
        elif not args:
            line = "String::new()"
        else:
            fmt = self.rust_str(sep)[1:-1].replace("{", "{{").replace("}", "}}").join(["{}"] * len(args))
            line = f'format!("{fmt}", {", ".join(self.display_arg(a) for a in args)})'
        if end_code is None:
            return Ex(self.with_lets(f"py::print({line})", lets), NONE)
        return Ex(self.with_lets(f"py::print_end({line}, {end_code})", lets), NONE)

    def one_arg(self, node: ast.Call, name: str) -> Ex:
        if len(node.args) != 1 or node.keywords:
            self.fail(node, f"{name}() takes exactly one argument here")
        return self.expr(node.args[0])

    def b_len(self, node, expect) -> Ex:
        if len(node.args) == 1 and isinstance(node.args[0], ast.Call) and isinstance(node.args[0].func, ast.Name) \
                and node.args[0].func.id == "range" and self.is_builtin("range"):
            r = node.args[0]
            args = [self.expect_type(self.expr(a), INT, a, "a range() argument").code for a in r.args]
            if len(args) == 1:
                args = ["0", args[0], "1"]
            elif len(args) == 2:
                args.append("1")
            return Ex(f"py::range_len({', '.join(args)})", INT)
        x = self.one_arg(node, "len")
        t = x.type
        if t == STR:
            return Ex(f"py::str_len({x.ref})", INT)
        if isinstance(t, (ListT, DictT, SetT)):
            self.need_for_type(t)
            return Ex(f"{x.paren}.len()", INT)
        if isinstance(t, TupleT):
            return Ex(f"{{ let _ = {x.own}; {len(t.items)} }}" if not x.place else str(len(t.items)), INT)
        self.fail(node, f"len() of a {t} is not supported")

    def b_int(self, node, expect) -> Ex:
        if len(node.args) == 2:
            self.fail(node, "int() with a base is not supported")
        x = self.one_arg(node, "int")
        if x.type == INT:
            return x
        if x.type == BOOL:
            return Ex(f"({x.paren} as i64)", INT)
        if x.type == FLOAT:
            return Ex(f"py::float_to_int({x.code})", INT)
        if x.type == STR:
            self.need("parse")
            self.need_unicode("space", "decimal_value", "printable")
            return Ex(f"py::parse_int({x.ref})", INT)
        self.fail(node, f"int() of a {x.type} is not supported")

    def b_float(self, node, expect) -> Ex:
        x = self.one_arg(node, "float")
        if x.type == FLOAT:
            return x
        if x.type == INT:
            return Ex(f"({x.paren} as f64)", FLOAT)
        if x.type == STR:
            if isinstance(node.args[0], ast.Constant):
                v = node.args[0].value
                try:
                    return self.float_ex(float(v))
                except ValueError:
                    pass
            self.need("parse")
            self.need_unicode("space", "decimal_value", "printable")
            return Ex(f"py::parse_float({x.ref})", FLOAT)
        self.fail(node, f"float() of a {x.type} is not supported")

    def b_str(self, node, expect) -> Ex:
        x = self.one_arg(node, "str")
        return Ex(self.str_of(x), STR)

    def b_repr(self, node, expect) -> Ex:
        x = self.one_arg(node, "repr")
        return Ex(self.repr_of(x), STR)

    def b_bool(self, node, expect) -> Ex:
        if len(node.args) != 1 or node.keywords:
            self.one_arg(node, "bool")
        return self.condition(node.args[0])

    def b_abs(self, node, expect) -> Ex:
        x = self.one_arg(node, "abs")
        if x.type == INT:
            return Ex(f"py::abs({x.code})", INT)
        if x.type == FLOAT:
            return Ex(f"{x.paren}.abs()", FLOAT)
        self.fail(node, f"abs() of a {x.type} is not supported")

    def b_round(self, node, expect) -> Ex:
        if node.keywords or not 1 <= len(node.args) <= 2:
            self.fail(node, "round() takes one or two arguments here")
        x = self.expr(node.args[0])
        if len(node.args) == 1:
            if x.type == FLOAT:
                return Ex(f"py::round_float({x.code})", INT)
            if x.type == INT:
                return x
        else:
            n = self.expect_type(self.expr(node.args[1]), INT, node.args[1], "ndigits")
            if x.type == FLOAT:
                return Ex(f"py::round_float_to({x.code}, {n.code})", FLOAT)
            if x.type == INT:
                return Ex(f"py::round_int_to({x.code}, {n.code})", INT)
        self.fail(node, f"round() of a {x.type} is not supported")

    def b_divmod(self, node, expect) -> Ex:
        if len(node.args) != 2 or node.keywords:
            self.fail(node, "divmod() takes two arguments")
        a, b = self.expr(node.args[0]), self.expr(node.args[1])
        if a.type == b.type == INT:
            return Ex(f"py::divmod({a.code}, {b.code})", TupleT((INT, INT)))
        if a.type in (INT, FLOAT) and b.type in (INT, FLOAT):
            return Ex(f"py::fdivmod({self.as_float(a, node) if a.type == INT else a.code}, "
                      f"{self.as_float(b, node) if b.type == INT else b.code})", TupleT((FLOAT, FLOAT)))
        self.fail(node, "divmod() needs numbers")

    def b_pow(self, node, expect) -> Ex:
        if len(node.args) != 2 or node.keywords:
            self.fail(node, "pow() with a modulus is not supported")
        fake = ast.BinOp(left=node.args[0], op=ast.Pow(), right=node.args[1])
        ast.copy_location(fake, node)
        return self.e_BinOp(fake)

    def b_chr(self, node, expect) -> Ex:
        x = self.one_arg(node, "chr")
        self.expect_type(x, INT, node, "chr()'s argument")
        self.nonascii = True
        return Ex(f"py::chr({x.code})", STR)

    def b_ord(self, node, expect) -> Ex:
        x = self.one_arg(node, "ord")
        self.expect_type(x, STR, node, "ord()'s argument")
        return Ex(f"py::ord({x.ref})", INT)

    def b_input(self, node, expect) -> Ex:
        if node.keywords or len(node.args) > 1:
            self.fail(node, "input() takes at most one argument")
        self.need("input")
        self.nonascii = True
        prompt = '""'
        if node.args:
            p = self.expr(node.args[0])
            prompt = self.str_of(p, ref=True)
        return Ex(f"py::input({prompt})", STR)

    def b_range(self, node, expect) -> Ex:
        return self.range_iter(node)

    def b_enumerate(self, node, expect) -> Ex:
        kw = {k.arg: k.value for k in node.keywords}
        if set(kw) - {"start"} or not 1 <= len(node.args) <= 2 or (len(node.args) == 2 and kw):
            self.fail(node, "enumerate() takes an iterable and an optional start")
        it = self.iterate(node.args[0], node)
        start_node = node.args[1] if len(node.args) == 2 else kw.get("start")
        start = self.expect_type(self.expr(start_node), INT, start_node, "start").code if start_node else "0"
        return Ex(f"py::enumerate({it.code}, {start})", IterT(TupleT((INT, it.type.item))))

    def b_zip(self, node, expect) -> Ex:
        if node.keywords:
            self.fail(node, "zip(strict=...) is not supported")
        if not 2 <= len(node.args) <= 3:
            self.fail(node, "zip() takes two or three iterables here")
        its = [self.iterate(a, node) for a in node.args]
        if len(its) == 2:
            return Ex(f"{its[0].paren}.zip({its[1].code})", IterT(TupleT((its[0].type.item, its[1].type.item))))
        a, b, c = its
        return Ex(f"{a.paren}.zip({b.code}).zip({c.code}).map(|((a, b), c)| (a, b, c))",
                  IterT(TupleT((a.type.item, b.type.item, c.type.item))))

    def b_reversed(self, node, expect) -> Ex:
        x = self.one_arg(node, "reversed")
        if isinstance(x.type, ListT):
            self.need("list")
            return Ex(f"{x.paren}.reversed()", IterT(x.type.item))
        if x.type == STR:
            return Ex(f"py::chars({x.ref}).rev()", IterT(STR))
        self.fail(node, f"reversed() of a {x.type} is not supported")

    def b_list(self, node, expect) -> Ex:
        self.need("list")
        if not node.args:
            if isinstance(expect, ListT):
                return Ex("py::List::new(Vec::new())", expect)
            self.fail(node, "an empty list needs a type: write `name: list[int] = []`")
        if len(node.args) != 1 or node.keywords:
            self.fail(node, "list() takes one argument")
        items = self.collect(node.args[0], node)
        return Ex(f"py::List::new({items.code})", items.type)

    def b_set(self, node, expect) -> Ex:
        self.need("set")
        if not node.args:
            if isinstance(expect, SetT):
                return Ex("py::Set::new(Vec::new())", expect)
            self.fail(node, "an empty set needs a type: write `name: set[int] = set()`")
        if len(node.args) != 1 or node.keywords:
            self.fail(node, "set() takes one argument")
        items = self.collect(node.args[0], node, allow_unordered=True)
        if not hashable(items.type.item):
            self.fail(node, f"set items must be int, str, bool or tuples of them, not {items.type.item}")
        return Ex(f"py::Set::new({items.code})", SetT(items.type.item))

    def b_dict(self, node, expect) -> Ex:
        self.need("dict")
        if node.keywords:
            self.fail(node, "dict(key=value) is not supported; use {...}")
        if not node.args:
            if isinstance(expect, DictT):
                return Ex("py::Dict::new(Vec::new())", expect)
            self.fail(node, "an empty dict needs a type: write `name: dict[str, int] = {}`")
        x = self.expr(node.args[0])
        if isinstance(x.type, DictT):
            return Ex(f"{x.paren}.copy()", x.type)
        items = self.collect(node.args[0], node)
        t = items.type.item
        if not (isinstance(t, TupleT) and len(t.items) == 2 and hashable(t.items[0])):
            self.fail(node, "dict() needs (key, value) pairs")
        return Ex(f"py::Dict::new({items.code})", DictT(t.items[0], t.items[1]))

    def b_sorted(self, node, expect) -> Ex:
        if len(node.args) != 1:
            self.fail(node, "sorted() takes one iterable")
        for k in node.keywords:
            if k.arg not in ("key", "reverse"):
                self.fail(k.value, f"sorted(..., {k.arg}=...) is not supported")
        self.need("list")
        items = self.collect(node.args[0], node, allow_unordered=True)
        return self.sort_call(items, node, in_place=False)

    def b_sum(self, node, expect) -> Ex:
        if node.keywords or not 1 <= len(node.args) <= 2:
            self.fail(node, "sum() takes an iterable and an optional start")
        items = self.collect(node.args[0], node, allow_unordered=True)
        t = items.type.item
        unordered = items.unordered
        if len(node.args) == 2:
            start = self.expr(node.args[1])
            if start.type != t and not (start.type == FLOAT and t == INT):
                self.fail(node.args[1], f"sum() start must be {t} here")
            if t == INT and start.type == INT:
                return Ex(f"py::add({start.code}, py::sum_int({items.code}))"
                          if False else f"{items.paren}.into_iter().fold({start.code}, py::add)", INT)
            self.fail(node.args[1], "sum() with a start value is only supported for ints")
        if t == INT:
            return Ex(f"py::sum_int({items.code})", INT)
        if t == FLOAT:
            if unordered:
                self.fail(node, "the sum of floats depends on the order, and a set's order is a CPython detail")
            return Ex(f"py::sum_float({items.code})", FLOAT)
        self.fail(node, f"sum() of {t} is not supported")

    def b_min(self, node, expect) -> Ex:
        return self.min_max("min", node)

    def b_max(self, node, expect) -> Ex:
        return self.min_max("max", node)

    def min_max(self, name: str, node: ast.Call) -> Ex:
        kw = {k.arg: k.value for k in node.keywords}
        if set(kw) - {"key", "default"}:
            self.fail(node, f"{name}() takes only key= and default=")
        if not node.args:
            self.fail(node, f"{name}() needs arguments")
        if "default" in kw and len(node.args) > 1:
            self.fail(kw["default"], f"{name}() of several values takes no default= (Python raises TypeError)")
        if len(node.args) == 1:
            items = self.collect(node.args[0], node, allow_unordered=True)
            t = items.type.item
            fn_end, last = "", ""
            if "default" in kw:
                d = kw["default"]
                if isinstance(node.args[0], ast.GeneratorExp) and not self.is_literal(d) \
                        and not isinstance(d, ast.Name):
                    self.fail(d, "Python works out this default before the items of the generator; "
                                 "give it a name first")
                dx = self.expr(d, expect=t)
                if dx.type != t:
                    self.fail(d, f"default= is {dx.type} but the items are {t}")
                fn_end, last = "_or", f", {dx.own}"
            if "key" in kw:
                if items.unordered:
                    self.fail(node, f"{name}() of a set with key= picks among ties by CPython's internal set order")
                key_fn, key_t = self.key_function(kw["key"], t)
                if not orderable(key_t):
                    self.fail(kw["key"], f"comparing {key_t} values is not supported")
                return Ex(f"py::max_by{fn_end}({items.code}, \"{name}\", {key_fn}{last})", t)
            if not orderable(t):
                self.fail(node, f"{name}() of {t} values is not supported")
            self.need_for_type(t)
            return Ex(f"py::max_of{fn_end}({items.code}, \"{name}\"{last})", t)
        exs = [self.expr(a) for a in node.args]
        t = exs[0].type
        for a, e in zip(node.args, exs):
            if e.type != t:
                self.fail(a, f"{name}() arguments must all have the same type ({t} and {e.type}): "
                             "Python returns one of them unchanged")
        if "key" in kw:
            key_fn, key_t = self.key_function(kw["key"], t)
            vec = ", ".join(e.own for e in exs)
            return Ex(f"py::max_by(vec![{vec}], \"{name}\", {key_fn})", t)
        if not orderable(t):
            self.fail(node, f"{name}() of {t} values is not supported")
        code = exs[0].own
        for e in exs[1:]:
            code = f"py::{name}2({code}, {e.own})"
        return Ex(code, t)

    def b_any(self, node, expect) -> Ex:
        return self.any_all("any", node)

    def b_all(self, node, expect) -> Ex:
        return self.any_all("all", node)

    def any_all(self, name: str, node: ast.Call) -> Ex:
        if len(node.args) != 1 or node.keywords:
            self.fail(node, f"{name}() takes one iterable")
        a = node.args[0]
        if isinstance(a, ast.GeneratorExp):
            # Lazy, like Python: stop at the first decisive item.
            return self.lazy_any_all(name, a)
        items = self.collect(a, node, allow_unordered=True)
        tmp = self.tmp("x")
        test = self.truth(Ex(tmp, items.type.item, place=True))
        return Ex(f"py::{name}({items.paren}.into_iter().map(|{tmp}| {test}))", BOOL)

    def lazy_any_all(self, name: str, node: ast.GeneratorExp) -> Ex:
        saved_vars = dict(self.scope.vars)
        saved_assigned = self.assigned
        saved_lines, saved_indent = self.lines, self.indent
        saved_direct = set(self.scope.direct_loop_vars)
        self.lines, self.indent = [], 1
        loops = 0
        for i, gen in enumerate(node.generators):
            self.check_target(gen.target)
            it = self.iterate(gen.iter, node)
            if i == 0:
                self.scope.vars = dict(saved_vars)
                for n in target_names(gen.target):
                    self.scope.vars.pop(n, None)
            names = target_names(gen.target)
            pattern = self.bind_pattern(gen.target, it.type.item, node, direct=True)
            self.assigned = (self.assigned or set()) | set(names)
            self.scope.direct_loop_vars |= set(names)
            self.emit(f"for {pattern} in {it.code} {{")
            self.indent += 1
            loops += 1
            for cond in gen.ifs:
                c = self.condition(cond).code
                self.emit(f"if {c} {{")
                self.indent += 1
                loops += 1
        e = self.condition(node.elt).code
        if name == "any":
            self.emit(f"if {e} {{")
            self.emit("    break 'scan true;")
        else:
            self.emit(f"if !{self.wrap(e)} {{")
            self.emit("    break 'scan false;")
        self.emit("}")
        for _ in range(loops):
            self.indent -= 1
            self.emit("}")
        body = self.lines
        self.lines, self.indent = saved_lines, saved_indent
        self.scope.vars, self.assigned = saved_vars, saved_assigned
        self.scope.direct_loop_vars = saved_direct
        pad = "    " * self.indent
        default = "false" if name == "any" else "true"
        text = "'scan: {\n" + "\n".join(pad + line for line in body) + f"\n{pad}    {default}\n{pad}}}"
        return Ex(text, BOOL)


SPEC_TYPES = set("bcdeEfFgGnosxX%")


def parse_spec(spec: str):
    """Python's format spec mini-language, for the parts py2rs supports.
    Returns (fill, align, sign, zero, width, grouping, precision, type)."""
    i, n = 0, len(spec)
    fill = align = ""
    if n >= 2 and spec[1] in "<>=^":
        fill, align, i = spec[0], spec[1], 2
    elif n >= 1 and spec[0] in "<>=^":
        align, i = spec[0], 1
    sign = ""
    if i < n and spec[i] in "+- ":
        sign = spec[i]
        i += 1
    if i < n and spec[i] in "z#":
        return None
    zero = False
    if i < n and spec[i] == "0":
        zero = True
        i += 1
    width_start = i
    while i < n and spec[i].isdigit():
        i += 1
    width = int(spec[width_start:i]) if i > width_start else None
    grouping = ""
    if i < n and spec[i] in ",_":
        grouping = spec[i]
        i += 1
    precision = None
    if i < n and spec[i] == ".":
        i += 1
        p_start = i
        while i < n and spec[i].isdigit():
            i += 1
        if i == p_start:
            return None
        precision = int(spec[p_start:i])
        if i < n and spec[i] in ",_":
            return None
    kind = ""
    if i < n:
        kind = spec[i]
        i += 1
        if kind not in SPEC_TYPES:
            return None
    if i != n:
        return None
    if kind in ("x", "X", "o", "b") and grouping == ",":
        return None
    if width is not None and width > 10000:
        return None
    if not fill.isprintable() and fill:
        return None
    return fill, align, sign, zero, width, grouping, precision, kind


def translate(source: str, filename: str = "<input>") -> str:
    """Python source in, Rust source out. Raises Unsupported or SyntaxError."""
    tree = ast.parse(source, filename)
    t = Translator(source, filename)
    try:
        return t.translate(tree)
    except Unsupported:
        raise
    except RecursionError:
        raise Unsupported(None, "the program is nested too deeply") from None
