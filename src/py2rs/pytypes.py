"""The static types py2rs gives Python values, and their Rust spelling."""

from __future__ import annotations

from dataclasses import dataclass


class Type:
    copy = False  # Rust `Copy`: reading it needs no `.clone()`

    def rust(self) -> str:
        raise NotImplementedError

    def py(self) -> str:
        raise NotImplementedError

    def __str__(self) -> str:
        return self.py()


@dataclass(frozen=True)
class Scalar(Type):
    name: str  # int, float, bool, str

    @property
    def copy(self) -> bool:  # type: ignore[override]
        return self.name != "str"

    def rust(self) -> str:
        return {"int": "i64", "float": "f64", "bool": "bool", "str": "String"}[self.name]

    def py(self) -> str:
        return self.name


INT = Scalar("int")
FLOAT = Scalar("float")
BOOL = Scalar("bool")
STR = Scalar("str")


@dataclass(frozen=True)
class NoneType(Type):
    def rust(self) -> str:
        return "()"

    def py(self) -> str:
        return "None"


NONE = NoneType()


@dataclass(frozen=True)
class ListT(Type):
    item: Type

    def rust(self) -> str:
        return f"py::List<{self.item.rust()}>"

    def py(self) -> str:
        return f"list[{self.item.py()}]"


@dataclass(frozen=True)
class DictT(Type):
    key: Type
    value: Type

    def rust(self) -> str:
        return f"py::Dict<{self.key.rust()}, {self.value.rust()}>"

    def py(self) -> str:
        return f"dict[{self.key.py()}, {self.value.py()}]"


@dataclass(frozen=True)
class SetT(Type):
    item: Type

    def rust(self) -> str:
        return f"py::Set<{self.item.rust()}>"

    def py(self) -> str:
        return f"set[{self.item.py()}]"


@dataclass(frozen=True)
class TupleT(Type):
    items: tuple[Type, ...]

    @property
    def copy(self) -> bool:  # type: ignore[override]
        return all(t.copy for t in self.items)

    def rust(self) -> str:
        if len(self.items) == 1:
            return f"({self.items[0].rust()},)"
        return "(" + ", ".join(t.rust() for t in self.items) + ")"

    def py(self) -> str:
        return "tuple[" + ", ".join(t.py() for t in self.items) + "]"


@dataclass(frozen=True)
class ClassT(Type):
    name: str
    rust_name: str

    def rust(self) -> str:
        return self.rust_name

    def py(self) -> str:
        return self.name


@dataclass(frozen=True)
class IterT(Type):
    """A one-shot iterator (range, enumerate, zip, dict views...). It can only
    be looped over or passed to something that consumes it."""

    item: Type
    ordered: bool = True  # False for sets: the order must not be observed

    def rust(self) -> str:
        return f"impl Iterator<Item = {self.item.rust()}>"

    def py(self) -> str:
        return f"iterator of {self.item.py()}"


def hashable(t: Type) -> bool:
    """Types allowed as dict keys and set items."""
    if t in (INT, STR, BOOL):
        return True
    if isinstance(t, TupleT):
        return all(hashable(x) for x in t.items)
    return False


def has_float(t: Type) -> bool:
    if t == FLOAT:
        return True
    if isinstance(t, (ListT, SetT)):
        return has_float(t.item)
    if isinstance(t, DictT):
        return has_float(t.key) or has_float(t.value)
    if isinstance(t, TupleT):
        return any(has_float(x) for x in t.items)
    return False


def orderable(t: Type) -> bool:
    """Types that `<` works on (without user code)."""
    if t in (INT, FLOAT, STR, BOOL):
        return True
    if isinstance(t, ListT):
        return orderable(t.item)
    if isinstance(t, TupleT):
        return all(orderable(x) for x in t.items)
    return False
