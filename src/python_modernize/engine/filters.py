"""Post-scan filters (``filters.rs`` of the family), applied in four strict stages.

1. **Ruff deduplication** — findings already reported by Ruff (``--ruff-messages`` JSON, or
   suppressed inline / project-wide via ``# noqa`` and ``[tool.ruff.lint] ignore`` for
   ``same-fix`` mappings) are dropped.
2. **Keep suppressions** — ``.<tool>.toml`` keep rules and inline
   ``# <tool>: keep <rule> — <reason>`` directives, evaluated *before* any slicing so keeps
   on untouched lines are still counted as hit under ``--diff``.
3. **Stale fingerprint / unused keep audit** — keeps whose target was scanned but never
   matched are reported as unused; keeps with a fingerprint whose site now has exactly
   one finding with a different fingerprint are reported as stale.
4. **``--since`` and ``--diff`` slicing** — applied last so a superseded rule can never
   resurface through a version filter.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from python_modernize.engine.config import config_keep_matches_finding
from python_modernize.engine.errors import UsageError
from python_modernize.engine.scan import Finding
from python_modernize.engine.version import Version

if TYPE_CHECKING:
    from python_modernize.engine.catalog import CatalogBundle
    from python_modernize.engine.config import EffectiveConfig
    from python_modernize.engine.discovery import ProjectModel
    from python_modernize.engine.runner import ScanReport
    from python_modernize.engine.vcs import ResolvedDiff


@dataclass(slots=True)
class RuffMessagesIndex:
    """Diagnostics from ``ruff check --output-format json`` keyed by file and code."""

    entries: dict[str, list[tuple[str, int, int]]] = field(
        default_factory=dict
    )  # rel -> (code, start_line, end_line)
    diagnostics: int = 0

    @classmethod
    def from_text(cls, text: str, root: Path, cwd: Path) -> RuffMessagesIndex:
        idx = cls()
        stripped = text.lstrip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # JSON Lines output: one diagnostic object per line.
            data = []
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    data.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise UsageError(
                        f"`--ruff-messages` input is not valid Ruff JSON: {exc}"
                    ) from exc
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            raise UsageError("`--ruff-messages` input must be a Ruff JSON array or JSON Lines")
        for item in data:
            if not isinstance(item, dict):
                continue
            code = item.get("code") or item.get("rule")
            filename = item.get("filename") or item.get("path") or item.get("file")
            location = item.get("location") or {}
            end = item.get("end_location") or {}
            if not code or not filename:
                continue
            rel = _normalize(filename, root, cwd)
            if rel is None:
                continue
            start_line = int(location.get("row", location.get("line", 0)) or 0)
            end_line = int(end.get("row", end.get("line", start_line)) or start_line)
            idx.entries.setdefault(rel, []).append(
                (str(code).upper(), start_line, max(end_line, start_line))
            )
            idx.diagnostics += 1
        if idx.diagnostics == 0 and stripped.startswith("["):
            # Also accept "diagnostics" wrappers.
            for item in data:
                if isinstance(item, dict) and isinstance(item.get("diagnostics"), list):
                    for diag in item["diagnostics"]:
                        code = diag.get("code")
                        filename = diag.get("filename")
                        if not code or not filename:
                            continue
                        rel = _normalize(filename, root, cwd)
                        if rel is None:
                            continue
                        loc = diag.get("location") or {}
                        endloc = diag.get("end_location") or {}
                        s = int(loc.get("row", 0) or 0)
                        e = int(endloc.get("row", s) or s)
                        idx.entries.setdefault(rel, []).append((str(code).upper(), s, max(e, s)))
                        idx.diagnostics += 1
        return idx

    @classmethod
    def from_file(cls, path: Path, root: Path, cwd: Path) -> RuffMessagesIndex:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError(f"failed to read `--ruff-messages` file `{path}`: {exc}") from exc
        return cls.from_text(text, root, cwd)

    def overlaps(self, rel_path: str, codes: Iterable[str], start_line: int, end_line: int) -> bool:
        wanted = {c.upper() for c in codes}
        for code, s, e in self.entries.get(rel_path, ()):
            if code in wanted and s <= end_line and start_line <= e:
                return True
        return False


def _normalize(filename: str, root: Path, cwd: Path) -> str | None:
    candidate = Path(filename)
    if not candidate.is_absolute():
        candidate = (
            (cwd / candidate).resolve()
            if (cwd / candidate).exists()
            else (root / candidate).resolve()
        )
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


@dataclass(slots=True)
class PostScanOptions:
    since_min: Version | None = None
    diff: ResolvedDiff | None = None
    ruff_index: RuffMessagesIndex | None = None
    narrowed: bool = False


def apply_post_scan_filters(
    report: ScanReport,
    catalog: CatalogBundle,
    config: EffectiveConfig,
    project: ProjectModel,
    opts: PostScanOptions,
) -> None:
    stats = report.stats
    findings = report.findings
    in_slice = lambda f: (  # noqa: E731
        (opts.since_min is None or f.since >= opts.since_min)
        and (opts.diff is None or opts.diff.matches_finding(f.rel_path, f.start_line, f.end_line))
    )

    # Stage 1: Ruff deduplication.
    kept: list[Finding] = []
    for f in findings:
        meta = catalog.entries.get(f.rule_id)
        same_fix = tuple(lint.code for lint in (meta.same_fix_ruff_lints if meta else ()))
        if f.suppressed_by_noqa:
            stats.suppressed_by_noqa += 1
            continue
        if (
            opts.ruff_index is not None
            and same_fix
            and opts.ruff_index.overlaps(f.rel_path, same_fix, f.start_line, f.end_line)
        ):
            stats.suppressed_by_ruff += 1
            continue
        kept.append(f)
    findings = kept

    # Stage 2: keep suppressions (config + inline), evaluated before slicing.
    hit_keep_ids: set[int] = set()
    after_keep: list[Finding] = []
    for f in findings:
        suppressed = f.suppressed_by_keep
        for _index, rule in enumerate(config.keep_rules):
            if config_keep_matches_finding(rule, f, require_fingerprint=True):
                suppressed = True
                hit_keep_ids.add(id(rule))
        if suppressed:
            stats.suppressed_by_keep += 1
            continue
        after_keep.append(f)
    findings = after_keep

    # Stage 3: stale fingerprint and unused keep audit.
    scanned = report.scanned_file_rules
    for rule in config.keep_rules:
        if id(rule) in hit_keep_ids:
            continue
        target_scanned = any(
            rel == rule.path_pattern or _glob(rule.path_pattern, rel)
            for rel, rid in scanned
            if rid == rule.rule_id or rid in _aliases(catalog, rule.rule_id)
        )
        if not target_scanned:
            continue
        if rule.fingerprint:
            candidates = [
                f
                for f in after_keep
                if f.rule_id == rule.rule_id and _path_matches(rule, f, project)
            ]
            if len(candidates) == 1 and not candidates[0].fingerprint.lower().startswith(
                rule.fingerprint.lower()
            ):
                new = candidates[0]
                cfg_rel = str(rule.source)
                report.warnings.append(
                    f"stale-fingerprint in {cfg_rel}: `{rule.rule_id}` at {new.rel_path}:{new.start_line} now has fingerprint "
                    f"`{new.fingerprint}` (short `{new.fingerprint[:8]}`), configured `{rule.fingerprint}`"
                )
                stats.stale_fingerprint_count += 1
                stats.stale_fingerprints.append(f"{new.rel_path}:{new.start_line} {rule.rule_id}")
                continue
        if opts.since_min is not None and _rule_since(catalog, rule.rule_id) < opts.since_min:
            continue
        stats.unused_keep_count += 1
        stats.unused_keeps.append(f"{rule.source}: {rule.path_pattern} {rule.rule_id}")
    for rel, sup in report.inline_keeps.items():
        if not sup.keeps:
            continue
        for directive in sup.keeps:
            if directive.line in sup.used_keep_lines:
                continue
            if opts.diff is not None and not opts.diff.touches(
                rel, directive.line, directive.line + 2
            ):
                continue
            scanned_any = any(
                rid in directive.rules or rid in _aliases(catalog, rid)
                for rel_path, rid in scanned
                if rel_path == rel
            )
            if scanned_any:
                stats.unused_keep_count += 1
                stats.unused_keeps.append(f"{rel}:{directive.line} {','.join(directive.rules)}")

    # Stage 4: --since and --diff slicing.
    sliced = [f for f in findings if in_slice(f)]
    if opts.since_min is not None:
        stats.off_by_default_rule_sites = {
            rid: count
            for rid, count in stats.off_by_default_rule_sites.items()
            if _rule_since(catalog, rid) >= opts.since_min
        }
    stats.has_placeholders_count = sum(1 for f in sliced if f.applicability == "HasPlaceholders")
    report.findings = sliced


def _rule_since(catalog: CatalogBundle, rule_id: str) -> Version:
    meta = catalog.lookup(rule_id)
    if meta is not None:
        return meta.since
    if rule_id in catalog.pyproject_rules:
        return catalog.pyproject_rules[rule_id].since
    if rule_id in catalog.text_rules:
        return catalog.text_rules[rule_id].since
    return Version((0,))


def _aliases(catalog: CatalogBundle, rule_id: str) -> set[str]:
    meta = catalog.lookup(rule_id)
    return set(meta.aliases) if meta is not None else set()


def _glob(pattern: str, rel: str) -> bool:
    from python_modernize.engine.config import compile_glob, has_glob_chars

    if has_glob_chars(pattern):
        return compile_glob(pattern).match(rel) is not None
    return False


def _path_matches(rule, f: Finding, project: ProjectModel) -> bool:
    return config_keep_matches_finding(rule, f, require_fingerprint=False)


def parse_ruff_messages(
    path: str | None, stdin_text: str | None, root: Path, cwd: Path
) -> RuffMessagesIndex | None:
    if path is None:
        return None
    if path == "-":
        if stdin_text is None:
            raise UsageError("`--ruff-messages -` requires stdin")
        return RuffMessagesIndex.from_text(stdin_text, root, cwd)
    return RuffMessagesIndex.from_file(Path(path), root, cwd)
