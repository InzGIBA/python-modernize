"""Structural ``pyproject.toml`` rules (``manifest_rules.rs`` of the family).

Detectors are named in ``catalog/pyproject-rules.toml`` (``detector = "..."``) and
implemented by the flavor's rules package (``<package>.rules.pyproject.DETECTORS``).  They
receive the lossless :class:`TomlIndex` plus the parsed data and yield :class:`ManifestEmission`
objects; the engine converts them into findings with the same gates as AST rules
(version floor, dependency, applicability) and the same ``finding`` shape, so reports,
``--fix``, fingerprints, and keep rules work uniformly across tracks.
"""

from __future__ import annotations

import importlib
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from python_modernize.engine.astutil import SourceMap
from python_modernize.engine.catalog import Applicability, Confidence, PyprojectRule, VerifiedBy
from python_modernize.engine.config import EffectiveConfig
from python_modernize.engine.errors import CatalogError
from python_modernize.engine.fingerprint import fingerprint_v1
from python_modernize.engine.rule import Edit
from python_modernize.engine.scan import Finding
from python_modernize.engine.toml_spans import TomlIndex, TomlKey, TomlTable, index_toml

if TYPE_CHECKING:
    from python_modernize.engine.catalog import CatalogBundle
    from python_modernize.engine.discovery import PackageModel, ProjectModel

ManifestDetector = Callable[["ManifestContext"], Iterable["ManifestEmission"]]


@dataclass(slots=True)
class ManifestEmission:
    span: tuple[int, int]  # character range in the manifest text
    message: str | None = None
    edits: tuple[Edit, ...] = ()
    replacement: str | None = None  # text shown for the *primary* span
    check_notes: list[str] = field(default_factory=list)
    verified_by: VerifiedBy | None = None
    scope_chain: str = ""  # e.g. ``project.dependencies``
    sketch: str = ""
    anchor_lines: tuple[int, ...] = ()


@dataclass(slots=True)
class ManifestContext:
    path: Path
    rel_path: str
    text: str
    index: TomlIndex
    data: dict
    package: PackageModel
    project: ProjectModel
    rule: PyprojectRule
    catalog: CatalogBundle
    config: EffectiveConfig
    smap: SourceMap

    def segment(self, key: TomlKey) -> str:
        return self.text[key.value_start : key.value_end]

    def table_data(self, *path: str) -> Any:
        node: Any = self.data
        for part in path:
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node


_DETECTOR_CACHE: dict[str, dict[str, ManifestDetector]] = {}


def detectors_for(rules_path: str) -> dict[str, ManifestDetector]:
    cached = _DETECTOR_CACHE.get(rules_path)
    if cached is None:
        module = importlib.import_module(f"{rules_path}.pyproject")
        table = getattr(module, "DETECTORS", None)
        if not isinstance(table, dict):
            raise CatalogError(f"`{rules_path}.pyproject` must define a `DETECTORS` dict")
        cached = dict(table)
        _DETECTOR_CACHE[rules_path] = cached
    return cached


def scan_pyproject_file(
    path: Path,
    rel_path: str,
    package: PackageModel,
    catalog: CatalogBundle,
    config: EffectiveConfig,
    project: ProjectModel,
) -> list[Finding]:
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []  # discovery already warned about the unparsable manifest
    index = index_toml(text)
    smap = SourceMap(text)
    detectors = detectors_for(project.flavor.rules_path)
    axis = project.flavor.primary_axis.name
    out: list[Finding] = []
    ordinals: dict[tuple[str, str, str], int] = {}
    for rule_id, rule in catalog.pyproject_rules.items():
        detector = detectors.get(rule.detector)
        if detector is None:
            continue
        on, _ = config.is_rule_enabled(
            rule_id,
            aliases=rule.aliases,
            status=rule.status.value,
            default=rule.default.value,
            pkg_dir=package.pkg_dir,
        )
        if not on:
            continue
        basis = package.basis(axis)
        if basis.version < rule.since:
            continue
        ctx = ManifestContext(
            path, rel_path, text, index, data, package, project, rule, catalog, config, smap
        )
        for em in detector(ctx):
            start, end = em.span
            if end < start or end > len(text):
                continue
            notes: list[str] = []
            if rule.check_message:
                notes.append(rule.check_message)
            notes.extend(em.check_notes)
            reliable = basis.reliable
            if not reliable:
                notes.append(
                    f"assumed {project.flavor.display(axis, basis.version)} (unreliable basis: {basis.source_label})"
                )
            applicable: str | None = None
            if em.edits or em.replacement is not None:
                applicable = (
                    Applicability.MACHINE.value
                    if rule.confidence is Confidence.EXACT
                    and rule.behavior is None
                    and reliable
                    and rule.earned is Applicability.MACHINE
                    and not notes
                    and em.verified_by is None
                    else Applicability.MAYBE.value
                )
            check_condition = (
                "; ".join(dict.fromkeys(n for n in (s.strip() for s in notes) if n)) or None
            )
            primary = em.replacement
            if primary is None and em.edits:
                covering = [e for e in em.edits if e.start <= start and end <= e.end]
                primary = min(covering, key=lambda e: e.end - e.start).content if covering else None
            sp, ep = smap.pos_from_offset(start), smap.pos_from_offset(end)
            sketch = em.sketch or text[start:end].strip()
            key = (rule_id, em.scope_chain, sketch)
            ordinal = ordinals.get(key, 0)
            ordinals[key] = ordinal + 1
            out.append(
                Finding(
                    rule_id=rule_id,
                    aliases=rule.aliases,
                    supersedes=(),
                    message=em.message or rule.summary,
                    track="pyproject",
                    rel_path=rel_path,
                    pkg_rel_path=rel_path,
                    package_name=package.name,
                    start=start,
                    end=end,
                    start_line=sp.line,
                    start_col=sp.col,
                    end_line=ep.line,
                    end_col=ep.col,
                    since=rule.since,
                    requires=rule.requires,
                    confidence=rule.confidence.value,
                    status=rule.status.value,
                    default=rule.default.value,
                    semver=rule.semver.value,
                    semver_position="internal_item",
                    applicability=applicable,
                    verified_by=None if em.verified_by is None else em.verified_by.value,
                    check_condition=check_condition,
                    keep_when=rule.keep_when,
                    behavior=None
                    if rule.behavior is None
                    else {
                        "evaluation": rule.behavior.evaluation,
                        "evaluation-count": rule.behavior.evaluation_count,
                        "exceptions": rule.behavior.exceptions,
                        "type-checking": rule.behavior.type_checking,
                        "runtime": rule.behavior.runtime,
                    },
                    ruff_lints=(),
                    suggested_replacement=primary,
                    edits=tuple((e.start, e.end, e.content, e.label) for e in em.edits),
                    preserved_holes=(),
                    matched_text=text[start:end],
                    context_lines=_context(smap, sp.line, ep.line, text),
                    scope_chain=em.scope_chain,
                    structural_sketch=sketch,
                    enclosing_anchor_lines=em.anchor_lines or (sp.line,),
                    version_reliable=reliable,
                    fingerprint=fingerprint_v1(
                        rule_id, package.name, rel_path, em.scope_chain, sketch, ordinal
                    ),
                    specificity=20,
                )
            )
    return out


