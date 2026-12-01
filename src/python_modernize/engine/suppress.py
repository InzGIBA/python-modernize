"""Inline suppression directives: ``# <tool>: keep <rule> — <reason>`` and Ruff ``# noqa``.

A keep directive names one or more rules (canonical id or alias) and *must* carry a reason
so future readers know why the older form was kept.  It suppresses a finding when it sits
on the finding's own lines, or directly above the finding's statement with only comment
lines in between (no blank lines, no code) — the same association rules as
``cargo-modernize``.  Malformed directives (missing rule or reason) never suppress and are
reported as warnings instead.

Ruff's ``# noqa`` is honored for rules that map to a ``same-fix`` Ruff lint, mirroring how
the Rust engine honors ``#[allow(clippy::...)]``; bare ``# noqa`` and file-level
``# ruff: noqa`` suppress everything on their line / file.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from python_modernize.engine.context import FileContext

_SEPARATORS = ("—", "–", " -- ", " - ", ":")
_NOQA_RE = re.compile(
    r"#\s*ruff\s*:\s*noqa\b\s*(?::\s*(?P<codes>[A-Z]+[0-9]*(?:\s*,\s*[A-Z]+[0-9]*)*))?", re.I
)
_LINE_NOQA_RE = re.compile(
    r"#\s*noqa\b\s*(?::\s*(?P<codes>[A-Z]+[0-9]*(?:\s*,\s*[A-Z]+[0-9]*)*))?", re.I
)


@dataclass(frozen=True, slots=True)
class KeepDirective:
    line: int
    rules: tuple[str, ...]
    reason: str
    text: str


@dataclass(frozen=True, slots=True)
class NoqaDirective:
    line: int
    codes: frozenset[str]  # empty = bare noqa (all codes)


@dataclass(slots=True)
class FileSuppressions:
    keeps: list[KeepDirective] = field(default_factory=list)
    noqas: list[NoqaDirective] = field(default_factory=list)
    file_exempt_codes: frozenset[str] = frozenset()
    file_exempt_all: bool = False
    warnings: list[str] = field(default_factory=list)
    used_keep_lines: set[int] = field(default_factory=set)

    def noqa_codes_on(self, line: int) -> frozenset[str] | None:
        """Codes suppressed on ``line``; an empty set means *bare* noqa (everything)."""
        codes: frozenset[str] | None = None
        for directive in self.noqas:
            if directive.line == line:
                if not directive.codes:
                    return frozenset()
                codes = (codes or frozenset()) | directive.codes
        return codes


def parse_keep_directive(body: str, prefix: str) -> tuple[tuple[str, ...], str] | str | None:
    """Parse the text after ``#``.  Returns ``(rules, reason)``, ``None`` (not a directive),
    or a diagnostic string when the directive is malformed."""
    stripped = body.strip()
    needle = f"{prefix}:"
    if not stripped.lower().startswith(needle.lower()):
        return None
    rest = stripped[len(needle) :].strip()
    if not rest.lower().startswith("keep"):
        return None
    rest = rest[4:].strip()
    if not rest:
        return (
            f"keep directive is missing a rule id (expected `# {prefix}: keep <rule> — <reason>`)"
        )
    positions: list[tuple[int, str]] = []
    for sep in _SEPARATORS:
        idx = rest.find(sep)
        if idx > 0:
            positions.append((idx, sep))
    if positions:
        idx, sep = min(positions, key=lambda p: p[0])
        rules_part, reason = rest[:idx], rest[idx + len(sep) :]
    else:
        idx = rest.find("--")
        if idx <= 0:
            return f"keep directive for `{rest}` is missing a reason (expected `— <reason>`)"
        rules_part, reason = rest[:idx], rest[idx + 2 :]
    rules = tuple(r.strip() for r in rules_part.split(",") if r.strip())
    reason = reason.strip()
    if not rules:
        return "keep directive is missing a rule id"
    if not reason:
        return f"keep directive for `{', '.join(rules)}` is missing a reason"
    return rules, reason


def collect(ctx: FileContext, prefix: str) -> FileSuppressions:
    """Extract keep and noqa directives from real comment tokens."""
    out = FileSuppressions()
    if "#" not in ctx.source:
        return out
    keep_needle = f"{prefix}:"
    for comment in ctx.comments:
        body = comment.body
        lower = body.lower()
        if lower.startswith(keep_needle.lower()) or lower.startswith(f"{prefix.lower()}: keep"):
            parsed = parse_keep_directive(body, prefix)
            if parsed is None:
                continue
            if isinstance(parsed, str):
                out.warnings.append(f"{ctx.rel_path}:{comment.line}: {parsed}")
                continue
            rules, reason = parsed
            out.keeps.append(KeepDirective(comment.line, rules, reason, comment.text))
        elif lower.startswith("noqa"):
            m = _LINE_NOQA_RE.match(comment.text)
            if m is not None:
                out.noqas.append(NoqaDirective(comment.line, _codes(m.group("codes"))))
        elif lower.startswith("ruff:") and "noqa" in lower:
            m = _NOQA_RE.match(comment.text)
            if m is not None:
                codes = _codes(m.group("codes"))
                if codes:
                    out.file_exempt_codes = out.file_exempt_codes | codes
                else:
                    out.file_exempt_all = True
    return out


def _codes(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(c.strip().upper() for c in raw.split(",") if c.strip())


def keep_matches_finding(
    directive: KeepDirective,
    rule_id: str,
    aliases: Iterable[str],
    anchor_lines: Iterable[int],
    start_line: int,
    end_line: int,
    source_lines: list[str],
) -> bool:
    """Does ``directive`` suppress a finding spanning ``start_line..=end_line``?"""
    if rule_id not in directive.rules and not any(a in directive.rules for a in aliases):
        return False
    if start_line <= directive.line <= end_line:
        return True
    anchors = set(anchor_lines) | {start_line}
    for anchor in anchors:
        if directive.line < anchor and all(
            _is_comment_line(source_lines[i - 1]) for i in range(directive.line + 1, anchor)
        ):
            return True
    return False


def _is_comment_line(text: str) -> bool:
    stripped = text.strip()
    return bool(stripped) and stripped.startswith("#")


def noqa_suppresses(noqa_codes: frozenset[str] | None, same_fix_lints: Iterable[str]) -> bool:
    """``None`` = no noqa on the line; empty set = bare noqa."""
    if noqa_codes is None:
        return False
    if not noqa_codes:
        return True
    return any(code.upper() in noqa_codes for code in same_fix_lints)
