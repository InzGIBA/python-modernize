"""Template scanning: a small lexer for ``{% tag %}`` / ``{{ var|filter }}`` tokens and the rule
base class behind ``track = "template"`` passports (Django / Jinja-style templates).

Templates are not Python, so they get their own track instead of being forced through the
AST pipeline: :func:`lex_template` yields :class:`TemplateToken` objects (comments are skipped,
quoted strings are kept intact) and :class:`TemplateRule` subclasses visit the tags / filter
usages they declare.  Findings are :class:`~python_modernize.engine.scan.Finding` objects like
any other track, so reports, ``--diff`` scoping, keeps, fingerprints, and the transactional
``--fix`` all work unchanged on ``.html`` files.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from types import SimpleNamespace
from typing import ClassVar, Literal

from python_modernize.engine.astutil import SourceMap
from python_modernize.engine.fingerprint import fingerprint_v1
from python_modernize.engine.rule import EmitBuilder, Suggestion
from python_modernize.engine.scan import FileScanResult, _applicability, _axes_satisfied
from python_modernize.engine.scan import Finding as _Finding
from python_modernize.engine.version import Version

TemplateTokenKind = Literal["tag", "var"]

_TOKEN = re.compile(r"\{#.*?#\}|\{%(.+?)%\}|\{\{(.+?)\}\}", re.S)
_NOT_ANNOTATION = SimpleNamespace(string=False, lazy=False)


# ----------------------------------------------------------------------------------------
# Lexer
# ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TemplateToken:
    """One ``{% tag args %}`` or ``{{ variable|filter }}`` token."""

    kind: TemplateTokenKind
    start: int  # offset of the opening ``{%`` / ``{{``
    end: int  # offset after the closing ``%}`` / ``}}``
    inner_start: int  # offset just after the opening delimiter
    inner_end: int  # offset just before the closing delimiter
    raw: str  # inner text, stripped
    name: str | None  # tag name (``if``, ``include``, ...) or ``None`` for variables
    parts: tuple[str, ...]  # tag contents split on whitespace outside quotes (name first)

    @property
    def args(self) -> tuple[str, ...]:
        return self.parts[1:]


@dataclass(frozen=True, slots=True)
class FilterUse:
    """One ``|name`` or ``|name:arg`` application inside a ``{{ ... }}`` token."""

    name: str
    arg: str | None  # the argument text (``None`` when absent)
    start: int  # offset of the filter name
    end: int  # offset after the filter (including its argument)
    token: TemplateToken


def split_outside_quotes(text: str, sep: str) -> list[tuple[int, str]]:
    """Split ``text`` on ``sep`` outside quotes and brackets; returns ``(offset, piece)`` pairs."""
    out: list[tuple[int, str]] = []
    depth = 0
    quote: str | None = None
    piece_start = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif ch == sep and depth == 0:
            out.append((piece_start, text[piece_start:i]))
            piece_start = i + len(sep)
        i += 1
    out.append((piece_start, text[piece_start:]))
    return out


def _split_tag_args(raw: str) -> tuple[str | None, tuple[str, ...]]:
    """Tag name plus whitespace-separated arguments (quoted strings and ``k=v`` kept intact)."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in raw:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch.isspace():
            if buf:
                parts.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return (parts[0] if parts else None), tuple(parts)


def lex_template(source: str) -> tuple[list[TemplateToken], list[FilterUse]]:
    """Tokenize ``{% ... %}`` tags and ``{{ ... }}`` variables; comments are skipped.

    Filters are collected both from variables (``{{ x|length }}``) and from tag arguments
    (``{% if code|length_is:"4" %}``).
    """
    tokens: list[TemplateToken] = []
    filters: list[FilterUse] = []
    for match in _TOKEN.finditer(source):
        if match.group(1) is not None:
            inner = match.group(1)
            raw = inner.strip()
            name, parts = _split_tag_args(raw)
            token = TemplateToken(
                "tag",
                match.start(),
                match.end(),
                match.start(1),
                match.end(1),
                raw,
                name,
                parts,
            )
            tokens.append(token)
            base = match.start(1) + (len(inner) - len(inner.lstrip()))
            cursor = 0
            for part in parts:
                offset = raw.find(part, cursor)
                if offset < 0:
                    continue
                cursor = offset + len(part)
                filters.extend(
                    FilterUse(f.name, f.arg, f.start + base + offset, f.end + base + offset, token)
                    for f in _lex_filters(part)
                )
        elif match.group(2) is not None:
            inner = match.group(2)
            raw = inner.strip()
            token = TemplateToken(
                "var", match.start(), match.end(), match.start(2), match.end(2), raw, None, (raw,)
            )
            tokens.append(token)
            base = match.start(2) + (len(inner) - len(inner.lstrip()))
            filters.extend(
                FilterUse(f.name, f.arg, f.start + base, f.end + base, token)
                for f in _lex_filters(raw)
            )
    return tokens, filters


