"""``why <id> <file:line[:col]>``: explain why a rule did (or did not) match at a location.

The tracer runs *only* the requested rule on the requested file with the ``why`` trace
enabled and reports every gate it passed or failed — config, version (per axis), dependency,
parse, root-kind, the detector's own rejection reasons (``ctx.reject``), inline keeps /
``noqa``, and conflict supersession — in the same vocabulary as ``cargo modernize why``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import TYPE_CHECKING

from python_modernize.engine.catalog import Track
from python_modernize.engine.errors import UsageError
from python_modernize.engine.scan import (
    MAX_FILE_BYTES,
    ScanTask,
    decode_source,
    has_generated_marker,
    scan_python_file,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from python_modernize.engine.catalog import CatalogBundle, RuleMeta
    from python_modernize.engine.config import EffectiveConfig
    from python_modernize.engine.discovery import ProjectModel
    from python_modernize.engine.rule import Rule

_LOCATION_RE = re.compile(r"^(?P<path>.+?)(?::(?P<line>\d+))?(?::(?P<col>\d+))?$")


def parse_location(raw: str) -> tuple[str, int | None, int | None]:
    m = _LOCATION_RE.match(raw.strip())
    if m is None or not m.group("path"):
        raise UsageError(f"invalid location `{raw}` (expected `<file>:<line>[:<col>]`)")
    line = int(m.group("line")) if m.group("line") else None
    col = int(m.group("col")) if m.group("col") else None
    if line is not None and line < 1:
        raise UsageError(f"line numbers are 1-based (got {line})")
    return m.group("path"), line, col


def explain_why(
    catalog: CatalogBundle,
    config: EffectiveConfig,
    project: ProjectModel,
    rule_id: str,
    location: str,
    cwd: Path,
    find_rule: Callable[[str], Rule | None],
    out: Callable[[str], None],
) -> str:
    path_raw, line, _col = parse_location(location)
    meta = catalog.lookup(rule_id)
    alias_note = ""
    if (meta is None and rule_id in catalog.pyproject_rules) or (
        meta is None and rule_id in catalog.text_rules
    ):
        return _why_non_ast(catalog, config, project, rule_id, path_raw, line, cwd)
    if meta is None:
        raise UsageError(f"unknown rule `{rule_id}` in active catalog")
    if meta.id != rule_id:
        alias_note = f"note: `{rule_id}` is an alias for `{meta.id}`\n"
    if meta.is_guideline:
        return f"{alias_note}Result: `{meta.id}` is a guideline-only (`C4`) knowledge rule (requires type information / static analysis; no AST scanner detector runs for it). Run `{catalog.flavor.name} explain {meta.id}`.\n"
    if meta.track is Track.TEMPLATE:
        return _why_template(catalog, config, project, meta, path_raw, line, cwd)
    path = _resolve_path(path_raw, cwd, project.root)
    if line is None:
        raise UsageError(f"`why` requires a line number: `{path_raw}:<line>`")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise UsageError(f"failed to read `{path}`: {exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        return (
            f"{alias_note}Result: rejected by file size gate — `{path_raw}` is larger than 2 MiB.\n"
        )
    try:
        text = decode_source(raw)[0]
    except (UnicodeDecodeError, LookupError, SyntaxError, ValueError) as exc:
        return f"{alias_note}Result: rejected by encoding gate — `{path_raw}` is not decodable text ({exc}).\n"
    lines = text.lstrip("\ufeff").split("\n")
    if line > len(lines):
        raise UsageError(f"line {line} is out of range (`{path_raw}` has {len(lines)} lines)")
    source_line = lines[line - 1].rstrip("\r").strip()
    rule = find_rule(meta.id)
    if rule is None:
        return f"{alias_note}Result: rule `{meta.id}` has no detector in this build.\n"
    try:
        pkg = project.package_for(path)
    except Exception as exc:
        raise UsageError(str(exc)) from exc
    rel = _rel(path, project.root)
    header = [
        alias_note.rstrip("\n") if alias_note else None,
        f"Tracing rule `{meta.id}` at {location}",
        f"  line {line}: {source_line}",
        _context_line(catalog, project, pkg, text, path),
    ]
    header = [h for h in header if h is not None]
    results: list[str] = []
    enabled, only_off = config.is_rule_enabled(
        meta.id,
        aliases=meta.aliases,
        status=meta.status.value,
        default=meta.default.value,
        pkg_dir=pkg.pkg_dir,
    )
    if not enabled:
        if only_off:
            results.append(
                f'note: rule has `default = "off"` (pass `--enable {meta.id}` to enable); the trace below shows whether it *would* match'
            )
        elif meta.status.value == "preview":
            results.append(
                'note: rule has `status = "preview"` (pass `--preview` to enable); the trace below shows whether it *would* match'
            )
        else:
            results.append(
                f"note: rule is disabled by `.{catalog.flavor.name}.toml` or `--disable`; the trace below shows whether it *would* match"
            )
    for axis, version in pkg.axis_versions.items():
        required = (
            meta.since
            if axis == project.flavor.primary_axis.name
            else getattr(meta, "py_since", None)
            if axis == "python"
            else None
        )
        if required is not None and version is not None and version < required:
            results.append(
                f"Result: rejected by version gate — rule `{meta.id}` requires {project.flavor.display(axis, required)}, "
                f"but effective {project.flavor.axis_label(axis)} is {version} ({pkg.basis(axis).source_label})"
                + (
                    ""
                    if not meta.annotation
                    else " (annotation rules may still match in lazily evaluated annotation positions)"
                )
            )
    if meta.requires_dependency and not pkg.has_dependency(meta.requires_dependency):
        results.append(
            f"Result: rejected by dependency gate — rule `{meta.id}` requires `{meta.requires_dependency}` in project dependencies."
        )
    if has_generated_marker(text.lstrip("\ufeff")):
        results.append(
            "Result: rejected by generated-file gate — the first 30 lines contain a generated-file marker (`@generated` / `DO NOT EDIT`)."
        )
    try:
        ast.parse(text.lstrip("\ufeff"))
    except SyntaxError as exc:
        results.append(
            f"Result: rejected by parse gate — `{rel}` does not parse under Python {_running()} ({exc.msg}); rerun with the project's interpreter."
        )
        return "\n".join([*header, *results]) + "\n"
    from python_modernize.engine.runner import plan_rules

    # Run every enabled rule (like a real scan) so conflicts with other rules are visible.
    enabled, metas, _probes, _probe_metas = plan_rules(project.flavor, catalog, config, pkg, set())
    if rule not in enabled:
        enabled.append(rule)
    metas.setdefault(meta.id, meta)
    task = ScanTask(
        path=path,
        rel_path=rel,
        package=pkg,
        flavor=project.flavor,
        rules=enabled,
        metas=metas,
        supersedes=catalog.supersedes_closure,
        ignored_lint_codes=frozenset(),
        trace_line=line,
    )
    result = scan_python_file(task)
    ctx = result.context
    if ctx is None:
        results.append("Result: rejected by file gate — the file could not be scanned.")
        return "\n".join([*header, *results]) + "\n"
    matched = [
        f for f in result.findings if f.rule_id == meta.id and f.start_line <= line <= f.end_line
    ]
    {id(f): f for f in result.findings}
    if matched:
        for f in matched:
            tag = f.app_label
            repl = (
                f" -> `{f.suggested_replacement}`"
                if f.suggested_replacement
                else " (diagnostic-only)"
            )
            results.append(
                f"Result: rule `{meta.id}` MATCHED on line {f.start_line}:{f.start_col} [{tag}]{repl}"
            )
            if f.check_condition:
                results.append(f"  check: {f.check_condition}")
            if f.suppressed_by_keep:
                results.append(
                    "  note: suppressed by an inline keep comment on this line or directly above it"
                )
            if f.suppressed_by_noqa:
                results.append(
                    "  note: suppressed by `# noqa` / project Ruff ignores for a `same-fix` Ruff lint"
                )
        return "\n".join([*header, *results]) + "\n"
    trace = ctx.trace
    events = trace.events if trace is not None else []
    rejects = [e for e in events if e.kind == "reject"]
    candidates = [e for e in events if e.kind == "candidate"]
    if result.suppressed_by_conflict:
        # Losers are not in ``findings``; re-scan with only this rule to recover their spans.
        only = ScanTask(
            path=path,
            rel_path=rel,
            package=pkg,
            flavor=project.flavor,
            rules=[rule],
            metas={meta.id: meta},
            supersedes=catalog.supersedes_closure,
            ignored_lint_codes=frozenset(),
            trace_line=line,
        )
        losers = [f for f in scan_python_file(only).findings if f.start_line <= line <= f.end_line]
        for loser in losers:
            winner = next(
                (
                    w
                    for lid, w in result.suppressed_by_conflict.items()
                    if w.start <= loser.start and loser.end <= w.end and w.rule_id != loser.rule_id
                ),
                None,
            )
            if winner is not None:
                results.append(
                    f"Result: rule `{meta.id}` matched on line {loser.start_line}:{loser.start_col}, but was superseded by higher-priority rule "
                    f"`{winner.rule_id}` on an enclosing span ({winner.rel_path}:{winner.start_line}:{winner.start_col}..{winner.end_line}:{winner.end_col}); apply that fix instead"
                )
        if any("superseded by higher-priority rule" in r for r in results):
            return "\n".join([*header, *results]) + "\n"
        if losers:
            results.append(
                f"Result: rule `{meta.id}` MATCHED on line {losers[0].start_line}:{losers[0].start_col} [{losers[0].app_label}]"
            )
    if rejects:
        seen: list[str] = []
        for e in rejects:
            if e.reason not in seen:
                seen.append(e.reason)
        results.append(f"Result: rejected by rule `{meta.id}` — " + "; ".join(seen))
    elif candidates:
        results.append(
            f"Result: rule `{meta.id}` inspected {len(candidates)} candidate node(s) on line {line} and found no matching idiom."
        )
    else:
        roots = ", ".join(sorted({k.__name__ for k in rule.roots})) or "(file-level)"
        tree = ctx.tree.tree
        kinds_on_line = sorted(
            {
                type(n).__name__
                for n in ast.walk(tree)
                if getattr(n, "lineno", None) == line and isinstance(n, rule.roots)
            }
        )
        if kinds_on_line:
            results.append(
                f"Result: rejected by rule `{meta.id}` — line {line} has {kinds_on_line} node(s) of the required kinds [{roots}] but the idiom shape does not match."
            )
        else:
            results.append(
                f"Result: rejected by AST root-kind gate — line {line} contains no node of kind [{roots}]."
            )
    return "\n".join([*header, *results]) + "\n"


def _why_template(catalog, config, project, meta: RuleMeta, path_raw, line, cwd) -> str:
    """Trace a ``track = "template"`` rule over one template file."""
    from python_modernize.engine.scan import _axes_satisfied
    from python_modernize.engine.template import (
        TemplateContext,
        TemplateScanTask,
        lex_template,
        registered_template_rules,
        scan_template_file,
    )

    path = _resolve_path(path_raw, cwd, project.root)
    if line is None:
        raise UsageError(f"`why` requires a line number: `{path_raw}:<line>`")
    try:
        source = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"failed to read `{path}`: {exc}") from exc
    pkg = project.package_for(path)
    rel = _rel(path, project.root)
    rules = [r for r in registered_template_rules(project.flavor.package) if r.id == meta.id]
    header = [
        f"Tracing rule `{meta.id}` at {path_raw}:{line}",
        f"  line {line}: {(source.split(chr(10))[line - 1] if line <= len(source.split(chr(10))) else '').strip()}",
        f"context: file = `{rel}`, "
        + ", ".join(
            f"{project.flavor.display(a, v)}" if v is not None else f"{a} = unknown"
            for a, v in pkg.axis_versions.items()
        )
        + ", template",
    ]
    if not rules:
        return (
            "\n".join(header)
            + f"\nResult: rule `{meta.id}` has no template detector in this build.\n"
        )
    enabled, _only_off = config.is_rule_enabled(
        meta.id,
        aliases=meta.aliases,
        status=meta.status.value,
        default=meta.default.value,
        pkg_dir=pkg.pkg_dir,
    )
    if not enabled:
        return (
            "\n".join(header)
            + f"\nResult: rejected by config gate — rule `{meta.id}` is disabled (`.{project.flavor.name}.toml` / `--disable`).\n"
        )
    ctx = TemplateContext(
        path=path, rel_path=rel, package=pkg, flavor=project.flavor, source=source
    )
    ok, failing = _axes_satisfied(meta, ctx)
    results: list[str] = []
    if not ok:
        results.append(
            f"Result: rejected by version gate — rule `{meta.id}` requires {project.flavor.display(failing or 'python', meta.since if failing == project.flavor.primary_axis.name else meta.py_since)}"
        )
    tokens, _filters = lex_template(source)
    on_line = [t for t in tokens if ctx.line_of(t) == line]
    described = (
        ", ".join((f"`{t.raw}`" if t.kind == "tag" else f"`variable {t.raw}`") for t in on_line[:6])
        or "no template tags or variables"
    )
    task = TemplateScanTask(
        path=path,
        rel_path=rel,
        package=pkg,
        flavor=project.flavor,
        rules=rules,
        metas={meta.id: meta},
        supersedes={},
    )
    hits = [f for f in scan_template_file(task).findings if f.start_line <= line <= f.end_line]
    if hits:
        for f in hits:
            replacement = f" -> `{f.suggested_replacement}`" if f.suggested_replacement else ""
            results.append(
                f"Result: rule `{meta.id}` MATCHED on line {f.start_line}:{f.start_col} [{f.applicability or 'DiagnosticOnly'}]{replacement}"
            )
    else:
        results.append(
            f"Result: rejected by rule `{meta.id}` — line {line} has {described} but the idiom shape does not match."
        )
    return "\n".join(header + results) + "\n"


def _why_non_ast(catalog, config, project, rule_id, path_raw, line, cwd) -> str:
    from python_modernize.engine.manifest_rules import scan_pyproject_file
    from python_modernize.engine.text_rules import compile_text_rules, scan_text_file

    path = _resolve_path(path_raw, cwd, project.root)
    rel = _rel(path, project.root)
    pkg = project.package_for(path)
    findings: list = []
    if rule_id in catalog.pyproject_rules:
        if path.name != "pyproject.toml":
            return f"Result: rejected by track gate — pyproject rule `{rule_id}` only applies to `pyproject.toml` files (found `{path.name}`).\n"
        findings = [
            f
            for f in scan_pyproject_file(path, rel, pkg, catalog, config, project)
            if f.rule_id == rule_id
        ]
    else:
        compiled = [r for r in compile_text_rules(catalog, config, project) if r.rule.id == rule_id]
        if not compiled:
            return f"Result: rejected by config gate — text rule `{rule_id}` is disabled.\n"
        findings = [
            f
            for f in scan_text_file(path, rel, pkg, compiled, catalog, config, project)
            if f.rule_id == rule_id
        ]
    if line is None:
        findings_on = findings
    else:
        findings_on = [f for f in findings if f.start_line <= line <= f.end_line]
    if not findings_on:
        return f"Result: text rule `{rule_id}` found no match{f' on line {line}' if line else ''} in `{rel}`.\n"
    f = findings_on[0]
    return f"Result: rule `{rule_id}` MATCHED on line {f.start_line}:{f.start_col} (`{f.matched_text}`) -> `{f.suggested_replacement}`\n"


def _context_line(catalog, project, pkg, text: str, path: Path) -> str:
    flavor = project.flavor
    versions = ", ".join(flavor.display(axis, v) for axis, v in pkg.axis_versions.items())
    future = "yes" if "from __future__ import annotations" in text else "no"
    return f"  context: file = `{_rel(path, project.root)}`, {versions}, stub = {'yes' if path.suffix == '.pyi' else 'no'}, future-annotations = {future}"


def _resolve_path(raw: str, cwd: Path, root: Path) -> Path:
    candidate = Path(raw)
    for base in (root, cwd):  # project-relative first: `why <id> src/app.py:10`
        if candidate.is_absolute():
            break
        if (base / candidate).exists():
            return (base / candidate).resolve()
    if candidate.exists():
        return candidate.resolve()
    raise UsageError(f"file `{raw}` does not exist (relative to {cwd} or {root})")


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _running() -> str:
    import sys

    return f"{sys.version_info.major}.{sys.version_info.minor}"
