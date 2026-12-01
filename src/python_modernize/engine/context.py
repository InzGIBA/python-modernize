"""Per-file context handed to every rule detector (the ``context.rs`` + ``RuleCtx`` of the family).

A :class:`FileContext` owns the decoded source, the :class:`SourceMap`, the parsed
:class:`Tree`, the name :class:`Resolver`, the effective version gates for the owning
package, and a handful of structural queries rules need constantly: "is this node inside an
annotation?", "is that annotation lazily evaluated?", "which function/class encloses it?".
It also owns the emission channel (``emit`` / ``reject``) used by detectors and the ``why``
tracer.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import TYPE_CHECKING

from python_modernize.engine.astutil import (
    BOM,
    Comment,
    SourceMap,
    Span,
    Tree,
    dotted_name,
    extract_comments,
    has_position,
)
from python_modernize.engine.scopes import Binding, Resolution, Resolver
from python_modernize.engine.version import Version

if TYPE_CHECKING:
    from pathlib import Path

    from python_modernize.engine.discovery import PackageModel
    from python_modernize.engine.flavor import ToolFlavor
    from python_modernize.engine.rule import EmitBuilder, Rule, Suggestion

PY_314 = Version((3, 14))


class Tri(IntEnum):
    """Three-valued resolution result: proven yes / proven no / cannot prove."""

    NO = 0
    UNKNOWN = 1
    YES = 2


class SemverPosition(StrEnum):
    BODY = "body"
    INTERNAL_ITEM = "internal_item"
    PUBLIC_SURFACE = "public_surface"


@dataclass(frozen=True, slots=True)
class AnnotationState:
    """Where a node sits relative to annotations and whether they are lazily evaluated."""

    in_annotation: bool
    lazy: bool  # future import / stub / ``if TYPE_CHECKING`` / Python >= 3.14
    string: bool = False  # the annotation is a string literal (``x: "List[int]"``)


@dataclass(slots=True)
class WhyReject:
    line: int
    kind: str  # ``candidate`` | ``reject``
    reason: str


@dataclass(slots=True)
class Trace:
    """Collected only in ``why`` mode; ``None`` during normal scans (zero overhead)."""

    line: int
    events: list[WhyReject] = field(default_factory=list)

    def add(self, kind: str, line: int, reason: str) -> None:
        if line == self.line:
            self.events.append(WhyReject(line, kind, reason))


class FileContext:
    """Everything a rule may ask about one file."""

    __slots__ = (
        "_annotation_cache",
        "_comments",
        "_exports",
        "_refs_cache",
        "axes_reliable",
        "flavor",
        "future_annotations",
        "has_bom",
        "is_stub",
        "module_name",
        "out",
        "package",
        "path",
        "rel_path",
        "resolver",
        "smap",
        "source",
        "trace",
        "tree",
        "versions",
    )

    def __init__(
        self,
        *,
        path: Path,
        rel_path: str,
        package: PackageModel,
        flavor: ToolFlavor,
        source: str,
        module_name: str | None = None,
        trace: Trace | None = None,
    ) -> None:
        self.path = path
        self.rel_path = rel_path
        self.package = package
        self.flavor = flavor
        self.has_bom = source.startswith(BOM)
        self.source = source[1:] if self.has_bom else source
        self.is_stub = path.suffix == ".pyi"
        self.smap = SourceMap(self.source)
        self.tree = Tree(ast.parse(self.source, filename=str(path), type_comments=False))
        self.resolver = Resolver(self.tree, module_name, is_package=path.name == "__init__.py")
        self.module_name = module_name
        self.future_annotations = _has_future_annotations(self.tree.tree)
        self.out: list[EmitBuilder] = []
        self.trace = trace
        self.versions: dict[str, Version | None] = package.axis_versions
        self.axes_reliable: dict[str, bool] = package.axes_reliable
        self._comments: list[Comment] | None = None
        self._refs_cache: dict[int, list[ast.Name]] = {}
        self._annotation_cache: dict[int, AnnotationState] = {}
        self._exports: set[str] | bool | None = False  # ``False`` = not computed yet

    # -- versions ------------------------------------------------------------------------
    @property
    def py_min(self) -> Version:
        version = self.versions.get("python")
        return version if version is not None else self.flavor.primary_covers[1]

    @property
    def py_min_reliable(self) -> bool:
        return self.axes_reliable.get("python", False)

    def version(self, axis: str) -> Version | None:
        return self.versions.get(axis)

    def has_dependency(self, name: str) -> bool:
        return self.package.has_dependency(name)

    def dependency_version(self, name: str) -> Version | None:
        return self.package.dependency_version(name)

    # -- source --------------------------------------------------------------------------
    def span(self, node: ast.AST) -> Span:
        return self.smap.span(node)

    def segment(self, node: ast.AST) -> str:
        return self.smap.segment(node)

    def line_of(self, node: ast.AST) -> int:
        return getattr(node, "lineno", 0)

    @property
    def comments(self) -> list[Comment]:
        comments = self._comments
        if comments is None:
            comments = extract_comments(self.source, self.smap)
            self._comments = comments
        return comments

    def comments_in(self, start: int, end: int) -> list[Comment]:
        return [c for c in self.comments if start <= c.start_offset and c.end_offset <= end]

    # -- resolution ----------------------------------------------------------------------
    def resolve(self, node: ast.AST) -> Resolution | None:
        return self.resolver.resolve(node)

    def resolves_to(self, node: ast.AST, *targets: str) -> Tri:
        """Does ``node`` (a ``Name`` / ``Attribute`` chain) denote one of ``targets``?

        Returns :attr:`Tri.YES` when proven, :attr:`Tri.NO` when the name is proven to be
        something else (a local binding or an import of a different module), and
        :attr:`Tri.UNKNOWN` when resolution is not provable (star-imports, unresolved
        relative imports) — callers downgrade to a *check* finding rather than dropping.
        """
        resolution = self.resolver.resolve(node)
        if resolution is not None:
            return Tri.YES if matches_target(resolution.path, targets) else Tri.NO
        dotted = _dotted(node)
        if dotted is None:
            return Tri.NO
        binding = self.resolver.lookup(node, dotted.split(".", 1)[0])
        if binding is not None and binding.kind == "unknown":
            return Tri.UNKNOWN
        if binding is None and "." not in dotted and matches_target(f"builtins.{dotted}", targets):
            return Tri.YES  # an unshadowed builtin (`len`, `zip`, `print`, ...) is always in scope
        return Tri.NO

    def is_imported_from(
        self, node: ast.AST, modules: tuple[str, ...], names: tuple[str, ...] | None = None
    ) -> bool:
        return self.resolver.is_imported_from(node, modules, names)

    def references(self, binding: Binding, root_name: str) -> list[ast.Name]:
        """Every ``Name`` load in the file that resolves to ``binding`` (cached per binding)."""
        key = id(binding)
        cached = self._refs_cache.get(key)
        if cached is None:
            cached = []
            for node in ast.walk(self.tree.tree):
                if (
                    isinstance(node, ast.Name)
                    and node.id == root_name
                    and isinstance(node.ctx, ast.Load)
                    and self.resolver.lookup(node, root_name) is binding
                ):
                    cached.append(node)
            self._refs_cache[key] = cached
        return cached

    # -- structure -----------------------------------------------------------------------
    def annotation_state(self, node: ast.AST) -> AnnotationState:
        key = id(node)
        cached = self._annotation_cache.get(key)
        if cached is None:
            cached = self._compute_annotation_state(node)
            self._annotation_cache[key] = cached
        return cached

    def _compute_annotation_state(self, node: ast.AST) -> AnnotationState:
        in_annotation = False
        cur = node
        for parent in self.tree.ancestors(node):
            field_name = _child_field(parent, cur)
            if field_name in ("annotation", "returns"):
                in_annotation = True
                break
            cur = parent
        lazy = (
            self.future_annotations
            or self.is_stub
            or self.py_min >= PY_314
            or (in_annotation and self.resolver.in_type_checking_block(node))
        )
        string = in_annotation and isinstance(node, ast.Constant) and type(node.value) is str
        return AnnotationState(in_annotation, lazy, string)

    def in_annotation(self, node: ast.AST) -> bool:
        return self.annotation_state(node).in_annotation

    def enclosing_function(
        self, node: ast.AST
    ) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | None:
        for anc in self.tree.ancestors(node):
            if isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return anc
        return None

    def in_async_function(self, node: ast.AST) -> bool:
        return isinstance(self.enclosing_function(node), ast.AsyncFunctionDef)

    def enclosing_class(self, node: ast.AST) -> ast.ClassDef | None:
        for anc in self.tree.ancestors(node):
            if isinstance(anc, ast.ClassDef):
                return anc
        return None

    def in_class_body(self, node: ast.AST) -> bool:
        """True when the nearest enclosing scope is a class body (not a method)."""
        nearest = self.tree.nearest(
            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        )
        return isinstance(nearest, ast.ClassDef)

    def in_test_file(self) -> bool:
        name = self.path.name
        return (
            name.startswith("test_")
            or name.endswith(("_test.py", "_test.pyi"))
            or "tests" in self.path.parts
            or "testing" in self.path.parts
        )

    def in_testcase_class(self, node: ast.AST) -> bool:
        """True inside a class that inherits from `unittest.TestCase` (or a `TestCase` alias of unittest)."""
        cls = self.enclosing_class(node)
        if cls is None:
            return False
        for base in cls.bases:
            target = base.func if isinstance(base, ast.Call) else base
            dotted = dotted_name(target)
            if dotted is None:
                continue
            if dotted in (
                "TestCase",
                "unittest.TestCase",
                "IsolatedAsyncioTestCase",
                "unittest.IsolatedAsyncioTestCase",
            ) and (
                dotted.startswith("unittest.")
                or self.is_imported_from(target, ("unittest",), (dotted,))
            ):
                return True
        return False

    def scope_chain(self, node: ast.AST) -> str:
        """``class:JobWorker::fn:complete`` — used by fingerprints and ``[keep."..."]`` scopes."""
        parts: list[str] = []
        for anc in reversed(list(self.tree.ancestors(node))):
            if isinstance(anc, ast.ClassDef):
                parts.append(f"class:{anc.name}")
            elif isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parts.append(f"fn:{anc.name}")
            elif isinstance(anc, ast.Lambda):
                parts.append("lambda")
        return "::".join(parts)

    def semver_position(self, node: ast.AST) -> SemverPosition:
        """``body`` inside function bodies, ``public_surface`` for exported API, else ``internal_item``."""
        func = self.enclosing_function(node)
        if isinstance(func, ast.Lambda):
            return SemverPosition.BODY
        if func is not None:
            direct = self._direct_child_of(node, func)
            return SemverPosition.BODY if direct in func.body else self._item_position(func)
        return self._item_position(node)

    def _direct_child_of(self, node: ast.AST, ancestor: ast.AST) -> ast.AST:
        cur = node
        for parent in self.tree.ancestors(node):
            if parent is ancestor:
                return cur
            cur = parent
        return node

    def _item_position(self, owner: ast.AST) -> SemverPosition:
        names: list[str] = []
        cur: ast.AST | None = owner
        while cur is not None and not isinstance(cur, ast.Module):
            name = getattr(cur, "name", None)
            if isinstance(name, str):
                names.append(name)
            cur = self.tree.parent(cur)
        if not names:
            return SemverPosition.INTERNAL_ITEM
        top = names[-1]  # module-level name this item lives under
        exported = self.module_exports()
        if exported is not None:
            return (
                SemverPosition.PUBLIC_SURFACE if top in exported else SemverPosition.INTERNAL_ITEM
            )
        return (
            SemverPosition.INTERNAL_ITEM
            if any(n.startswith("_") for n in names)
            else SemverPosition.PUBLIC_SURFACE
        )

    def module_exports(self) -> set[str] | None:
        """Names listed in ``__all__`` at module level, or ``None`` when ``__all__`` is absent."""
        if self._exports is False:
            exports: set[str] | None = None
            for stmt in self.tree.tree.body:
                targets: tuple[ast.expr, ...] = ()
                value: ast.expr | None = None
                if isinstance(stmt, ast.Assign):
                    targets, value = stmt.targets, stmt.value
                elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)) and stmt.value is not None:
                    targets, value = (stmt.target,), stmt.value
                if value is None or not any(
                    isinstance(t, ast.Name) and t.id == "__all__" for t in targets
                ):
                    continue
                names = _literal_str_tuple(value)
                if names is None:
                    self._exports = (
                        None  # dynamic ``__all__``: treat everything as potentially public
                    )
                    return None
                exports = set(names) if exports is None else exports | set(names)
            self._exports = exports
        return self._exports  # type: ignore[return-value]

    # -- emission ------------------------------------------------------------------------
    def emit(
        self,
        rule: Rule,
        node: ast.AST,
        *,
        suggestion: Suggestion | None = None,
        message: str | None = None,
        span: Span | None = None,
    ) -> EmitBuilder:
        from python_modernize.engine.rule import EmitBuilder

        if span is None:
            span = (
                self.smap.span(node)
                if has_position(node)
                else Span(self.smap.pos(1, 0), self.smap.pos(1, 0))
            )
        builder = EmitBuilder(rule, node, span, message, suggestion)
        self.out.append(builder)
        return builder

    def reject(self, node: ast.AST, reason: str) -> None:
        """Record why ``node`` was not emitted (only visible through ``why``)."""
        if self.trace is not None:
            self.trace.add("reject", getattr(node, "lineno", 0), reason)

    def candidate(self, node: ast.AST, reason: str = "") -> None:
        if self.trace is not None:
            self.trace.add("candidate", getattr(node, "lineno", 0), reason)


def _dotted(node: ast.AST) -> str | None:
    return dotted_name(node)


def _has_future_annotations(module: ast.Module) -> bool:
    for stmt in module.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            if any(alias.name == "annotations" for alias in stmt.names):
                return True
        elif isinstance(stmt, (ast.Import, ast.Expr)):
            continue
        else:
            break
    return False


def _child_field(parent: ast.AST, child: ast.AST) -> str | None:
    """Name of the field of ``parent`` that directly holds ``child`` (``None`` if none)."""
    for name in parent._fields:  # type: ignore[union-attr]
        value = getattr(parent, name, None)
        if value is child:
            return name
        if isinstance(value, list) and child in value:
            return name
    return None


def _literal_str_tuple(node: ast.AST) -> tuple[str, ...] | None:
    if isinstance(node, (ast.Tuple, ast.List)):
        out: list[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and type(elt.value) is str:
                out.append(elt.value)
            else:
                return None
        return tuple(out)
    return None


# ----------------------------------------------------------------------------------------
# Target matching with one-way canonicalization (the ``reexports.toml`` analog)
# ----------------------------------------------------------------------------------------

# Import locations that re-export the same object, mapped to the canonical dotted path that
# rules target.  One-way only: canonical paths are never rewritten to alternatives.
REEXPORTS: tuple[tuple[str, str], ...] = (
    ("typing.List", "builtins.list"),
    ("typing.Dict", "builtins.dict"),
    ("typing.Set", "builtins.set"),
    ("typing.FrozenSet", "builtins.frozenset"),
    ("typing.Tuple", "builtins.tuple"),
    ("typing.Type", "builtins.type"),
    ("typing.Text", "builtins.str"),
    ("typing.Deque", "collections.deque"),
    ("typing.DefaultDict", "collections.defaultdict"),
    ("typing.OrderedDict", "collections.OrderedDict"),
    ("typing.Counter", "collections.Counter"),
    ("typing.ChainMap", "collections.ChainMap"),
    ("typing.Pattern", "re.Pattern"),
    ("typing.Match", "re.Match"),
    ("typing.ContextManager", "contextlib.AbstractContextManager"),
    ("typing.AsyncContextManager", "contextlib.AbstractAsyncContextManager"),
    ("collections.Mapping", "collections.abc.Mapping"),
    ("collections.MutableMapping", "collections.abc.MutableMapping"),
    ("collections.Sequence", "collections.abc.Sequence"),
    ("collections.MutableSequence", "collections.abc.MutableSequence"),
    ("collections.Set", "collections.abc.Set"),
    ("collections.MutableSet", "collections.abc.MutableSet"),
    ("collections.Iterable", "collections.abc.Iterable"),
    ("collections.Iterator", "collections.abc.Iterator"),
    ("collections.Callable", "collections.abc.Callable"),
    ("collections.Hashable", "collections.abc.Hashable"),
    ("collections.Sized", "collections.abc.Sized"),
    ("collections.Container", "collections.abc.Container"),
    ("collections.KeysView", "collections.abc.KeysView"),
    ("collections.ItemsView", "collections.abc.ItemsView"),
    ("collections.ValuesView", "collections.abc.ValuesView"),
    ("collections.Generator", "collections.abc.Generator"),
    ("collections.Awaitable", "collections.abc.Awaitable"),
    ("collections.Coroutine", "collections.abc.Coroutine"),
    ("collections.AsyncIterable", "collections.abc.AsyncIterable"),
    ("collections.AsyncIterator", "collections.abc.AsyncIterator"),
    ("collections.AsyncGenerator", "collections.abc.AsyncGenerator"),
    ("collections.Reversible", "collections.abc.Reversible"),
    ("collections.ByteString", "collections.abc.ByteString"),
    ("collections.Collection", "collections.abc.Collection"),
)
_ABCS = (
    "Mapping",
    "MutableMapping",
    "Sequence",
    "MutableSequence",
    "Set",
    "MutableSet",
    "Iterable",
    "Iterator",
    "Generator",
    "Awaitable",
    "Coroutine",
    "AsyncIterable",
    "AsyncIterator",
    "AsyncGenerator",
    "Reversible",
    "Hashable",
    "Sized",
    "Container",
    "KeysView",
    "ItemsView",
    "ValuesView",
    "Callable",
    "Collection",
    "ByteString",
)
REEXPORTS = REEXPORTS + tuple((f"typing.{n}", f"collections.abc.{n}") for n in _ABCS)
_REEXPORT_MAP = dict(REEXPORTS)
# ``typing_extensions`` mirrors ``typing`` for every name it re-exports: canonicalize it away.
_TYPING_MIRRORED = tuple(
    name
    for name in (
        "Self",
        "TypeAlias",
        "ParamSpec",
        "Concatenate",
        "TypeGuard",
        "LiteralString",
        "Never",
        "assert_type",
        "assert_never",
        "reveal_type",
        "TypeVarTuple",
        "Unpack",
        "dataclass_transform",
        "override",
        "TypeIs",
        "ReadOnly",
        "deprecated",
        "NoDefault",
        "Buffer",
        "get_original_bases",
        "get_overloads",
        "TypeAliasType",
        "Annotated",
        "TypedDict",
        "Protocol",
        "Final",
        "Literal",
    )
)
REEXPORTS = REEXPORTS + tuple((f"typing_extensions.{n}", f"typing.{n}") for n in _TYPING_MIRRORED)
_REEXPORT_MAP = dict(REEXPORTS)


def canonical_path(path: str) -> str:
    """Canonicalize a resolved dotted path through the one-way re-export table.

    ``builtins.X`` and bare ``X`` are the same object, so the prefix is dropped: rules may
    target ``list`` or ``builtins.list`` interchangeably.
    """
    found = _REEXPORT_MAP.get(path)
    if found is None:
        return path[10:] if path.startswith("builtins.") else path
    return found[10:] if found.startswith("builtins.") else found


def matches_target(path: str, targets: Iterable[str]) -> bool:
    """True when ``path`` (after canonicalization) equals one of ``targets`` or a ``prefix*`` pattern."""
    canonical = canonical_path(path)
    for target in targets:
        if target.endswith("*"):
            if canonical.startswith(target[:-1]):
                return True
        elif canonical == target or path == target or canonical_path(target) == canonical:
            return True
    return False