@dataclass(frozen=True, slots=True)
class _Filter:
    name: str
    arg: str | None
    start: int  # offset within the text handed to :func:`_lex_filters`
    end: int


def _lex_filters(text: str) -> list[_Filter]:
    """Filter applications in a variable / tag argument (offsets relative to ``text``)."""
    out: list[_Filter] = []
    for offset, piece in split_outside_quotes(text, "|")[1:]:
        stripped = piece.strip()
        start = offset + (len(piece) - len(piece.lstrip()))
        name, arg = stripped, None
        for colon_offset, _chunk in split_outside_quotes(stripped, ":")[1:]:
            name = stripped[: colon_offset - 1].rstrip()
            arg = stripped[colon_offset:].lstrip()
            break
        out.append(_Filter(name, arg, start, start + len(stripped)))
    return out


def matching_end_tag(tokens: list[TemplateToken], opening: TemplateToken) -> TemplateToken | None:
    """The ``{% end<name> %}`` that closes ``opening`` (nesting-aware, by tag name)."""
    if opening.name is None:
        return None
    depth = 0
    started = False
    for token in tokens:
        if token is opening:
            started = True
            continue
        if not started or token.kind != "tag" or token.name is None:
            continue
        if token.name == opening.name:
            depth += 1
        elif token.name == f"end{opening.name}":
            if depth == 0:
                return token
            depth -= 1
    return None


# ----------------------------------------------------------------------------------------
# Rule API
# ----------------------------------------------------------------------------------------


class TemplateRule:
    """Base class for executable template detectors (``track = "template"``)."""

    id: ClassVar[str]
    tags: ClassVar[tuple[str, ...]] = ()  # ``{% name ... %}`` tags to visit
    filters: ClassVar[tuple[str, ...]] = ()  # ``{{ x|name }}`` filters to visit
    needles: ClassVar[tuple[str, ...]] = ()  # every substring must appear in the file

    def check(self, ctx: TemplateContext) -> None:
        """Default dispatch: visit every declared tag and filter usage."""
        if not self.tags and not self.filters:
            raise NotImplementedError(
                f"rule {self.id} must declare `tags`/`filters` or override `check`"
            )
        for token in ctx.tokens:
            if token.kind == "tag" and token.name in self.tags:
                self.match_tag(ctx, token)
        for use in ctx.filters:
            if use.name in self.filters:
                self.match_filter(ctx, use)

    def match_tag(self, ctx: TemplateContext, tag: TemplateToken) -> None:  # pragma: no cover
        raise NotImplementedError

    def match_filter(self, ctx: TemplateContext, use: FilterUse) -> None:  # pragma: no cover
        raise NotImplementedError

    @classmethod
    def prefilter(cls, source: str) -> bool:
        return all(needle in source for needle in cls.needles)

    def __repr__(self) -> str:
        return f"<TemplateRule {self.id}>"


_TEMPLATE_REGISTRY: list[type[TemplateRule]] = []


def template_rule(cls: type[TemplateRule]) -> type[TemplateRule]:
    """Class decorator registering a :class:`TemplateRule` subclass in import order."""
    if not getattr(cls, "id", None):
        raise TypeError(f"{cls.__name__} must define a class attribute `id`")
    if any(existing.id == cls.id for existing in _TEMPLATE_REGISTRY):
        raise TypeError(f"duplicate rule id `{cls.id}` registered by {cls.__module__}")
    _TEMPLATE_REGISTRY.append(cls)
    return cls


def registered_template_rules(package: str | None = None) -> list[TemplateRule]:
    """Fresh instances of every registered template rule defined inside ``package``."""
    prefix = f"{package}." if package else None
    return [
        cls() for cls in _TEMPLATE_REGISTRY if prefix is None or cls.__module__.startswith(prefix)
    ]


