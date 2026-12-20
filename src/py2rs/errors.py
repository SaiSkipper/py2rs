"""The one error py2rs raises: a part of the program it will not translate."""

from __future__ import annotations

import ast


class Unsupported(Exception):
    """Raised for anything outside the supported subset, with its position."""

    def __init__(self, node: ast.AST | None, message: str):
        super().__init__(message)
        self.message = message
        self.line = getattr(node, "lineno", 0) or 0
        self._byte_col = getattr(node, "col_offset", 0) or 0

    def column(self, source: str = "") -> int:
        """1-based column in characters (ast counts UTF-8 bytes)."""
        lines = source.splitlines()
        if 0 < self.line <= len(lines):
            prefix = lines[self.line - 1].encode("utf-8")[: self._byte_col]
            return len(prefix.decode("utf-8", "ignore")) + 1
        return self._byte_col + 1

    def render(self, source: str = "", filename: str = "<input>") -> str:
        """The message with the offending line and a caret under it."""
        col = self.column(source)
        where = f"{filename}:{self.line}:{col}" if self.line else filename
        text = f"{where}: not supported: {self.message}"
        lines = source.splitlines()
        if 0 < self.line <= len(lines):
            code = lines[self.line - 1]
            text += f"\n    {code}\n    {' ' * (col - 1)}^"
        return text
