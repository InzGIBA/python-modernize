"""Regex text rules over CI workflows, Dockerfiles, scripts, and docs (``text_rules.rs``).

Text rules are declarative (``catalog/text-rules.toml``): file globs, a regex, an optional
replacement (``$1`` group expansion), and ``exclude-files`` globs.  Matching lines inside
an unquoted ``#`` comment are ignored for hash-comment file types, and applicability is
always capped at ``MaybeIncorrect`` because regexes cannot understand surrounding context.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from python_modernize.engine.catalog import Applicability, CatalogBundle, TextRule
from python_modernize.engine.config import EffectiveConfig, compile_glob
from python_modernize.engine.fingerprint import fingerprint_v1
from python_modernize.engine.scan import Finding

if TYPE_CHECKING:
    from python_modernize.engine.discovery import PackageModel, ProjectModel

MAX_FILE_BYTES = 2 * 1024 * 1024
HASH_COMMENT_SUFFIXES = (
    ".yml",
    ".yaml",
    ".mk",
    ".just",
    ".sh",
    ".bash",
    ".zsh",
    ".toml",
    ".cfg",
    ".ini",
    ".py",
    ".rb",
)
HASH_COMMENT_NAMES = ("Makefile", "GNUmakefile", "justfile", "Justfile", ".justfile")
HARD_EXCLUDED_SUFFIXES = (
    ".snap",
    ".stderr",
    ".stdout",
    ".expect",
    ".lock",
    ".min.js",
    ".min.css",
    ".map",
)
GENERATED_MARKERS = ("@generated", "DO NOT EDIT")


@dataclass(frozen=True, slots=True)
class CompiledTextRule:
    rule: TextRule
    regex: re.Pattern[str]
    globs: tuple[re.Pattern[str], ...]
    excludes: tuple[re.Pattern[str], ...]
    literals: tuple[str, ...]  # every one of these ASCII literals must appear (depth-0 runs)
    any_literals: tuple[str, ...]  # at least one of these must appear (alternations)
    fold_case: bool = False  # `(?i)` patterns: literals are compared case-insensitively

    def matches(self, rel_path: str) -> bool:
        if any(g.match(rel_path) for g in self.excludes):
            return False
        name = Path(rel_path).name
        return any(g.match(rel_path) or g.match(name) for g in self.globs)


def compile_text_rules(
    catalog: CatalogBundle, config: EffectiveConfig, project: ProjectModel
) -> list[CompiledTextRule]:
    out: list[CompiledTextRule] = []
    for rule_id, rule in catalog.text_rules.items():
        on, _ = config.is_rule_enabled(
            rule_id, aliases=rule.aliases, status=rule.status.value, default=rule.default.value
        )
        if not on:
            continue
        try:
            regex = re.compile(rule.pattern)
        except re.error as exc:
            from python_modernize.engine.errors import CatalogError

            raise CatalogError(f"text rule `{rule_id}`: invalid pattern: {exc}") from exc
        out.append(
            CompiledTextRule(
                rule=rule,
                regex=regex,
                globs=tuple(compile_glob(g) for g in rule.files),
                excludes=tuple(compile_glob(g) for g in rule.exclude_files),
                literals=_required_literals(rule.pattern)[0],
                any_literals=_required_literals(rule.pattern)[1],
                fold_case="(?i)" in rule.pattern,
            )
        )
    return out


def _required_literals(pattern: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Cheap prefilter literals for a regex: ``(all_of, any_of)``.

    Literal runs at depth 0 must *all* appear in the text; runs inside groups are
    alternatives of which *at least one* must appear.  Character classes, escapes,
    and quantifiers reset the current run.
    """
    all_of: list[str] = []
    any_of: list[str] = []
    buf: list[str] = []
    depth = 0
    in_class = False
    quantified = False

    def flush() -> None:
        run = "".join(buf)
        if len(run) >= 3 and not quantified:
            (all_of if depth == 0 else any_of).append(run)
        buf.clear()

    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            flush()
            i += 2
            quantified = False
            continue
        if in_class:
            if ch == "]":
                in_class = False
                flush()
            i += 1
            continue
        if ch == "[":
            flush()
            in_class = True
        elif ch in "(?":
            flush()
            if ch == "(":
                depth += 1
        elif ch == ")":
            flush()
            depth = max(0, depth - 1)
        elif ch in "*+{":
            flush()
            quantified = True
        elif ch in "|^$":
            flush()
        elif ch.isascii() and (ch.isalnum() or ch in "-_=./:"):
            buf.clear() if quantified else None
            quantified = False
            buf.append(ch)
        else:
            flush()
        i += 1
    flush()
    return tuple(dict.fromkeys(all_of)), tuple(dict.fromkeys(any_of))


