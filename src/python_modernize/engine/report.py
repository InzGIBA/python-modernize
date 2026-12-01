"""Report rendering: ``text`` (default), ``compact``, ``github``, and ``json``.

Formats mirror the ``cargo-modernize`` family so agents and CI pipelines can treat the tools
interchangeably: ``format 1`` header + ``basis:`` lines, per-rule grouping (descending site
count), one-line ``old -> new`` snippets (multiline ``-``/``+`` blocks otherwise), the
single ``summary:`` line with semicolon-separated diagnostics, and a Ruff-shaped JSON Lines
stream extended with a ``modernize`` object and closed by a ``modernize-summary`` record.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from python_modernize.engine.catalog import CatalogBundle
    from python_modernize.engine.runner import ScanReport
    from python_modernize.engine.scan import Finding

FORMAT_HEADER = "format 1"
BUCKET_ORDER = (
    "MachineApplicable",
    "MaybeIncorrect",
    "HasPlaceholders",
    "Unspecified",
    "DiagnosticOnly",
)
COLLAPSE_THRESHOLD = 50
INLINE_SNIPPET_MAX = 120
LIST_CAP = 5


class ReportRenderOptions:
    __slots__ = (
        "is_check_mode",
        "is_narrowed",
        "linter_messages_supplied",
        "linter_name",
        "summary_only",
    )

    def __init__(
        self,
        *,
        summary_only: bool = False,
        is_narrowed: bool = False,
        is_check_mode: bool = False,
        linter_messages_supplied: bool = False,
        linter_name: str = "Ruff",
    ) -> None:
        self.summary_only = summary_only
        self.is_narrowed = is_narrowed
        self.is_check_mode = is_check_mode
        self.linter_messages_supplied = linter_messages_supplied
        self.linter_name = linter_name


def write_text_report(
    report: ScanReport,
    findings: Sequence[Finding],
    opts: ReportRenderOptions,
    write: Callable[[str], None],
) -> None:
    lines: list[str] = [FORMAT_HEADER]
    lines.extend(basis_lines(report))
    for warning in report.warnings:
        lines.append(f"warning: {warning}")
    collapse = opts.summary_only or (
        len(findings) > COLLAPSE_THRESHOLD and not opts.is_narrowed and not opts.is_check_mode
    )
    groups = _group(findings)
    if groups:
        lines.append("")
        if collapse:
            lines.extend(_table(groups))
            if not opts.summary_only and len(findings) > COLLAPSE_THRESHOLD:
                lines.append("")
                lines.append(
                    f"hint: >{COLLAPSE_THRESHOLD} sites matched; narrow with --rule <id>, --since <X.Y>, <path>, "
                    f'-p <pkg>, or --limit <n>, or baseline with --write-keep --reason "..."'
                )
        else:
            blocks = [_rule_block(rule_id, items, opts) for rule_id, items in groups]
            lines.append("\n\n".join(blocks))
    lines.append("")
    lines.append(summary_line(report, opts))
    write("\n".join(lines) + "\n")


def write_compact_report(
    report: ScanReport,
    findings: Sequence[Finding],
    opts: ReportRenderOptions,
    write: Callable[[str], None],
) -> None:
    for warning in report.warnings:
        write(f"warning: {warning}\n")
    if not opts.summary_only:
        for f in findings:
            write(_compact_site(f) + "\n")
    write(summary_line(report, opts) + "\n")


def write_github_report(
    report: ScanReport,
    findings: Sequence[Finding],
    opts: ReportRenderOptions,
    write: Callable[[str], None],
) -> None:
    for warning in report.warnings:
        write(
            f"::warning title={_gh_prop(report.flavor_name + '::' + warning)}::{_gh_data(warning)}\n"
        )
    if opts.summary_only:
        return
    for f in findings:
        base = (
            f"::warning file={_gh_prop(f.rel_path)},line={f.start_line},col={f.start_col},"
            f"endLine={f.end_line},endColumn={f.end_col},title={_gh_prop(f.rule_id)}::"
            f"{_gh_data(_first_line(f.message))} [since {f.since}, {f.app_label}, {f.fingerprint[:8]}]"
        )
        suffix = ""
        repl = f.suggested_replacement
        if repl is not None and repl.strip():
            old_one = collapse_inline(f.matched_text, 80)
            new_one = collapse_inline(repl, 80)
            if old_one:
                suffix = f" (`{_gh_data(old_one)}` -> `{_gh_data(new_one)}`)"
            else:
                suffix = f" (-> `{_gh_data(new_one)}`)"
        write(base + suffix + "\n")


def write_json_report(
    report: ScanReport,
    findings: Sequence[Finding],
    catalog: CatalogBundle,
    opts: ReportRenderOptions,
    write: Callable[[str], None],
) -> None:
    if not opts.summary_only:
        deferred = compute_deferred(findings)
        for f in findings:
            write(
                json.dumps(
                    finding_json(f, catalog, deferred[id(f)]),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                + "\n"
            )
    write(json.dumps(summary_json(report, opts), ensure_ascii=False, separators=(",", ":")) + "\n")


# ----------------------------------------------------------------------------------------
# Shared pieces
# ----------------------------------------------------------------------------------------


def basis_lines(report: ScanReport) -> list[str]:
    out: list[str] = []
    flavor = report.project.flavor
    covers = ", ".join(
        f"{flavor.axis(a).label if flavor.axis(a) else a} {lo}-{hi}"
        for a, (lo, hi) in report.covers.items()
    )
    for group in report.basis_groups:
        packages = ", ".join(group.packages)
        prefix = f"[{packages}]" if len(group.packages) > 1 else packages
        parts = []
        for axis, version in group.versions.items():
            label = flavor.axis(axis).label if flavor.axis(axis) else axis
            if version is None:
                parts.append(f"{label} (unknown)")
                continue
            basis = f"{label} {version} ({group.source_labels.get(axis, 'unknown')})"
            if not group.reliable.get(axis, False):
                basis += ", unreliable"
            parts.append(basis)
        out.append(f"basis: {prefix} {', '.join(parts)}; catalog covers {covers}")
    return out


def summary_line(report: ScanReport, opts: ReportRenderOptions) -> str:
    stats = report.stats
    total = len(report.findings)
    rules = len({f.rule_id for f in report.findings})
    parts = [f"summary: {total} {_plural(total, 'site')} in {rules} {_plural(rules, 'rule')}"]
    if stats.suppressed_by_keep:
        parts.append(
            f"suppressed by keep: {stats.suppressed_by_keep} {_plural(stats.suppressed_by_keep, 'site')}"
        )
    if stats.suppressed_by_noqa:
        parts.append(
            f"suppressed by noqa: {stats.suppressed_by_noqa} {_plural(stats.suppressed_by_noqa, 'site')}"
        )
    if stats.suppressed_by_ruff:
        parts.append(
            f"suppressed by {opts.linter_name}: {stats.suppressed_by_ruff} {_plural(stats.suppressed_by_ruff, 'site')}"
        )
    if stats.off_by_default_rule_sites:
        rules_n = len(stats.off_by_default_rule_sites)
        sites = sum(stats.off_by_default_rule_sites.values())
        itemized = "; ".join(
            f"{rid}: {c}" for rid, c in list(stats.off_by_default_rule_sites.items())[:LIST_CAP]
        )
        more = ", ..." if rules_n > LIST_CAP else ""
        parts.append(
            f"{rules_n} {_plural(rules_n, 'rule')} off by default ({sites} {_plural(sites, 'site')}) [{itemized}{more}; pass --enable <id>]"
        )
    if stats.excluded_subprojects:
        parts.append(
            f"excluded subprojects: {len(stats.excluded_subprojects)} ({', '.join(stats.excluded_subprojects[:LIST_CAP])})"
        )
    if not opts.linter_messages_supplied:
        parts.append(f"{opts.linter_name} messages not supplied")
    if stats.stale_fingerprint_count:
        parts.append(
            f"stale-fingerprint: {stats.stale_fingerprint_count} ({'; '.join(stats.stale_fingerprints[:LIST_CAP])})"
        )
    if stats.unused_keep_count:
        parts.append(
            f"unused keep: {stats.unused_keep_count} ({'; '.join(stats.unused_keeps[:LIST_CAP])})"
        )
    if stats.skipped_generated_files:
        parts.append(
            f"skipped generated: {stats.skipped_generated_files} {_plural(stats.skipped_generated_files, 'file')}"
        )
    if stats.skipped_non_utf8_files:
        parts.append(
            f"skipped non-UTF-8: {stats.skipped_non_utf8_files} {_plural(stats.skipped_non_utf8_files, 'file')}"
        )
    if stats.skipped_large_files:
        parts.append(
            f"skipped >2 MiB: {len(stats.skipped_large_files)} {_plural(len(stats.skipped_large_files), 'file')} ({', '.join(stats.skipped_large_files)})"
        )
    if stats.files_with_parse_errors:
        parts.append(
            f"parsed with errors: {len(stats.files_with_parse_errors)} {_plural(len(stats.files_with_parse_errors), 'file')} ({'; '.join(stats.files_with_parse_errors[:LIST_CAP])})"
        )
    if stats.panicked_locations:
        parts.append(
            f"panics caught (please report): {len(stats.panicked_locations)} [{'; '.join(stats.panicked_locations)}]"
        )
    return "; ".join(parts)


def _group(findings: Sequence[Finding]) -> list[tuple[str, list[Finding]]]:
    by_rule: dict[str, list[Finding]] = {}
    for f in findings:
        by_rule.setdefault(f.rule_id, []).append(f)
    return sorted(by_rule.items(), key=lambda kv: (-len(kv[1]), kv[0]))


def _table(groups: list[tuple[str, list[Finding]]]) -> list[str]:
    id_width = max(10, min(40, max(len(rid) for rid, _ in groups)))
    rows = []
    for rule_id, items in groups:
        fixable = sum(1 for f in items if f.applicability == "MachineApplicable")
        sites = f"{len(items)} {_plural(len(items), 'site')}"
        fixable_text = f"{fixable} fixable"
        rows.append(
            f"{rule_id:<{id_width}}  since {items[0].since:<5}  {sites:<10}  "
            f"{fixable_text:<11}  {_first_line(items[0].message)}"
        )
    return rows


def _rule_block(rule_id: str, items: list[Finding], opts: ReportRenderOptions) -> str:
    first = items[0]
    lines = [
        f"{rule_id}  since {first.since}  {len(items)} {_plural(len(items), 'site')}",
        f"  {_first_line(first.message)}",
    ]
    if first.keep_when:
        lines.append(f"  keep when: {_first_line(first.keep_when)}")
    header_checks = _shared_header_checks(items)
    if header_checks:
        verb = "build" if any(f.verified_by == "build" for f in items) else "reading"
        lines.append(f"  check by {verb}: {'; '.join(header_checks)}")
    buckets: dict[str, list[Finding]] = {}
    for f in items:
        buckets.setdefault(f.app_label, []).append(f)
    loc_width = 12
    for name in BUCKET_ORDER:
        bucket = buckets.get(name)
        if not bucket:
            continue
        lines.append(f"  {name}")
        loc_width = max(
            12, min(48, max(len(f.rel_path) + 1 + len(str(f.start_line)) for f in bucket))
        )
        for f in bucket:
            lines.extend(_site_lines(f, loc_width, header_checks))
    return "\n".join(lines)


def _shared_header_checks(items: list[Finding]) -> list[str]:
    if any(f.applicability == "MachineApplicable" for f in items):
        return []
    shared: list[str] | None = None
    for f in items:
        clauses = [c.strip() for c in (f.check_condition or "").split("; ") if c.strip()]
        dedup = list(dict.fromkeys(clauses))
        shared = dedup if shared is None else [c for c in shared if c in dedup]
    return shared or []


def _site_lines(f: Finding, loc_width: int, header_checks: list[str]) -> list[str]:
    fp8 = f.fingerprint[:8]
    loc = f"{f.rel_path}:{f.start_line}"
    pad = " " * max(0, loc_width - len(loc))
    old = f.matched_text.rstrip("\r\n")
    base_indent = _leading_spaces(f.context_lines[0][1]) if f.context_lines else 0
    repl = f.suggested_replacement
    out: list[str] = []
    if repl == "":
        out.append(f"  {fp8}  {loc}{pad}  {old.strip()}  ->  (remove)")
    elif repl is not None:
        repl_t = repl.rstrip("\r\n")
        single = (
            "\n" not in old and "\n" not in repl_t and len(old) + len(repl_t) <= INLINE_SNIPPET_MAX
        )
        if single:
            out.append(f"  {fp8}  {loc}{pad}  {old.strip()}  ->  {repl_t.strip()}")
        else:
            out.append(f"  {fp8}  {loc}")
            for line in _dedent(old.split("\n"), base_indent):
                out.append(f"    - {line}")
            for line in _dedent(repl_t.split("\n"), base_indent):
                out.append(f"    + {line}")
    else:
        if "\n" not in old and len(old) <= INLINE_SNIPPET_MAX:
            out.append(f"  {fp8}  {loc}{pad}  {old.strip()}")
        else:
            out.append(f"  {fp8}  {loc}")
            for line in _dedent(old.split("\n"), base_indent):
                out.append(f"    | {line}")
    if f.app_label != "MachineApplicable":
        extra = [
            c
            for c in (f.check_condition or "").split("; ")
            if c.strip() and c.strip() not in header_checks
        ]
        if extra:
            out.append(f"    note: {'; '.join(dict.fromkeys(c.strip() for c in extra))}")
    return out


def _compact_site(f: Finding) -> str:
    tag = f"[since {f.since}, {f.app_label}, {f.fingerprint[:8]}]"
    head = f"{f.rel_path}:{f.start_line}:{f.start_col}: {f.rule_id} {tag}"
    repl = f.suggested_replacement
    if repl == "":
        return f"{head} {collapse_inline(f.matched_text, INLINE_SNIPPET_MAX)} -> (remove)"
    if repl is not None and repl.strip():
        return f"{head} {collapse_inline(f.matched_text, INLINE_SNIPPET_MAX)} -> {collapse_inline(repl, INLINE_SNIPPET_MAX)}"
    old_one = collapse_inline(f.matched_text, INLINE_SNIPPET_MAX)
    return f"{head} {old_one or _first_line(f.message)}"


def collapse_inline(raw: str, width: int) -> str:
    joined = ""
    for line in (stripped.strip() for stripped in raw.splitlines()):
        if not line:
            continue
        if (
            joined
            and not joined.endswith(("(", "[", ".", "::"))
            and not line.startswith((")", "]", ",", ";", "."))
        ):
            joined += " "
        joined += line
    if len(joined) > width:
        return joined[: width - 3] + "..."
    return joined


def _dedent(lines: list[str], base_indent: int) -> list[str]:
    if not lines:
        return []
    cont = [
        len(continuation) - len(continuation.lstrip(" "))
        for continuation in lines[1:]
        if continuation.strip()
    ]
    strip = min([base_indent, *cont]) if cont else 0
    out = [lines[0]]
    for line in lines[1:]:
        out.append(line[strip:] if line.strip() else "")
    return out


def _leading_spaces(text: str) -> int:
    return len(text) - len(text.lstrip(" "))


def _first_line(text: str | None) -> str:
    return (text or "").strip().split("\n", 1)[0].strip()


def _plural(n: int, word: str) -> str:
    if n == 1:
        return word
    return word + ("es" if word.endswith(("s", "x", "z", "ch", "sh")) else "s")


def _gh_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_prop(text: str) -> str:
    return _gh_data(text).replace(":", "%3A").replace(",", "%2C")


# ----------------------------------------------------------------------------------------
# JSON
# ----------------------------------------------------------------------------------------


def compute_deferred(findings: Sequence[Finding]) -> dict[int, bool]:
    """Mark findings whose edits overlap an already-emitted fix (rustfix-style deferral)."""
    order = sorted(
        findings,
        key=lambda f: (f.rel_path, f.applicability_rank, f.end - f.start, f.start, f.rule_id),
    )
    accepted: dict[str, list[tuple[int, int]]] = {}
    deferred: dict[int, bool] = {}
    for f in order:
        ranges = [(e[0], e[1]) for e in f.edits]
        if any(_ov(r, a) for r in ranges for a in accepted.get(f.rel_path, [])):
            deferred[id(f)] = True
            continue
        deferred[id(f)] = False
        accepted.setdefault(f.rel_path, []).extend(ranges)
    return deferred


def _ov(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def finding_json(f: Finding, catalog: CatalogBundle, deferred: bool) -> dict[str, Any]:
    meta = catalog.lookup(f.rule_id)
    fix = None
    if f.edits and not deferred:
        positions = f.edit_positions or ()
        fix = {
            "applicability": {"MachineApplicable": "safe", "MaybeIncorrect": "unsafe"}.get(
                f.applicability or "", "display_only"
            ),
            "edits": [
                {
                    "content": content,
                    "location": {"row": pos[0], "column": pos[1]}
                    if pos
                    else _offset_to_rowcol(f, start),
                    "end_location": {"row": pos[2], "column": pos[3]}
                    if pos
                    else _offset_to_rowcol(f, end),
                    **({"label": label} if label else {}),
                }
                for (start, end, content, label), pos in zip(
                    f.edits, positions or [None] * len(f.edits), strict=False
                )
            ],
            "message": "replace with the modernized form",
        }
    spans = [_span_json(f)]
    children: list[dict[str, Any]] = []
    if f.suggested_replacement is not None and not deferred:
        child_span = dict(spans[0])
        child_span["suggested_replacement"] = f.suggested_replacement
        child_span["suggestion_applicability"] = f.applicability or "MaybeIncorrect"
        children.append(
            {
                "level": "help",
                "message": "replace with the modernized form",
                "code": None,
                "spans": [child_span],
                "children": [],
                "rendered": None,
            }
        )
    if f.keep_when:
        children.append(
            {
                "level": "note",
                "message": f"keep when: {f.keep_when}",
                "code": None,
                "spans": [],
                "children": [],
                "rendered": None,
            }
        )
    if f.check_condition:
        children.append(
            {
                "level": "note",
                "message": f"check: {f.check_condition}",
                "code": None,
                "spans": [],
                "children": [],
                "rendered": None,
            }
        )
    obj: dict[str, Any] = {
        "code": f"{_code_prefix(catalog)}::{f.rule_id}",
        "message": f.message,
        "filename": f.rel_path,
        "location": {"row": f.start_line, "column": f.start_col},
        "end_location": {"row": f.end_line, "column": f.end_col},
        "fix": fix,
        "url": (catalog.flavor.docs_url.rstrip("/") + f"/blob/main/docs/rules/{f.rule_id}.md")
        if catalog.flavor.docs_url
        else None,
        "modernize": {
            "tool": catalog.flavor.name,
            "rule_id": f.rule_id,
            "aliases": list(f.aliases),
            "track": f.track,
            "since": str(f.since),
            "requires": list(f.requires),
            "class": (meta.cls.label if meta else None),
            "impact": (meta.impact.value if meta else None),
            "confidence": f.confidence,
            "applicability": f.applicability,
            "verified_by": f.verified_by,
            "check_condition": f.check_condition,
            "keep_when": f.keep_when,
            "behavior": f.behavior,
            "semver": f.semver,
            "semver_position": f.semver_position,
            "under_test": f.under_test,
            "version_reliable": f.version_reliable,
            "scope_chain": f.scope_chain,
            "fingerprint": f.fingerprint,
            "rustfix_deferred": True if deferred else None,
        },
        # cargo_metadata-compatible view for tools that already consume `compiler-message` JSON.
        "reason": "compiler-message",
        "message_code": {"code": f"{_code_prefix(catalog)}::{f.rule_id}", "explanation": None},
        "level": "warning",
        "spans": spans,
        "children": children,
        "rendered": f"{f.rel_path}:{f.start_line}:{f.start_col}: warning[{_code_prefix(catalog)}::{f.rule_id}]: {_first_line(f.message)}",
    }
    if not deferred:
        obj["modernize"].pop("rustfix_deferred")
    return obj


def _code_prefix(catalog: CatalogBundle) -> str:
    return catalog.flavor.code_prefix


def _span_json(f: Finding) -> dict[str, Any]:
    text = []
    for line_no, line_text in f.context_lines:
        length = len(line_text)
        hl_start = max(1, min(f.start_col, length + 1)) if line_no == f.start_line else 1
        hl_end = (
            max(hl_start, min(f.end_col, length + 1))
            if line_no == f.end_line
            else max(length + 1, hl_start)
        )
        text.append({"text": line_text, "highlight_start": hl_start, "highlight_end": hl_end})
    return {
        "file_name": f.rel_path,
        "byte_start": f.start,
        "byte_end": f.end,
        "line_start": f.start_line,
        "line_end": f.end_line,
        "column_start": f.start_col,
        "column_end": f.end_col,
        "is_primary": True,
        "text": text,
        "label": None,
        "suggested_replacement": None,
        "suggestion_applicability": None,
        "expansion": None,
    }


def _offset_to_rowcol(f: Finding, offset: int) -> dict[str, int]:
    """Best-effort row/col for an edit offset (exact for the common single-line finding case)."""
    if offset <= f.start or not f.context_lines:
        return {"row": f.start_line, "column": f.start_col}
    delta = offset - f.start
    lines = f.context_lines
    line_idx = 0
    col = f.start_col
    remaining = delta
    while line_idx < len(lines) - 1 and remaining >= (len(lines[line_idx][1]) - col + 1):
        remaining -= len(lines[line_idx][1]) - col + 1
        line_idx += 1
        col = 1
    return {"row": lines[line_idx][0], "column": col + remaining}


def summary_json(report: ScanReport, opts: ReportRenderOptions) -> dict[str, Any]:
    stats = report.stats
    return {
        "reason": "modernize-summary",
        "tool": report.flavor_name,
        "format_version": 1,
        "covers": {axis: [str(lo), str(hi)] for axis, (lo, hi) in report.covers.items()},
        "basis": [
            {
                "packages": g.packages,
                "versions": {a: (None if v is None else str(v)) for a, v in g.versions.items()},
                "reliable": g.reliable,
                "sources": g.source_labels,
            }
            for g in report.basis_groups
        ],
        "warnings": report.warnings,
        "sites_reported": len(report.findings),
        "rules_matched": len({f.rule_id for f in report.findings}),
        "linter_messages_supplied": opts.linter_messages_supplied,
        "stats": {
            "py_files_scanned": stats.py_files_scanned,
            "template_files_scanned": stats.template_files_scanned,
            "pyproject_files_scanned": stats.pyproject_files_scanned,
            "text_files_scanned": stats.text_files_scanned,
            "skipped_generated_files": stats.skipped_generated_files,
            "skipped_non_utf8_files": stats.skipped_non_utf8_files,
            "skipped_binary_files": stats.skipped_binary_files,
            "skipped_large_files": stats.skipped_large_files,
            "files_with_parse_errors": stats.files_with_parse_errors,
            "panicked_locations": stats.panicked_locations,
            "off_by_default_rule_sites": stats.off_by_default_rule_sites,
            "suppressed_by_keep": stats.suppressed_by_keep,
            "suppressed_by_noqa": stats.suppressed_by_noqa,
            "suppressed_by_ruff": stats.suppressed_by_ruff,
            "unused_keep_count": stats.unused_keep_count,
            "unused_keeps": stats.unused_keeps,
            "stale_fingerprint_count": stats.stale_fingerprint_count,
            "stale_fingerprints": stats.stale_fingerprints,
            "excluded_subprojects": stats.excluded_subprojects,
        },
    }
