"""Rule API: detectors, emissions, suggestions, and the registry.

Every executable rule is a :class:`Rule` subclass whose ``id`` matches a ``track = "ast"``
passport 1:1.  The engine dispatches ``match(ctx, node)`` for every AST node whose type is
listed in ``roots`` (after a cheap ``needles`` substring prefilter on the source), and the
detector reports through ``ctx.emit(...)`` / ``ctx.reject(...)``.  Emissions are then
validated, gated, conflict-resolved, and fingerprinted by the engine — detectors never
touch reports or files.
"""

from __future__ import annotations

import ast
import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import ClassVar, Literal

from python_modernize.engine.astutil import Span
from python_modernize.engine.catalog import VerifiedBy
from python_modernize.engine.context import FileContext
from python_modernize.engine.scopes import Binding

ReplacementKind = Literal["expr", "stmts", "module", "raw"]


@dataclass(frozen=True, slots=True)
class Edit:
    """A half-open ``[start, end)`` character replacement in the decoded source."""

    start: int
    end: int
    content: str
    label: str = ""  # optional human description (``"import functools"`` cleanup notes)


@dataclass(frozen=True, slots=True)
class ImportFix:
    """Deferred import maintenance attached to a suggestion.

    ``remove`` / ``rename`` only apply when *every* reference to the binding is rewritten
    by the applied fixes (so a partially rewritten file keeps compiling); ``add_import``
    inserts a module import when the qualified spelling is not yet in scope.
    """

    binding: Binding
    root_name: str
    action: Literal["remove", "rename", "add_import"]
    new_attr: str | None = None
    module: str | None = None


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A machine-readable replacement: the primary edit plus optional import maintenance."""

    message: str = "replace with the modernized form"
    edits: tuple[Edit, ...] = ()
    kind: ReplacementKind = "expr"
    preserved_holes: tuple[tuple[int, int], ...] = ()
    import_fixes: tuple[ImportFix, ...] = ()
    display: str | None = None  # override for the ``old -> new`` snippet when edits are partial


@dataclass(slots=True)
class EmitBuilder:
    """Fluent builder returned by ``ctx.emit``; mirrors ``EmitBuilder`` in the Rust engine."""

    rule: Rule
    node: ast.AST
    span: Span
    message_override: str | None
    suggestion: Suggestion | None
    specificity: int = 20
    check_notes: list[str] = field(default_factory=list)
    verified_by: VerifiedBy | None = None
    downgrade: bool = False
    sketch_override: str | None = None

    def check(self, note: str, *, verified_by: VerifiedBy | str | None = None) -> EmitBuilder:
        """Attach a *check* clause: the finding is kept but autofix is capped at ``MaybeIncorrect``."""
        if note and note not in self.check_notes:
            self.check_notes.append(note)
        if verified_by is not None:
            self.verified_by = VerifiedBy(verified_by)
        self.downgrade = True
        return self

    def with_specificity(self, value: int) -> EmitBuilder:
        self.specificity = value
        return self

    def message(self, text: str) -> EmitBuilder:
        self.message_override = text
        return self

    def verified(self, by: VerifiedBy | str) -> EmitBuilder:
        self.verified_by = VerifiedBy(by)
        return self

    def no_fix(self) -> EmitBuilder:
        """Keep the finding but drop its replacement (diagnostic only)."""
        self.suggestion = None
        return self

    def maybe_incorrect(self, note: str = "") -> EmitBuilder:
        self.downgrade = True
        if note and note not in self.check_notes:
            self.check_notes.append(note)
        return self


class Rule:
    """Base class for executable AST detectors."""

    id: ClassVar[str]
    roots: ClassVar[tuple[type[ast.AST], ...]] = ()
    needles: ClassVar[tuple[str, ...]] = ()  # every substring must appear in the file
    any_needles: ClassVar[tuple[str, ...]] = ()  # at least one must appear (empty = no requirement)

    def check(self, ctx: FileContext) -> None:
        """Default dispatch: visit every node whose type is in ``roots``."""
        roots = self.roots
        if not roots:
            raise NotImplementedError(f"rule {self.id} must declare `roots` or override `check`")
        for node in ast.walk(ctx.tree.tree):
            if isinstance(node, roots):
                self.match(ctx, node)

    def match(self, ctx: FileContext, node: ast.AST) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    @classmethod
    def prefilter(cls, source: str) -> bool:
        """Cheap substring gate: all ``needles`` and at least one ``any_needles`` must appear."""
        if not all(needle in source for needle in cls.needles):
            return False
        return not cls.any_needles or any(needle in source for needle in cls.any_needles)

    def __repr__(self) -> str:
        return f"<Rule {self.id}>"


_REGISTRY: list[type[Rule]] = []


def rule(cls: type[Rule]) -> type[Rule]:
    """Class decorator registering a :class:`Rule` subclass in import order."""
    if not getattr(cls, "id", None):
        raise TypeError(f"{cls.__name__} must define a class attribute `id`")
    if any(existing.id == cls.id for existing in _REGISTRY):
        raise TypeError(f"duplicate rule id `{cls.id}` registered by {cls.__module__}")
    _REGISTRY.append(cls)
    return cls


def registered_rules(package: str | None = None) -> list[Rule]:
    """Fresh instances of every registered rule (deterministic import order).

    ``package`` restricts the registry to detectors defined inside one flavor package
    (``python_modernize``, ``fastapi_modernize``, ...), so the shared engine never mixes
    catalogs when several flavors are installed in one process.
    """
    prefix = f"{package}." if package else None
    return [cls() for cls in _REGISTRY if prefix is None or cls.__module__.startswith(prefix)]


def make_suggestion(
    message: str,
    edits: Iterable[Edit],
    *,
    kind: ReplacementKind = "expr",
    preserved_holes: Sequence[tuple[int, int]] = (),
    import_fixes: Sequence[ImportFix] = (),
) -> Suggestion:
    ordered = tuple(sorted(edits, key=lambda e: (e.start, e.end)))
    for a, b in itertools.pairwise(ordered):
        if a.end > b.start:
            raise ValueError(f"overlapping edits in suggestion: {a} / {b}")
    return Suggestion(message, ordered, kind, tuple(preserved_holes), tuple(import_fixes))