def _context(
    smap: SourceMap, start_line: int, end_line: int, text: str
) -> tuple[tuple[int, str], ...]:
    lines = text.split("\n")
    out = []
    for line in range(start_line, min(end_line, start_line + 11) + 1):
        if 1 <= line <= len(lines):
            out.append((line, lines[line - 1].rstrip("\r")))
    return tuple(out)


def remove_array_element(
    text: str, key: TomlKey, index: int, *, remove_key_when_empty: bool = False
) -> Edit | None:
    """Edit that removes element ``index`` from the array value of ``key`` (comma-aware).

    With ``remove_key_when_empty`` the whole ``key = [...]`` statement is deleted when this
    is the only element, so no empty ``key = []`` is left behind.
    """
    elements = _array_elements(text, key.value_start, key.value_end)
    if index >= len(elements):
        return None
    if remove_key_when_empty and len(elements) == 1:
        return remove_key(text, key)
    start, end = elements[index]
    if index < len(elements) - 1:
        next_start = elements[index + 1][0]
        return Edit(start, next_start, "", "remove array element")
    if index > 0:
        prev_end = elements[index - 1][1]
        return Edit(prev_end, end, "", "remove array element")
    return Edit(start, end, "", "remove array element")


def remove_key(text: str, key: TomlKey) -> Edit | None:
    """Delete the whole ``key = value`` line(s), including the trailing newline."""
    line_start = key.key_start - (len(text[: key.key_start].split("\n")[-1]))
    _, line_end = _line_bounds(text, key.value_end)
    return Edit(line_start, line_end, "", "remove empty array")


def _line_bounds(text: str, offset: int) -> tuple[int, int]:
    start = text.rfind("\n", 0, offset) + 1
    end = text.find("\n", offset)
    return start, (len(text) if end == -1 else end + 1)


def array_element_value(text: str, span: tuple[int, int]) -> str:
    raw = text[span[0] : span[1]].strip()
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        try:
            return tomllib.loads(f"v = {raw}")["v"]
        except tomllib.TOMLDecodeError:
            return raw[1:-1]
    return raw


def _array_elements(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Top-level element spans of a TOML array value spanning ``[start, end)``."""
    out: list[tuple[int, int]] = []
    i = start + 1
    depth = 0
    elem_start = -1
    quote: str | None = None
    while i < end - 1:
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            if elem_start == -1:
                elem_start = i
        elif ch in "\"'":
            quote = ch
            if elem_start == -1:
                elem_start = i
            if text.startswith('"""', i) or text.startswith("'''", i):
                d = text[i : i + 3]
                j = text.find(d, i + 3, end)
                i = (j + 3) if j != -1 else end - 1
                continue
        elif ch == "#":
            j = text.find("\n", i)
            i = j if j != -1 else end - 1
            continue
        elif ch in "[{":
            depth += 1
            if elem_start == -1:
                elem_start = i
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            if elem_start != -1:
                out.append((elem_start, i))
                elem_start = -1
        elif not ch.isspace() and elem_start == -1:
            elem_start = i
        i += 1
    if elem_start != -1:
        out.append((elem_start, end - 1))
    return [(s, _rstrip(text, s, e)) for s, e in out]


def _rstrip(text: str, start: int, end: int) -> int:
    e = end
    while e > start and text[e - 1] in " \t\r\n":
        e -= 1
    # strip trailing comment on the element's last line
    line_start = text.rfind("\n", start, e) + 1
    line = text[line_start:e]
    if "#" in line:
        hash_idx = line.find("#")
        before = line[:hash_idx].rstrip()
        if before.endswith(","):
            before = before[:-1].rstrip()
        return line_start + len(before)
    return e


def table_span(table: TomlTable) -> tuple[int, int]:
    return (table.header_start, table.header_end)
