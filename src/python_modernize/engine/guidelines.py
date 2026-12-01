"""``guidelines list``: the compact, version-filtered index for humans and AI agents.

Rows are every catalog entry whose ``since`` is reachable for the requested versions,
sorted by ``since`` descending, impact descending, id ascending.  The ``compact`` format
drops impact/track and the hint line so a coding agent can load the whole relevant catalog
in a few kilobytes before pulling details with ``explain``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from python_modernize.engine.version import Version

if TYPE_CHECKING:
    from python_modernize.engine.catalog import CatalogBundle, RuleClass, RuleImpact, RuleMeta
    from python_modernize.engine.flavor import ToolFlavor


class GuidelinesFilter:
    __slots__ = ("cls", "framework_max", "impact", "msrv", "python_max", "since")

    def __init__(
        self,
        *,
        msrv: Version | None = None,
        since: Version | None = None,
        impact: RuleImpact | None = None,
        cls: RuleClass | None = None,
        framework_max: dict[str, Version] | None = None,
        python_max: Version | None = None,
    ) -> None:
        self.msrv = msrv
        self.since = since
        self.impact = impact
        self.cls = cls
        self.framework_max = framework_max or {}
        self.python_max = python_max

    def matches(self, meta: RuleMeta) -> bool:
        if self.msrv is not None and meta.since > self.msrv:
            return False
        if self.since is not None and meta.since < self.since:
            return False
        py_since = getattr(meta, "py_since", None)
        if py_since is not None and self.python_max is not None and py_since > self.python_max:
            return False
        if self.impact is not None and meta.impact is not self.impact:
            return False
        return not (self.cls is not None and meta.cls is not self.cls)

    def describe(self, flavor: ToolFlavor) -> str:
        parts: list[str] = []
        primary = flavor.primary_axis
        if self.msrv is not None:
            parts.append(f"{primary.label.lower()} <= {self.msrv}")
        if self.python_max is not None and primary.name != "python":
            parts.append(f"python <= {self.python_max}")
        if self.since is not None:
            parts.append(f"since >= {self.since}")
        if self.impact is not None:
            parts.append(f"impact = {self.impact.value}")
        if self.cls is not None:
            parts.append(f"class = {self.cls.label}")
        return ", ".join(parts) if parts else "all"


def list_guidelines(catalog: CatalogBundle, flt: GuidelinesFilter) -> list[RuleMeta]:
    rows = [m for m in catalog.rules_meta_sorted() if flt.matches(m)]
    return rows


def render_text(catalog: CatalogBundle, rows: list[RuleMeta], flt: GuidelinesFilter) -> str:
    flavor = catalog.flavor
    out = [f"{flavor.guidelines_title} ({len(rows)} entries; {flt.describe(flavor)}):"]
    for m in rows:
        out.append("  " + _row(m, compact=False))
    out.append("")
    out.append(
        f"hint: run `{flavor.name} explain <id1> [<id2> ...]` for before/after examples, edge cases, and API docs."
    )
    return "\n".join(out) + "\n"


def render_compact(catalog: CatalogBundle, rows: list[RuleMeta], flt: GuidelinesFilter) -> str:
    flavor = catalog.flavor
    out = [f"{flavor.guidelines_title} ({len(rows)} entries; {flt.describe(flavor)}):"]
    for m in rows:
        out.append(_row(m, compact=True))
    return "\n".join(out) + "\n"


def render_json(catalog: CatalogBundle, rows: list[RuleMeta], flt: GuidelinesFilter) -> str:
    return (
        json.dumps(
            [
                {
                    "id": m.id,
                    "since": str(m.since),
                    "class": m.cls.label,
                    "impact": m.impact.value,
                    "track": m.track.value,
                    "status": m.status.value,
                    "default": m.default.value,
                    "summary": m.summary,
                    "requires": list(m.requires),
                    "ruff_lints": [lint.name for lint in m.ruff_lints],
                }
                for m in rows
            ],
            indent=2,
        )
        + "\n"
    )


def _row(m: RuleMeta, *, compact: bool) -> str:
    if compact:
        tags = f"{m.since},{m.cls.label}" + (",off" if m.default.value == "off" else "")
        return f"{m.id} [{tags}] {m.summary}"
    tags = f"{m.since}, {m.cls.label}, {m.impact.value}, {m.track.value}" + (
        ", off" if m.default.value == "off" else ""
    )
    return f"{m.id} [{tags}] {m.summary}"


def write(text: str, out: Callable[[str], None]) -> None:
    out(text)