def scan_text_file(
    path: Path,
    rel_path: str,
    package: PackageModel,
    rules: list[CompiledTextRule],
    catalog: CatalogBundle,
    config: EffectiveConfig,
    project: ProjectModel,
) -> Iterable[Finding]:
    if path.name.endswith(HARD_EXCLUDED_SUFFIXES):
        return
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return
        raw = path.read_bytes()
    except OSError:
        return
    if b"\x00" in raw[:8192]:
        return
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return
    if any(marker in text[:4000] for marker in GENERATED_MARKERS):
        return
    axis = project.flavor.primary_axis.name
    basis = package.basis(axis)
    hash_comments = path.suffix in HASH_COMMENT_SUFFIXES or path.name in HASH_COMMENT_NAMES
    lines = text.split("\n")
    from python_modernize.engine.astutil import SourceMap

    smap = SourceMap(text)
    for compiled in rules:
        rule = compiled.rule
        if basis.version < rule.since:
            continue
        haystack = text.lower() if compiled.fold_case else text
        if not all(lit in haystack for lit in compiled.literals):
            continue
        if compiled.any_literals and not any(lit in haystack for lit in compiled.any_literals):
            continue
        for match in compiled.regex.finditer(text):
            start, end = match.span()
            line_no = text.count("\n", 0, start) + 1
            line_text = lines[line_no - 1] if line_no <= len(lines) else ""
            if hash_comments and _inside_hash_comment(
                line_text,
                start - (smap.line_starts[line_no - 1] if line_no <= len(smap.line_starts) else 0),
            ):
                continue
            if end == start:
                continue
            replacement = None
            if rule.replacement is not None:
                replacement = match.expand(rule.replacement)
            notes: list[str] = []
            if rule.check_message:
                notes.append(rule.check_message)
            if not basis.reliable:
                notes.append(
                    f"assumed {project.flavor.display(axis, basis.version)} (unreliable basis: {basis.source_label})"
                )
            check_condition = "; ".join(dict.fromkeys(n for n in notes if n)) or None
            sp, ep = smap.pos_from_offset(start), smap.pos_from_offset(end)
            matched = match.group(0)
            sketch = re.sub(r"\s+", " ", matched)[:80]
            applicable = Applicability.MAYBE.value if replacement is not None else None
            yield Finding(
                rule_id=rule.id,
                aliases=rule.aliases,
                supersedes=(),
                message=rule.summary,
                track="text",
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
                verified_by=None if rule.verified_by is None else rule.verified_by.value,
                check_condition=check_condition,
                keep_when=rule.keep_when,
                behavior=None,
                ruff_lints=(),
                suggested_replacement=replacement,
                edits=((start, end, replacement, "replace") if replacement is not None else ()),
                preserved_holes=(),
                matched_text=matched,
                context_lines=((line_no, line_text.rstrip("\r")),),
                scope_chain="",
                structural_sketch=sketch,
                enclosing_anchor_lines=(sp.line,),
                version_reliable=basis.reliable,
                fingerprint=fingerprint_v1(rule.id, package.name, rel_path, "", sketch, 0),
                specificity=20,
            )


def _inside_hash_comment(line_text: str, col: int) -> bool:
    """True when column ``col`` (0-based) falls inside an unquoted ``#`` comment of the line."""
    in_quote: str | None = None
    for i, ch in enumerate(line_text):
        if in_quote:
            if ch == in_quote:
                in_quote = None
        elif ch in "\"'":
            in_quote = ch
        elif ch == "#" and (i == 0 or line_text[i - 1] in " \t;"):
            return col >= i
    return False