# ----------------------------------------------------------------------------------------
# Per-file context and scanning
# ----------------------------------------------------------------------------------------


class TemplateContext:
    """Everything a template rule may ask about one template file."""

    __slots__ = (
        "axes_reliable",
        "filters",
        "flavor",
        "out",
        "package",
        "path",
        "rel_path",
        "smap",
        "source",
        "tokens",
        "trace",
        "versions",
    )

    def __init__(self, *, path, rel_path: str, package, flavor, source: str) -> None:
        self.path = path
        self.rel_path = rel_path
        self.package = package
        self.flavor = flavor
        self.source = source
        self.smap = SourceMap(source)
        self.tokens, self.filters = lex_template(source)
        self.out: list[EmitBuilder] = []
        self.trace: list[tuple[str, int, str]] = []
        self.versions: dict[str, Version | None] = package.axis_versions
        self.axes_reliable: dict[str, bool] = package.axes_reliable

    def version(self, axis: str) -> Version | None:
        return self.versions.get(axis)

    def annotation_state(self, _token) -> SimpleNamespace:
        return _NOT_ANNOTATION  # templates have no annotations; satisfies the shared applicability check

    def span(self, token: TemplateToken | FilterUse):
        from python_modernize.engine.astutil import Span

        return Span(self.smap.pos_from_offset(token.start), self.smap.pos_from_offset(token.end))

    def segment(self, token: TemplateToken | FilterUse) -> str:
        return self.source[token.start : token.end]

    def line_of(self, token: TemplateToken | FilterUse) -> int:
        return self.smap.pos_from_offset(token.start).line

    def text(self, start: int, end: int) -> str:
        return self.source[start:end]

    def emit(
        self,
        rule: TemplateRule,
        token: TemplateToken | FilterUse,
        *,
        span=None,
        message: str | None = None,
        suggestion: Suggestion | None = None,
    ) -> EmitBuilder:
        builder = EmitBuilder(rule, token, span or self.span(token), message, suggestion)
        self.out.append(builder)
        return builder

    def reject(self, token: TemplateToken | FilterUse | None, reason: str) -> None:
        if token is not None:
            self.trace.append(("reject", self.line_of(token), reason))


class TemplateScanTask:
    """Picklable unit of work for one template file."""

    def __init__(self, *, path, rel_path, package, flavor, rules, metas, supersedes) -> None:
        self.path = path
        self.rel_path = rel_path
        self.package = package
        self.flavor = flavor
        self.rules = rules
        self.metas = metas
        self.supersedes = supersedes


def _template_keeps(source: str, prefix: str) -> dict[str, list[tuple[int, str]]]:
    """Inline keeps written as template comments: ``{# <tool>: keep <rule> — <reason> #}``."""
    out: dict[str, list[tuple[int, str]]] = {}
    pattern = re.compile(rf"\s*{re.escape(prefix)}: keep ([a-z0-9-]+)\s*(?:—|--|:)?\s*(.*?)\s*$")
    for match in re.finditer(r"\{#(.*?)#\}", source, re.S):
        m = pattern.match(match.group(1))
        if m:
            line = source.count("\n", 0, match.start()) + 1
            out.setdefault(m.group(1), []).append((line, m.group(2).strip()))
    return out


def _valid_edits(suggestion: Suggestion) -> bool:
    ordered = sorted(suggestion.edits, key=lambda e: (e.start, e.end))
    for a, b in itertools.pairwise(ordered):
        if a.end > b.start:
            return False
    return all(e.start <= e.end for e in suggestion.edits)


