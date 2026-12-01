"""Lossless TOML key index (the ``toml_edit`` span layer of the family).

``tomllib`` parses values but discards positions; the structural ``pyproject.toml`` rules
need exact spans to rewrite keys and array elements while preserving comments, ordering,
and formatting.  :func:`index_toml` scans the text once and records every ``key = value``
with its dotted path (``("project", "requires-python")``), the span of the key token, and
the exact span of the value — including multi-line arrays, inline tables, and multi-line
strings — without building a full syntax tree.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class TomlKey:
    path: tuple[str, ...]
    key_start: int  # span of the *last* key segment
    key_end: int
    value_start: int  # exact value span (no surrounding whitespace)
    value_end: int
    line: int
    kind: Literal["scalar", "array", "table", "bool"]

    @property
    def key(self) -> str:
        return self.path[-1] if self.path else ""


@dataclass(frozen=True, slots=True)
class TomlTable:
    path: tuple[str, ...]
    header_start: int  # span of the ``[a.b]`` / ``[[a.b]]`` header line
    header_end: int
    line: int
    array: bool


@dataclass(frozen=True, slots=True)
class TomlIndex:
    keys: tuple[TomlKey, ...]
    tables: tuple[TomlTable, ...]
    text: str

    def get(self, *path: str) -> TomlKey | None:
        for key in self.keys:
            if key.path == path:
                return key
        return None

    def under(self, *prefix: str) -> list[TomlKey]:
        return [k for k in self.keys if k.path[: len(prefix)] == prefix]

    def table(self, *path: str) -> TomlTable | None:
        for table in self.tables:
            if table.path == path:
                return table
        return None


def index_toml(text: str) -> TomlIndex:
    keys: list[TomlKey] = []
    tables: list[TomlTable] = []
    header: tuple[str, ...] = ()
    pos = 0
    line_no = 1
    n = len(text)
    while pos < n:
        line_end = text.find("\n", pos)
        if line_end == -1:
            line_end = n
        stripped_start = pos + (len(text[pos:line_end]) - len(text[pos:line_end].lstrip(" \t")))
        line = text[stripped_start:line_end]
        if not line.strip() or line.startswith("#"):
            pos = line_end + 1
            line_no += 1
            continue
        if line.startswith("["):
            array = line.startswith("[[")
            close = text.find("]]" if array else "]", stripped_start)
            if close != -1:
                inner = text[stripped_start + (2 if array else 1) : close]
                header = _split_dotted(inner)
                tables.append(
                    TomlTable(header, stripped_start, close + (2 if array else 1), line_no, array)
                )
            pos = line_end + 1
            line_no += 1
            continue
        eq = _find_unquoted(line, "=")
        if eq == -1:
            pos = line_end + 1
            line_no += 1
            continue
        key_text = line[:eq].rstrip()
        segments = _split_dotted(key_text)
        value_start = stripped_start + eq + 1
        while value_start < n and text[value_start] in " \t":
            value_start += 1
        value_end, end_line = _value_end(text, value_start, n)
        kind: Literal["scalar", "array", "table", "bool"] = "scalar"
        first = text[value_start : value_start + 1]
        if first == "[":
            kind = "array"
        elif first == "{":
            kind = "table"
        elif text[value_start : value_start + 4] in ("true", "fals"):
            kind = "bool"
        keys.append(
            TomlKey(
                path=(*header, *segments),
                key_start=stripped_start + _last_segment_offset(key_text),
                key_end=stripped_start + len(key_text),
                value_start=value_start,
                value_end=value_end,
                line=line_no,
                kind=kind,
            )
        )
        if end_line > line_no:
            pos = line_end + 1
            line_no += 1
            # Skip the consumed continuation lines.
            while line_no < end_line and pos < n:
                nxt = text.find("\n", pos)
                pos = (nxt + 1) if nxt != -1 else n
                line_no += 1
            continue
        pos = line_end + 1
        line_no += 1
    return TomlIndex(tuple(keys), tuple(tables), text)


def _last_segment_offset(key_text: str) -> int:
    """Offset of the last dotted key segment (quoted segments keep their quotes)."""
    quote: str | None = None
    last_dot = -1
    for i, ch in enumerate(key_text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == ".":
            last_dot = i
    return last_dot + 1


def _find_unquoted(text: str, needle: str) -> int:
    quote: str | None = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == needle:
            return i
    return -1


def _split_dotted(text: str) -> tuple[str, ...]:
    out: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in text:
        if quote:
            if ch == quote:
                quote = None
                continue
            buf.append(ch)
        elif ch in "\"'":
            quote = ch
        elif ch == ".":
            out.append("".join(buf).strip())
            buf = []
        elif ch == " ":
            continue
        else:
            buf.append(ch)
    out.append("".join(buf).strip())
    return tuple(p for p in out if p)


def _value_end(text: str, start: int, n: int) -> tuple[int, int]:
    """End offset (exclusive) and end line of the value starting at ``start``."""
    i = start
    line = text.count("\n", 0, start) + 1
    if text.startswith('"""', i) or text.startswith("'''", i):
        delim = text[i : i + 3]
        j = text.find(delim, i + 3)
        if j == -1:
            return n, text.count("\n", 0, n) + 1
        end = j + 3
        return end, text.count("\n", 0, end) + 1
    if text[i] in "[{":
        depth = 0
        quote: str | None = None
        while i < n:
            ch = text[i]
            if quote:
                if ch == "\\" and quote == '"' and i + 1 < n:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "\"'":
                quote = ch
            elif text.startswith('"""', i) or text.startswith("'''", i):
                d = text[i : i + 3]
                j = text.find(d, i + 3)
                i = (j + 3) if j != -1 else n
                continue
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    return end, text.count("\n", 0, end) + 1
            i += 1
        return n, text.count("\n", 0, n) + 1
    # Single-line scalar: stop at end of line or an unquoted comment.
    quote: str | None = None
    j = i
    while j < n and text[j] != "\n":
        ch = text[j]
        if quote:
            if ch == "\\" and quote in "\"'" and j + 1 < n:
                j += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (j == i or text[j - 1] in " \t"):
            break
        j += 1
    end = j
    while end > i and text[end - 1] in " \t\r":
        end -= 1
    return end, line
