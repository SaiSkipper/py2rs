"""Read-only passes over the AST: which names a scope binds, and where."""

from __future__ import annotations

import ast
from collections import Counter

COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def target_names(target: ast.AST) -> list[str]:
    """Names bound by an assignment or for-loop target."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [n for t in target.elts for n in target_names(t)]
    return []


def walk_scope(node: ast.AST):
    """Like ast.walk, but does not enter nested functions, lambdas, classes or
    comprehensions (they have their own scope)."""
    todo = list(ast.iter_child_nodes(node))
    while todo:
        n = todo.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef) + COMPREHENSIONS):
            continue
        todo.extend(ast.iter_child_nodes(n))


def bindings(body: list[ast.stmt]) -> Counter:
    """How many times each local name is bound in a function body."""
    counts: Counter = Counter()
    holder = ast.Module(body=body, type_ignores=[])
    for n in walk_scope(holder):
        if isinstance(n, (ast.Assign,)):
            for t in n.targets:
                counts.update(target_names(t))
        elif isinstance(n, ast.AnnAssign) and n.value is not None:
            counts.update(target_names(n.target))
        elif isinstance(n, ast.AugAssign):
            counts.update(target_names(n.target))
        elif isinstance(n, ast.For):
            counts.update(target_names(n.target))
            counts.update(target_names(n.target))  # rebound every iteration
        elif isinstance(n, ast.NamedExpr):
            counts.update(target_names(n.target))
    return counts


def annotated_only(body: list[ast.stmt]) -> set[str]:
    holder = ast.Module(body=body, type_ignores=[])
    return {n.target.id for n in walk_scope(holder)
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}


def name_nodes(node: ast.AST, name: str) -> list[ast.Name]:
    """Every Name node for `name` in this scope, including inside
    comprehensions and lambdas that do not rebind it."""
    found: list[ast.Name] = []

    def visit(n: ast.AST, shadowed: bool) -> None:
        if isinstance(n, ast.Name) and n.id == name and not shadowed:
            found.append(n)
        if isinstance(n, COMPREHENSIONS):
            bound = {x for g in n.generators for x in target_names(g.target)}
            inner = shadowed or name in bound
            for i, g in enumerate(n.generators):
                # The first iterable is evaluated in the enclosing scope.
                visit(g.iter, shadowed if i == 0 else inner)
                visit(g.target, inner)
                for cond in g.ifs:
                    visit(cond, inner)
            for part in ("elt", "key", "value"):
                if hasattr(n, part):
                    visit(getattr(n, part), inner)
            return
        if isinstance(n, ast.Lambda):
            params = {a.arg for a in n.args.args}
            visit(n.body, shadowed or name in params)
            return
        for child in ast.iter_child_nodes(n):
            visit(child, shadowed)

    visit(node, False)
    return found


def contains(outer: ast.AST, inner: ast.AST) -> bool:
    return any(n is inner for n in ast.walk(outer))
