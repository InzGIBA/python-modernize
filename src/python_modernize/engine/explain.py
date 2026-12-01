"""``explain <id>...``: full rule passports with before/after, behavior, and API docs.

Mirrors the Rust ``explain`` layout: one block per rule separated by ``---``, each with
availability, before/after examples (from the passport, falling back to the paired
fixture), the five behavioral axes, SemVer impact, when to keep the old form, what to check,
related Ruff lints, and the stabilized API / documentation resolved from the lazily loaded
release inventory.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from python_modernize.engine.errors import UsageError

if TYPE_CHECKING:
    from python_modernize.engine.catalog import CatalogBundle, PyprojectRule, RuleMeta, TextRule

FIXTURE_MARKER = re.compile(r"#~\s*(\S+)?\s*$")


def explain_rules(
    catalog: CatalogBundle, ids: list[str], *, fixtures: dict[str, str] | None = None
) -> str:
    if not ids:
        raise UsageError("`explain` requires at least one rule ID")
    sections: list[str] = []
    for raw in ids:
        rule_id = raw.strip()
        if not rule_id:
            continue
        meta = catalog.lookup(rule_id)
        prefix = ""
        if meta is not None and meta.id != rule_id:
            prefix = f"note: `{rule_id}` is an alias for `{meta.id}`\n\n"
        if meta is not None:
            sections.append(prefix + _render_entry(catalog, meta, fixtures or catalog.fixtures()))
        elif rule_id in catalog.pyproject_rules:
            sections.append(prefix + _render_pyproject(catalog, catalog.pyproject_rules[rule_id]))
        elif rule_id in catalog.text_rules:
            sections.append(prefix + _render_text(catalog, catalog.text_rules[rule_id]))
        else:
            raise UsageError(f"unknown rule `{rule_id}` in active catalog")
    return "\n---\n\n".join(sections).rstrip("\n") + "\n"


def _render_entry(catalog: CatalogBundle, meta: RuleMeta, fixtures: dict[str, str]) -> str:
    flavor = catalog.flavor
    lines = [
        f"Rule: {meta.id} (track: {meta.track.value}, class: {meta.cls.label}, impact: {meta.impact.value})",
    ]
    if meta.aliases:
        lines.append(f"Aliases: {', '.join(meta.aliases)}")
    status = f"Status: {meta.status.value}, default = {meta.default.value}, confidence = {meta.confidence.value}"
    if meta.earned is not None:
        status += f", earned = {meta.earned.value}"
    lines.append(status)
    lines.append(f"Summary: {meta.message}")
    lines.append("")
    lines.append("Availability:")
    lines.append(f"  Minimum {flavor.primary_axis.label} version: {meta.since}")
    py_since = getattr(meta, "py_since", None)
    if py_since is not None and flavor.primary_axis.name != "python":
        lines.append(f"  Minimum Python version: {py_since}")
    if meta.annotation:
        lines.append(
            "  Annotation positions: yes (lazy annotation positions relax the runtime version floor)"
        )
    if meta.backport:
        lines.append(f"  Backport: `{meta.backport}`")
    if meta.requires_dependency:
        lines.append(f"  Requires dependency: {meta.requires_dependency}")
    if meta.supersedes:
        lines.append(f"  Supersedes: {', '.join(meta.supersedes)}")
    superseded_by = sorted(
        r for r, closure in catalog.supersedes_closure.items() if meta.id in closure
    )
    if superseded_by:
        lines.append(f"  Superseded by: {', '.join(superseded_by)} (when both match the same span)")
    lines.append("")
    lines.append("Before / After:")
    before, after = _examples(meta, fixtures)
    lines.append("  Before:")
    lines.extend(f"    {line}" for line in before.split("\n"))
    lines.append("  After:")
    lines.extend(f"    {line}" for line in after.split("\n"))
    lines.append("")
    lines.append("Behavioral differences:")
    if meta.behavior is None:
        lines.append(
            "  none (identical across evaluation, evaluation-count, exceptions, type-checking, and runtime)"
        )
    else:
        b = meta.behavior
        lines.append(f"  evaluation:       {b.evaluation}")
        lines.append(f"  evaluation-count: {b.evaluation_count}")
        lines.append(f"  exceptions:       {b.exceptions}")
        lines.append(f"  type-checking:    {b.type_checking}")
        lines.append(f"  runtime:          {b.runtime}")
    lines.append("")
    lines.append(f"SemVer impact: {meta.semver.value}")
    lines.append(f"When to keep old form: {meta.keep_when or 'none'}")
    lines.append(_what_to_check(meta))
    if meta.ruff_candidate_note:
        lines.append(f"Type-wall / Ruff note: {meta.ruff_candidate_note}")
    if meta.ruff_lints:
        lines.append(
            "Ruff lints: " + ", ".join(f"{lint.name} ({lint.relation})" for lint in meta.ruff_lints)
        )
    if meta.pylint:
        lines.append("Pylint: " + ", ".join(meta.pylint))
    lines.append("")
    lines.append("Stabilized API & documentation:")
    lines.extend(_docs(catalog, meta.requires))
    return "\n".join(lines)


def _what_to_check(meta: RuleMeta) -> str:
    parts = [p for p in (meta.check, None) if p]
    if meta.verified_by is not None:
        parts.append(f"verified-by = {meta.verified_by.value}")
    return "What to check: " + ("; ".join(parts) if parts else "none")


def _examples(meta: RuleMeta, fixtures: dict[str, str]) -> tuple[str, str]:
    if meta.before_example is not None and meta.after_example is not None:
        return meta.before_example.strip("\n"), meta.after_example.strip("\n")
    source = fixtures.get(f"{meta.id}.py")
    fixed = fixtures.get(f"{meta.id}.fixed.py")
    if source and fixed:
        before = _marked_or_head(source, meta.id)
        after = _marked_or_head(fixed, meta.id)
        if before and after:
            return before, after
    if meta.before_example is not None:
        return meta.before_example.strip("\n"), "(see API documentation below)"
    return "(see API documentation below)", "(see API documentation below)"


def _marked_or_head(text: str, rule_id: str) -> str:
    marked = []
    for line in text.split("\n"):
        stripped = FIXTURE_MARKER.sub("", line).rstrip()
        if "#~" in line:
            marked.append(stripped)
    if marked:
        return "\n".join(marked[:6])
    lines = [line for line in text.split("\n") if line.strip() and not line.startswith("#@")][:12]
    return "\n".join(lines)


def _docs(catalog: CatalogBundle, requires: tuple[str, ...]) -> list[str]:
    if not requires:
        return ["  (non-Python rule; see summary above)"]
    inventory = catalog.inventory
    out: list[str] = []
    seen: set[str] = set()
    for req in requires:
        entry = inventory.by_id.get(req)
        if entry is None or entry.id in seen:
            if entry is None:
                out.append(f"  - `{req}`")
            continue
        seen.add(entry.id)
        label = entry.id
        head = f"  - {label}"
        if entry.summary:
            out.append(f"{head}\n      summary: {entry.summary}")
        else:
            out.append(head)
        if entry.items:
            paths = [p for item in entry.items for p in item.paths]
            if paths:
                out.append(f"      api:       {', '.join(paths[:8])}")
            sigs = [item.signature for item in entry.items if item.signature]
            if sigs:
                out.append(f"      signature: {sigs[0]}")
        if entry.docs_url:
            out.append(f"      docs:      {entry.docs_url}")
        if entry.reference:
            out.append(f"      reference: {entry.reference}")
    return out


def _render_pyproject(catalog: CatalogBundle, rule: PyprojectRule) -> str:
    lines = [
        f"Rule: {rule.id} (track: pyproject)",
    ]
    if rule.aliases:
        lines.append(f"Aliases: {', '.join(rule.aliases)}")
    status = f"Status: {rule.status.value}, default = {rule.default.value}, confidence = {rule.confidence.value}"
    if rule.earned is not None:
        status += f", earned = {rule.earned.value}"
    lines.append(status)
    lines.append(f"Summary: {rule.summary}")
    if rule.explanation:
        lines.append(f"Explanation: {rule.explanation.strip()}")
    lines.append("")
    lines.append("Availability:")
    lines.append(f"  Minimum {catalog.flavor.primary_axis.label} version: {rule.since}")
    lines.append("  Target files: pyproject.toml")
    lines.append("")
    lines.append("Behavioral differences:")
    if rule.behavior is None:
        lines.append("  none")
    else:
        b = rule.behavior
        lines.append(f"  evaluation:       {b.evaluation}")
        lines.append(f"  evaluation-count: {b.evaluation_count}")
        lines.append(f"  exceptions:       {b.exceptions}")
        lines.append(f"  type-checking:    {b.type_checking}")
        lines.append(f"  runtime:          {b.runtime}")
    lines.append("")
    lines.append(f"SemVer impact: {rule.semver.value}")
    lines.append(f"When to keep old form: {rule.keep_when or 'none'}")
    parts = [p for p in (rule.check_message, None) if p]
    if rule.verified_by is not None:
        parts.append(f"verified-by = {rule.verified_by.value}")
    lines.append("What to check: " + ("; ".join(parts) if parts else "none"))
    lines.append("")
    lines.append("Stabilized API & documentation:")
    lines.extend(_docs(catalog, rule.requires))
    return "\n".join(lines)


def _render_text(catalog: CatalogBundle, rule: TextRule) -> str:
    lines = [f"Rule: {rule.id} (track: text)"]
    if rule.aliases:
        lines.append(f"Aliases: {', '.join(rule.aliases)}")
    lines.append(
        f"Status: {rule.status.value}, default = {rule.default.value}, confidence = {rule.confidence.value}"
    )
    lines.append(f"Summary: {rule.summary}")
    if rule.explanation:
        lines.append(f"Explanation: {rule.explanation.strip()}")
    lines.append("")
    lines.append("Availability:")
    lines.append(f"  Minimum {catalog.flavor.primary_axis.label} version: {rule.since}")
    lines.append(f"  File globs: {', '.join(rule.files)}")
    if rule.exclude_files:
        lines.append(f"  Excluded globs: {', '.join(rule.exclude_files)}")
    lines.append("")
    lines.append("Before / After:")
    lines.append(f"  Pattern:     `{rule.pattern}`")
    lines.append(
        f"  Replacement: `{rule.replacement}`"
        if rule.replacement is not None
        else "  (diagnostic-only)"
    )
    lines.append("")
    lines.append("Behavioral differences:")
    lines.append(
        "  none"
        if rule.behavior is None
        else "\n".join(f"  {k}: {v}" for k, v in vars(rule.behavior).items())
    )
    lines.append("SemVer impact: none (non-Python project text file)")
    lines.append(f"When to keep old form: {rule.keep_when or 'none'}")
    parts = [p for p in (rule.check_message, None) if p]
    if rule.verified_by is not None:
        parts.append(f"verified-by = {rule.verified_by.value}")
    lines.append("What to check: " + ("; ".join(parts) if parts else "none"))
    lines.append("")
    lines.append("Stabilized API & documentation:")
    lines.extend(
        _docs(catalog, rule.requires)
        if rule.requires
        else ["  (non-Python text rule; see summary above)"]
    )
    return "\n".join(lines)


def write(text: str, out: Callable[[str], None]) -> None:
    out(text)