def scan_template_file(task: TemplateScanTask) -> FileScanResult:
    """Run every template rule in ``task`` over one template file."""
    result = FileScanResult()
    try:
        raw = task.path.read_bytes()
    except OSError as exc:
        result.rule_errors.append(f"{task.rel_path} ({type(exc).__name__}: {exc})")
        return result
    if b"\x00" in raw[:8192]:
        result.stats.skipped_binary_files += 1
        return result
    try:
        source = raw.decode("utf-8")
    except UnicodeDecodeError:
        result.stats.skipped_non_utf8_files += 1
        return result
    result.stats.template_files_scanned += 1
    ctx = TemplateContext(
        path=task.path,
        rel_path=task.rel_path,
        package=task.package,
        flavor=task.flavor,
        source=source,
    )
    keeps = _template_keeps(source, task.flavor.keep_prefix)
    for rule in task.rules:
        meta = task.metas.get(rule.id)
        if meta is None:
            continue
        try:
            if not rule.prefilter(source):
                continue
            if not _axes_satisfied(meta, ctx)[0]:
                continue
            rule.check(ctx)
        except Exception as exc:
            location = f"{task.rel_path} {rule.id} ({type(exc).__name__}: {exc})"
            result.stats.panicked_locations.append(location)
            result.rule_errors.append(location)
    ordinals: dict[tuple[str, str], int] = {}
    for builder in ctx.out:
        meta = task.metas.get(builder.rule.id)
        token = builder.node
        if meta is None or token is None:
            continue
        start, end = builder.span.start.offset, builder.span.end.offset
        if end < start or end > len(ctx.source):
            continue
        suggestion = builder.suggestion
        notes: list[str] = []
        if meta.check:
            notes.append(meta.check)
        notes.extend(builder.check_notes)
        verified_by = builder.verified_by or meta.verified_by
        if suggestion is not None and not _valid_edits(suggestion):
            ctx.reject(token, "replacement failed validation")
            suggestion = None
            notes.append("replacement could not be validated")
        applicable = _applicability(
            meta, builder, suggestion, notes, verified_by, True, True, False, ctx
        )
        line = builder.span.start.line
        covering = [
            (k_line, reason)
            for k_line, reason in keeps.get(builder.rule.id, [])
            if k_line <= line <= k_line + 3
        ]
        if covering and all(reason for _l, reason in covering):
            result.stats.suppressed_by_keep += 1
            continue
        sketch = re.sub(r"\s+", " ", ctx.source[start:end])[:80]
        ordinal = ordinals.get((builder.rule.id, sketch), 0)
        ordinals[(builder.rule.id, sketch)] = ordinal + 1
        primary = None
        if suggestion is not None:
            primary = suggestion.display
            if primary is None and suggestion.edits:
                primary = suggestion.edits[0].content
        result.findings.append(
            _Finding(
                rule_id=meta.id,
                aliases=meta.aliases,
                supersedes=(),
                message=builder.message_override or meta.message,
                track="template",
                rel_path=ctx.rel_path,
                pkg_rel_path=ctx.rel_path,
                package_name=ctx.package.name,
                start=start,
                end=end,
                start_line=builder.span.start.line,
                start_col=builder.span.start.col,
                end_line=builder.span.end.line,
                end_col=builder.span.end.col,
                since=meta.since,
                requires=meta.requires,
                confidence=meta.confidence.value,
                status=meta.status.value,
                default=meta.default.value,
                semver=meta.semver.value,
                semver_position="internal_item",
                applicability=applicable,
                verified_by=None if verified_by is None else verified_by.value,
                check_condition="; ".join(dict.fromkeys(n for n in notes if n)) or None,
                keep_when=meta.keep_when,
                behavior=None,
                ruff_lints=(),
                suggested_replacement=primary,
                edits=tuple(
                    (e.start, e.end, e.content, e.label)
                    for e in (suggestion.edits if suggestion else ())
                ),
                preserved_holes=(),
                matched_text=ctx.source[start:end],
                context_lines=((line, ctx.smap.line_text(line)),),
                scope_chain="",
                structural_sketch=sketch,
                enclosing_anchor_lines=(line,),
                version_reliable=all(
                    ctx.axes_reliable.get(axis, False) for axis in (ctx.flavor.primary_axis.name,)
                ),
                fingerprint=fingerprint_v1(
                    meta.id, ctx.package.name, ctx.rel_path, "", sketch, ordinal
                ),
                specificity=builder.specificity,
                suppressed_by_noqa=False,
                under_test=False,
                annotation_relaxed=False,
            )
        )
    for rule_id, entries in keeps.items():
        for k_line, reason in entries:
            if not reason:
                result.suppressions.warnings.append(
                    f"{task.rel_path}:{k_line}: keep for `{rule_id}` is missing a reason"
                )
    return result


__all__ = [
    "FilterUse",
    "TemplateContext",
    "TemplateRule",
    "TemplateScanTask",
    "TemplateToken",
    "lex_template",
    "matching_end_tag",
    "registered_template_rules",
    "scan_template_file",
    "split_outside_quotes",
    "template_rule",
]
