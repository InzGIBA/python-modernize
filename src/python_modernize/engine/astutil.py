"""Lossless source mapping and AST helpers (the ``syntax_adapter`` of the Python family).

CPython's ``ast`` keeps exact positions (``lineno`` / ``col_offset`` / ``end_lineno`` /
``end_col_offset``) for every node, which — combined with the original source text — is
enough to reconstruct or splice any node verbatim.  ``col_offset`` values are UTF-8
*byte* offsets within the line; :class:`SourceMap` converts them to character offsets so
that edits and reports are correct for non-ASCII sources, ``\\r\\n`` line endings, and
leading BOMs.
"""

from __future__ import annotations

import ast
import io
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TypeVar

_N = TypeVar("_N", bound=ast.AST)

BOM = "\ufeff"

_SCOPE_ROOTS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)

_TRIVIA_TOKENS = frozenset(
    {
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)


@dataclass(frozen=True, slots=True)
class Pos:
    """A 1-based line / 1-based character column plus the absolute character offset."""

    offset: int
    line: int
    col: int

    def __str__(self) -> str:
        return f"{self.line}:{self.col}"


@dataclass(frozen=True, slots=True)
class Span:
    """Half-open ``[start, end)`` character range in the decoded source."""

    start: Pos
    end: Pos

    @property
    def length(self) -> int:
        return self.end.offset - self.start.offset

    def contains(self, other: Span) -> bool:
        return self.start.offset <= other.start.offset and other.end.offset <= self.end.offset

    def overlaps(self, other: Span) -> bool:
        return self.start.offset < other.end.offset and other.start.offset < self.end.offset

    def same(self, other: Span) -> bool:
        return self.start.offset == other.start.offset and self.end.offset == other.end.offset

    def sort_key(self) -> tuple[int, int]:
        return (self.start.offset, self.end.offset)


class SourceMap:
    """Line index over a decoded source string (no newline translation, ``\\n``-only line breaks)."""

    __slots__ = ("_ascii_lines", "_byte_prefix_cache", "line_starts", "source")

    def __init__(self, source: str) -> None:
        self.source = source
        starts = [0]
        idx = source.find("\n")
        while idx != -1:
            starts.append(idx + 1)
            idx = source.find("\n", idx + 1)
        self.line_starts = starts
        self._ascii_lines: dict[int, bool] = {}
        self._byte_prefix_cache: dict[int, list[int]] = {}

    @property
    def line_count(self) -> int:
        return len(self.line_starts)

    def line_span(self, line: int) -> tuple[int, int]:
        """Character range ``[start, end)`` of a 1-based line, including its terminator."""
        start = self.line_starts[line - 1]
        end = self.line_starts[line] if line < len(self.line_starts) else len(self.source)
        return start, end

    def line_text(self, line: int, *, strip_eol: bool = True) -> str:
        start, end = self.line_span(line)
        text = self.source[start:end]
        return text.rstrip("\r\n") if strip_eol else text

    def pos_from_offset(self, offset: int) -> Pos:
        """Map an absolute character offset to ``(line, col)`` (1-based)."""
        starts = self.line_starts
        lo, hi = 0, len(starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return Pos(offset, lo + 1, offset - starts[lo] + 1)

    def pos(self, line: int, col_bytes: int) -> Pos:
        """Map an ``ast`` position (1-based line, 0-based UTF-8 byte column) to a :class:`Pos`."""
        if line < 1 or line > len(self.line_starts):
            raise ValueError(f"line {line} out of range")
        col_bytes = max(col_bytes, 0)
        if self._line_is_ascii(line):
            chars = col_bytes
        else:
            prefix = self._byte_to_char_prefix(line)
            chars = prefix[col_bytes] if col_bytes < len(prefix) else prefix[-1]
        offset = min(self.line_starts[line - 1] + chars, len(self.source))
        return Pos(offset, line, chars + 1)

    def _line_is_ascii(self, line: int) -> bool:
        cached = self._ascii_lines.get(line)
        if cached is None:
            cached = self.line_text(line).isascii()
            self._ascii_lines[line] = cached
        return cached

    def _byte_to_char_prefix(self, line: int) -> list[int]:
        """``prefix[byte_offset] = char_offset`` for a non-ASCII line (length = bytes + 1)."""
        cached = self._byte_prefix_cache.get(line)
        if cached is None:
            raw = self.line_text(line).encode("utf-8")
            prefix = [0] * (len(raw) + 1)
            for b in range(len(raw)):
                prefix[b + 1] = prefix[b] + (1 if raw[b] & 0xC0 != 0x80 else 0)
            self._byte_prefix_cache[line] = prefix
            cached = prefix
        return cached

    def span(self, node: ast.AST) -> Span:
        start = self.pos(node.lineno, node.col_offset)  # type: ignore[attr-defined]
        end = self.pos(node.end_lineno, node.end_col_offset)  # type: ignore[attr-defined]
        if end.offset < start.offset:
            end = start
        return Span(start, end)

    def segment(self, node: ast.AST) -> str:
        span = self.span(node)
        return self.source[span.start.offset : span.end.offset]


def has_position(node: ast.AST) -> bool:
    """Nodes synthesized by the compiler or located inside f-strings (before 3.12) lack positions."""
    return (
        getattr(node, "lineno", None) is not None
        and getattr(node, "end_lineno", None) is not None
        and getattr(node, "col_offset", None) is not None
    )


def parse_source(source: str, filename: str = "<source>") -> ast.Module:
    """Parse without the BOM (CPython's ``str`` tokenizer rejects ``\\ufeff`` in ``str`` input)."""
    return ast.parse(source, filename=filename, type_comments=False)


class Tree:
    """Parsed module plus lazily built indexes (parent links, enclosing-scope lookup)."""

    __slots__ = ("_parents", "tree")

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self._parents: dict[int, ast.AST] | None = None

    @property
    def parents(self) -> dict[int, ast.AST]:
        parents = self._parents
        if parents is None:
            parents = {}
            stack = [self.tree]
            while stack:
                node = stack.pop()
                for child in ast.iter_child_nodes(node):
                    parents[id(child)] = node
                    stack.append(child)
            self._parents = parents
        return parents

    def parent(self, node: ast.AST) -> ast.AST | None:
        return self.parents.get(id(node))

    def ancestors(self, node: ast.AST) -> Iterator[ast.AST]:
        parents = self.parents
        cur = parents.get(id(node))
        while cur is not None:
            yield cur
            cur = parents.get(id(cur))

    def nearest(self, node: ast.AST, kinds: type[_N] | tuple[type[ast.AST], ...]) -> _N | None:
        """Nearest ancestor (or the node itself) of one of the given kinds."""
        if isinstance(node, kinds):
            return node  # type: ignore[return-value]
        for anc in self.ancestors(node):
            if isinstance(anc, kinds):
                return anc  # type: ignore[return-value]
        return None

    def scope_root(self, node: ast.AST) -> ast.AST:
        """Nearest enclosing function / lambda (class bodies are not name-resolution scopes)."""
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return node
        for anc in self.ancestors(node):
            if isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return anc
        return self.tree


# ----------------------------------------------------------------------------------------
# Small structural helpers used by rules
# ----------------------------------------------------------------------------------------


def dotted_name(node: ast.AST) -> str | None:
    """``a.b.c`` for a ``Name`` / ``Attribute`` chain rooted at a plain name, else ``None``."""
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def attribute_chain_base(node: ast.AST) -> ast.AST:
    cur = node
    while isinstance(cur, ast.Attribute):
        cur = cur.value
    return cur


def call_name(node: ast.AST) -> str | None:
    """Dotted callee name of a ``Call`` node (``None`` for subscripts, lambdas, calls of calls)."""
    return dotted_name(node.func) if isinstance(node, ast.Call) else None


def keyword_arg(call: ast.Call, name: str) -> ast.keyword | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw
    return None


def keyword_value(call: ast.Call, name: str) -> ast.AST | None:
    kw = keyword_arg(call, name)
    return kw.value if kw is not None else None


def has_star_args(call: ast.Call) -> bool:
    """True when ``*args`` or ``**kwargs`` are present, which makes positional reasoning unsafe."""
    return any(isinstance(a, ast.Starred) for a in call.args) or any(
        kw.arg is None for kw in call.keywords
    )


def positional_args(call: ast.Call) -> list[ast.AST]:
    """Positional arguments up to the first ``*args`` (so indices stay truthful)."""
    out: list[ast.AST] = []
    for arg in call.args:
        if isinstance(arg, ast.Starred):
            break
        out.append(arg)
    return out


def constant_str(node: ast.AST) -> str | None:
    """String value of a plain ``'...'`` literal (``u'...'``/``b'...'``/f-strings excluded)."""
    if isinstance(node, ast.Constant) and type(node.value) is str and node.kind is None:
        return node.value
    return None


def constant_int(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int and node.kind is None:
        return node.value
    return None


def constant_bool(node: ast.AST) -> bool | None:
    if isinstance(node, ast.Constant) and type(node.value) is bool:
        return node.value
    return None


def constant_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def is_string_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes))


def is_docstring(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and type(stmt.value.value) is str
    )


def function_name(node: ast.AST) -> str | None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    return None


def decorator_names(decorator_list: list[ast.expr]) -> list[str | None]:
    """Dotted names of each decorator (a call decorator contributes its callee)."""
    return [dotted_name(dec.func if isinstance(dec, ast.Call) else dec) for dec in decorator_list]


# ----------------------------------------------------------------------------------------
# Comments / inline directives (lazy ``tokenize``)
# ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Comment:
    """A real comment token (never a ``#`` inside a string literal)."""

    line: int
    start_offset: int
    end_offset: int
    text: str  # including the leading ``#``
    code_before: bool  # some code token precedes the comment on the same line

    @property
    def body(self) -> str:
        return self.text[1:].strip()


def extract_comments(source: str, smap: SourceMap) -> list[Comment]:
    """Return comment tokens via ``tokenize``.

    The tokenizer is independent of the parser, so this also works for files that use
    syntax newer than the running interpreter; it only fails on unterminated tokens.
    """
    out: list[Comment] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError, ValueError, RecursionError):
        return out
    lines_with_code: set[int] = set()
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            row = tok.start[0]
            start = smap.pos(row, _char_col_to_bytes(smap, row, tok.start[1]))
            end = smap.pos(tok.end[0], _char_col_to_bytes(smap, tok.end[0], tok.end[1]))
            out.append(Comment(row, start.offset, end.offset, tok.string, row in lines_with_code))
        elif tok.type not in _TRIVIA_TOKENS:
            lines_with_code.add(tok.start[0])
    return out


def _char_col_to_bytes(smap: SourceMap, line: int, char_col: int) -> int:
    """``tokenize`` reports character columns; ``SourceMap.pos`` expects UTF-8 byte columns."""
    if smap._line_is_ascii(line):
        return char_col
    return len(smap.line_text(line)[:char_col].encode("utf-8"))
