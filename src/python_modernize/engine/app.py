"""Flavor-agnostic command-line application shared by every ``*-modernize`` tool.

Exit codes follow the family contract: ``0`` success (including a scan that reports
findings), ``1`` only for ``--check`` with unsuppressed findings, ``2`` for CLI / config /
catalog / VCS / runtime errors (printed as ``error: ...`` on stderr, never a traceback).
Default invocations are strictly read-only: only ``--fix`` and ``--write-keep`` write, and
``--fix`` refuses to touch a dirty Git working tree unless told to.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from python_modernize.engine.catalog import RuleClass, RuleImpact, load_catalog
from python_modernize.engine.config import load_config, write_keep_entries
from python_modernize.engine.discovery import DiscoveryOptions, ProjectModel
from python_modernize.engine.errors import ModernizeError, UsageError
from python_modernize.engine.explain import explain_rules
from python_modernize.engine.filters import (
    PostScanOptions,
    apply_post_scan_filters,
    parse_ruff_messages,
)
from python_modernize.engine.fix import FixOptions, run_fix_mode
from python_modernize.engine.guidelines import (
    GuidelinesFilter,
    list_guidelines,
    render_compact,
    render_json,
    render_text,
)
from python_modernize.engine.report import (
    ReportRenderOptions,
    write_compact_report,
    write_github_report,
    write_json_report,
    write_text_report,
)
from python_modernize.engine.rule import registered_rules
from python_modernize.engine.runner import ScanScope, scan_project
from python_modernize.engine.scan import scan_python_file
from python_modernize.engine.vcs import DiffSpec, resolve_diff
from python_modernize.engine.why import explain_why

if TYPE_CHECKING:
    from python_modernize.engine.config import EffectiveConfig
    from python_modernize.engine.flavor import ToolFlavor
    from python_modernize.engine.version import Version

FORMATS = ("text", "compact", "github", "json")


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        # argparse exits with 2 by default; keep the family's `error:` prefix.
        self.exit(2, f"{self.prog}: error: {message}\n")


def build_parser(flavor: ToolFlavor) -> Parser:
    """Parser for the scan mode (no subcommands)."""
    return _scan_parser(flavor)


def build_subparsers(flavor: ToolFlavor) -> dict[str, Parser]:
    primary = flavor.primary_axis
    guidelines = Parser(
        prog=f"{flavor.name} guidelines",
        description=f"Browse version-filtered {flavor.subject} modernization guidelines",
    )
    gsub = guidelines.add_subparsers(dest="guidelines_command", required=True)
    gl = gsub.add_parser(
        "list", help="Print a compact, version-filtered index of guidelines (100%% C1 + C3 + C4)"
    )
    gl.add_argument(
        f"--{primary.name}",
        dest="msrv",
        metavar="X.Y",
        help=f"Maximum {primary.label} version to include (defaults to the detected project floor)",
    )
    if primary.name != "python":
        gl.add_argument(
            "--python", dest="python_max", metavar="X.Y", help="Maximum Python version to include"
        )
    gl.add_argument("--msrv", dest="msrv", metavar="X.Y", help=argparse.SUPPRESS)
    gl.add_argument(
        "--since", metavar="X.Y", help=f"Minimum {primary.label} version to include (inclusive)"
    )
    gl.add_argument("--impact", choices=[i.value for i in RuleImpact], help="Filter by impact")
    gl.add_argument(
        "--class", dest="cls", choices=[c.value for c in RuleClass], help="Filter by class"
    )
    gl.add_argument("--format", choices=("text", "compact", "json"), default="text")
    gl.add_argument("--manifest-path", metavar="PATH", help=argparse.SUPPRESS)
    gl.add_argument(
        "-p",
        "--package",
        action="append",
        default=[],
        metavar="SPEC",
        help="Narrow auto-detection to specific packages",
    )
    for axis in flavor.axes:
        gl.add_argument(
            axis.flag, dest=f"assume_{axis.name}", metavar="X.Y", help=argparse.SUPPRESS
        )

    ex = Parser(
        prog=f"{flavor.name} explain",
        description="Print rule description, minimum versions, examples, behavior, SemVer, and API docs",
    )
    ex.add_argument("ids", nargs="+", metavar="ID", help="One or more rule IDs or aliases")

    wy = Parser(
        prog=f"{flavor.name} why",
        description="Explain why a rule did not match (or how it matched) at <file:line[:col]>",
    )
    wy.add_argument("id", metavar="ID")
    wy.add_argument("location", metavar="FILE:LINE")
    wy.add_argument("--manifest-path", metavar="PATH", help=argparse.SUPPRESS)
    for axis in flavor.axes:
        wy.add_argument(
            axis.flag, dest=f"assume_{axis.name}", metavar="X.Y", help=argparse.SUPPRESS
        )
    return {"guidelines": guidelines, "explain": ex, "why": wy}


def _scan_parser(flavor: ToolFlavor) -> Parser:
    p = Parser(
        prog=flavor.name,
        description=f"Scan a Python project and query version-filtered {flavor.subject} modernization guidelines",
    )
    p.add_argument(
        "paths",
        nargs="*",
        default=[],
        metavar="PATH",
        help="Narrow the scan to specific files or directories",
    )
    p.add_argument(
        "-p",
        "--package",
        action="append",
        default=[],
        metavar="SPEC",
        help="Narrow the scan to specific packages (repeatable)",
    )
    p.add_argument(
        "--manifest-path",
        metavar="PATH",
        help="Path to pyproject.toml (or its directory) to start discovery from",
    )
    p.add_argument(
        "--format",
        dest="format",
        choices=FORMATS,
        default="text",
        help="Output format (default: text)",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="Exit with 1 if any unsuppressed findings are reported (0 clean, 2 error)",
    )
    p.add_argument(
        "--summary",
        action="store_true",
        help="Print only the header, per-rule counts table, and summary footer",
    )
    p.add_argument(
        "--since",
        metavar="X.Y",
        help=f"Report only modernizations unlocked in {flavor.primary_axis.label} <X.Y> or later",
    )
    p.add_argument(
        "--rule",
        action="append",
        default=[],
        metavar="ID",
        help="Run and report only specific rule IDs or aliases (repeatable or comma-separated)",
    )
    p.add_argument(
        "--enable",
        action="append",
        default=[],
        metavar="ID",
        help='Enable `default = "off"` or disabled rules (repeatable or comma-separated)',
    )
    p.add_argument(
        "--disable",
        action="append",
        default=[],
        metavar="ID",
        help="Disable specific rule IDs (repeatable or comma-separated)",
    )
    p.add_argument("--preview", action="store_true", help='Include `status = "preview"` rules')
    p.add_argument(
        "--diff",
        nargs="?",
        const="",
        default=None,
        metavar="REV",
        help="Narrow the scan to changed lines (bare: working tree; REV: merge-base; `-`: stdin patch)",
    )
    p.add_argument(
        "--ruff-messages",
        metavar="PATH",
        help="Path to `ruff check --output-format json` output (or `-` for stdin) for Ruff deduplication",
    )
    p.add_argument("--limit", type=int, metavar="N", help="Cap the number of reported findings")
    p.add_argument(
        "--jobs",
        type=int,
        metavar="N",
        help="Worker processes for large scans (0 = auto, 1 = serial)",
    )
    p.add_argument(
        "--write-keep",
        action="store_true",
        help=f"Idempotently write active unsuppressed findings into `{flavor.config_file}` (`[[keep-entry]]`) using `--reason`",
    )
    p.add_argument(
        "--reason",
        metavar="TEXT",
        help="Justification recorded for each baseline suppression added by `--write-keep`",
    )
    p.add_argument(
        "--fix",
        action="store_true",
        help="Apply non-overlapping `MachineApplicable` edits in place (opt-in; default invocation is read-only)",
    )
    p.add_argument(
        "--allow-maybe-incorrect",
        action="store_true",
        help="With `--fix`, also apply `MaybeIncorrect` edits (review the diff and run tests, or pair with `--verify`)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="With `--fix`, compute and report planned edits without modifying files",
    )
    p.add_argument(
        "--allow-dirty",
        action="store_true",
        help="With `--fix`, allow modifying files even when the Git working tree has uncommitted changes",
    )
    p.add_argument(
        "--verify",
        action="store_true",
        help="With `--fix`, verify after editing (syntax check by default) and roll back all changes on failure",
    )
    p.add_argument(
        "--verify-cmd",
        metavar="CMD",
        help='Verification command for `--verify` (e.g. `"pytest -q"`), run from the project root; implies `--verify`',
    )
    for axis in flavor.axes:
        p.add_argument(
            axis.flag,
            dest=f"assume_{axis.name}",
            metavar="X.Y",
            help=f"Override the assumed {axis.label} version for all packages",
        )
    p.add_argument(
        "--no-respect-noqa",
        action="store_true",
        help="Do not honor Ruff `# noqa` / `[tool.ruff.lint] ignore` for `same-fix` mappings",
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {flavor.runtime_version()}",
        help="Print the version and exit",
    )
    return p


def run_cli(
    flavor: ToolFlavor, argv: Sequence[str] | None = None, *, stdin=None, stdout=None
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    out = stdout or sys.stdout
    try:
        return _dispatch(flavor, argv, stdin or sys.stdin, out)
    except SystemExit as exc:  # argparse `--version` / `--help` / usage errors
        return int(exc.code or 0) if isinstance(exc.code, int) or exc.code is None else 2
    except ModernizeError as exc:
        sys.stderr.write(f"error: {exc.render()}\n")
        return 2
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 2


def _dispatch(flavor: ToolFlavor, argv: list[str], stdin, out) -> int:
    if True:
        split = _split_subcommand(argv, flavor)
        if split is not None:
            _leading, name, rest = split
            sub = build_subparsers(flavor)
            if name == "guidelines" and (not rest or rest[0] != "list"):
                sub["guidelines"].error("the guidelines command requires `list`")
            args = sub[name].parse_args(rest)
            args.command = name
            args.guidelines_command = "list" if name == "guidelines" else None
            for axis in flavor.axes:
                setattr(args, f"assume_{axis.name}", getattr(args, f"assume_{axis.name}", None))
            return _run(flavor, args, stdin or sys.stdin, out)
        parser = build_parser(flavor)
        args = parser.parse_args(argv)
        args.command = None
        return _run(flavor, args, stdin, out)


def _run(flavor: ToolFlavor, args, stdin, out) -> int:
    tool = flavor.name
    assume: dict[str, Version] = {}
    for axis in flavor.axes:
        raw = getattr(args, f"assume_{axis.name}", None)
        if raw:
            from python_modernize.engine.version import Version

            version = Version.try_parse(raw)
            if version is None:
                raise UsageError(f"invalid {axis.label} version `{raw}` (expected `X.Y`)")
            assume[axis.name] = version

    # ---- subcommands -------------------------------------------------------------------
    if args.command == "guidelines":
        return _guidelines(flavor, args, out)
    if args.command == "explain":
        catalog = load_catalog(flavor)
        out.write(explain_rules(catalog, args.ids))
        return 0
    if args.command == "why":
        catalog = load_catalog(flavor)
        importlib.import_module(flavor.rules_path)
        cwd = Path.cwd()
        disc = DiscoveryOptions(
            manifest_path=Path(args.manifest_path) if args.manifest_path else None,
            cwd=cwd,
            assume_versions=assume,
        )
        project = ProjectModel.discover(flavor, disc)
        config = _config(flavor, project, args)
        rules = {r.id: r for r in registered_rules(flavor.package)}
        out.write(
            explain_why(catalog, config, project, args.id, args.location, cwd, rules.get, out.write)
        )
        return 0

    # ---- validation --------------------------------------------------------------------
    if args.write_keep and not (args.reason or "").strip():
        raise UsageError(
            "`--write-keep` requires `--reason <TEXT>` explaining why baseline findings are kept"
        )
    if not args.write_keep and args.reason is not None:
        raise UsageError("`--reason` can only be used together with `--write-keep`")
    if args.write_keep and args.check:
        raise UsageError("`--write-keep` cannot be combined with `--check`")
    if not args.fix and (
        args.allow_maybe_incorrect
        or args.dry_run
        or args.allow_dirty
        or args.verify
        or args.verify_cmd
    ):
        raise UsageError(
            "`--allow-maybe-incorrect`, `--dry-run`, `--allow-dirty`, `--verify`, and `--verify-cmd` require `--fix`"
        )
    if args.fix and (args.check or args.write_keep):
        raise UsageError("`--fix` cannot be combined with `--check` or `--write-keep`")
    if args.dry_run and args.verify:
        raise UsageError("`--verify` cannot be combined with `--dry-run`")
    diff_uses_stdin = args.diff == "-"
    ruff_uses_stdin = args.ruff_messages == "-"
    if diff_uses_stdin and ruff_uses_stdin:
        raise UsageError(
            "`--diff -` and `--ruff-messages -` cannot both read from stdin at the same time"
        )
    if args.limit is not None and args.limit < 0:
        raise UsageError("`--limit` must be non-negative")
    only_rules = _split(args.rule)
    enable = _split(args.enable)
    disable = _split(args.disable)

    # ---- discovery ---------------------------------------------------------------------
    cwd = Path.cwd()
    discovery_paths = [Path(p) for p in args.paths]
    if not discovery_paths and args.diff and args.diff not in ("", "-"):
        cand = Path(args.diff)
        if cand.exists() or (cwd / cand).exists():
            discovery_paths.append(cand)
    disc = DiscoveryOptions(
        manifest_path=Path(args.manifest_path) if args.manifest_path else None,
        cwd=cwd,
        explicit_target_paths=discovery_paths,
        assume_versions=assume,
    )
    project = ProjectModel.discover(flavor, disc)
    for spec in args.package:
        if project.find_package(spec) is None:
            available = ", ".join(p.name for p in project.packages)
            raise UsageError(f"package `{spec}` not found in project (available: {available})")
    catalog = load_catalog(flavor)
    if only_rules:
        for req in only_rules:
            if not catalog.has_rule(req):
                raise UsageError(f"unknown rule `{req}` in active catalog")
    config = _config(flavor, project, args, enable=enable, disable=disable, only_rules=only_rules)

    # ---- diff / ruff inputs ------------------------------------------------------------
    ruff_index = parse_ruff_messages(
        args.ruff_messages, stdin.read() if ruff_uses_stdin else None, project.root, cwd
    )
    resolved_paths: list[Path] = []
    for raw in args.paths:
        resolved_paths.append(_resolve_scope_path(Path(raw), cwd, project.root))
    resolved_diff = None
    if args.diff is not None:
        spec = (
            DiffSpec.working_tree()
            if args.diff == ""
            else (DiffSpec.stdin(stdin.read()) if args.diff == "-" else DiffSpec.at(args.diff))
        )
        try:
            resolved_diff = resolve_diff(project.root, spec)
        except ModernizeError as vcs_err:
            if not args.paths and args.diff not in ("", "-"):
                try:
                    disambiguated = _resolve_scope_path(Path(args.diff), cwd, project.root)
                except UsageError:
                    raise vcs_err from None
                resolved_paths.append(disambiguated)
                resolved_diff = resolve_diff(project.root, DiffSpec.working_tree())
            else:
                raise
    if resolved_diff is not None:
        paths, _ = resolved_diff.build_scan_scope(resolved_paths)
        scope = ScanScope(set(args.package), paths, True)
    else:
        # Positional paths are roots (directories or files) to scan, not an exhaustive file list.
        scope = ScanScope(set(args.package), resolved_paths, False)

    # ---- scan --------------------------------------------------------------------------
    report = scan_project(
        project, catalog, config, scope, rule_only=set(only_rules) or None, jobs=args.jobs
    )
    apply_post_scan_filters(
        report,
        catalog,
        config,
        project,
        PostScanOptions(
            since_min=_since(args.since),
            diff=resolved_diff,
            ruff_index=None if args.no_respect_noqa else ruff_index,
            narrowed=_is_narrowed(args),
        ),
    )
    report.warnings[0:0] = config.warnings
    displayed = report.findings if args.limit is None else report.findings[: args.limit]

    render_opts = ReportRenderOptions(
        summary_only=args.summary,
        is_narrowed=_is_narrowed(args),
        is_check_mode=args.check,
        linter_messages_supplied=ruff_index is not None,
    )

    if args.write_keep:
        reason = (args.reason or "").strip()
        entries = [
            {"path": f.rel_path, "rule": f.rule_id, "fingerprint": f.fingerprint, "reason": reason}
            for f in displayed
        ]
        config_path = project.root / flavor.config_file
        added = write_keep_entries(config_path, entries, tool)
        out.write(
            f"wrote {added} new keep {'entry' if added == 1 else 'entries'} ({len(entries)} matched) to {config_path}\n"
        )
        return 0

    if args.fix:
        verify_cmd = tuple(_shlex(args.verify_cmd)) if args.verify_cmd else None
        run_fix_mode(
            project_root=project.root,
            vcs_root=project.vcs_root,
            findings=displayed,
            opts=FixOptions(
                allow_maybe_incorrect=args.allow_maybe_incorrect,
                dry_run=args.dry_run,
                allow_dirty=args.allow_dirty,
                verify=args.verify or verify_cmd is not None,  # `--verify-cmd` implies `--verify`
                verify_cmd=verify_cmd,
                has_limit=args.limit is not None,
                has_diff=resolved_diff is not None,
                narrowed=_is_narrowed(args),
            ),
            rescan=lambda deferred: _rescan(
                project, catalog, config, deferred, scope, set(only_rules) or None, args.jobs
            ),
            out=lambda line: out.write(line + "\n"),
        )
        return 0

    if args.format == "text":
        write_text_report(report, displayed, render_opts, out.write)
    elif args.format == "compact":
        write_compact_report(report, displayed, render_opts, out.write)
    elif args.format == "github":
        write_github_report(report, displayed, render_opts, out.write)
    else:
        write_json_report(report, displayed, catalog, render_opts, out.write)
    out.flush()
    return 1 if (args.check and report.findings) else 0


_VALUE_OPTIONS = (
    "-p",
    "--package",
    "--manifest-path",
    "--python",
    "--msrv",
    "--since",
    "--impact",
    "--class",
    "--format",
    "--limit",
    "--jobs",
)


def _split_subcommand(
    argv: list[str], flavor: ToolFlavor
) -> tuple[list[str], str, list[str]] | None:
    """Locate ``guidelines`` / ``explain`` / ``why`` after any leading global options."""
    value_options = {*_VALUE_OPTIONS, *(axis.flag for axis in flavor.axes)}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("guidelines", "explain", "why"):
            return argv[:index], token, argv[index + 1 :]
        if token in value_options:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return None  # a positional PATH: scan mode
    return None


def _rescan(project, catalog, config, deferred, scope, rule_only, jobs):
    {p.resolve() for p in deferred}
    findings = []
    for path in deferred:
        try:
            pkg = project.package_for(path)
        except ModernizeError:
            continue
        from python_modernize.engine.runner import plan_rules
        from python_modernize.engine.scan import ScanTask

        enabled, metas, _probes, _probe_metas = plan_rules(
            project.flavor, catalog, config, pkg, rule_only or set()
        )
        if not enabled:
            continue
        task = ScanTask(
            path=path,
            rel_path=path.resolve().relative_to(project.root.resolve()).as_posix(),
            package=pkg,
            flavor=project.flavor,
            rules=enabled,
            metas=metas,
            supersedes=catalog.supersedes_closure,
            ignored_lint_codes=frozenset(),
        )
        findings.extend(scan_python_file(task).findings)
    return findings


def _guidelines(flavor: ToolFlavor, args, out) -> int:
    from python_modernize.engine.version import Version

    catalog = load_catalog(flavor)
    msrv = Version.try_parse(args.msrv) if args.msrv else None
    python_max = Version.try_parse(args.python_max) if getattr(args, "python_max", None) else None
    since = Version.try_parse(args.since) if args.since else None
    if args.msrv and msrv is None:
        raise UsageError(f"invalid version `{args.msrv}`")
    if since is None and args.since:
        raise UsageError(f"invalid version `{args.since}`")
    cwd = Path.cwd()
    disc = DiscoveryOptions(
        manifest_path=Path(args.manifest_path) if args.manifest_path else None,
        cwd=cwd,
        assume_versions={
            a.name: Version.parse(getattr(args, f"assume_{a.name}"))
            for a in flavor.axes
            if getattr(args, f"assume_{a.name}", None)
        },
    )
    if msrv is None or python_max is None:
        project = ProjectModel.discover(flavor, disc)
        selected = [p for p in project.packages if not args.package or p.name in args.package]
        if not selected:
            selected = list(project.packages)
        py_max = None
        primary_max = None
        for pkg in selected:
            py_max = pkg.python.version if py_max is None or pkg.python.version > py_max else py_max
            v = pkg.axis_versions.get(flavor.primary_axis.name)
            if v is not None and (primary_max is None or v > primary_max):
                primary_max = v
        msrv = msrv or (primary_max if flavor.primary_axis.name != "python" else py_max)
        python_max = python_max or (py_max if flavor.primary_axis.name != "python" else None)
    flt = GuidelinesFilter(
        msrv=msrv,
        since=since,
        impact=RuleImpact(args.impact) if args.impact else None,
        cls=RuleClass(args.cls) if args.cls else None,
        python_max=python_max,
    )
    rows = list_guidelines(catalog, flt)
    if args.format == "compact":
        out.write(render_compact(catalog, rows, flt))
    elif args.format == "json":
        out.write(render_json(catalog, rows, flt))
    else:
        out.write(render_text(catalog, rows, flt))
    return 0


def _config(
    flavor: ToolFlavor, project: ProjectModel, args, *, enable=None, disable=None, only_rules=None
) -> EffectiveConfig:

    cfg = load_config(
        flavor_name=flavor.name,
        config_file=flavor.config_file,
        tool_version=flavor.runtime_version(),
        root=project.root,
        package_dirs=project.package_dirs,
        cli_enable=enable if enable is not None else _split(getattr(args, "enable", [])),
        cli_disable=disable if disable is not None else _split(getattr(args, "disable", [])),
        cli_only=only_rules if only_rules is not None else _split(getattr(args, "rule", [])),
        cli_preview=bool(getattr(args, "preview", False)),
        catalog=load_catalog(flavor),
    )
    return cfg


def _split(values) -> list[str]:
    out: list[str] = []
    for value in values or ():
        out.extend(v.strip() for v in str(value).split(",") if v.strip())
    return out


def _since(raw: str | None) -> Version | None:
    from python_modernize.engine.version import Version

    if not raw:
        return None
    version = Version.try_parse(raw)
    if version is None:
        raise UsageError(f"invalid version `{raw}` (expected `X.Y`)")
    return version


def _is_narrowed(args) -> bool:
    return bool(
        args.diff is not None
        or args.since
        or args.paths
        or args.package
        or args.rule
        or args.limit is not None
    )


def _resolve_scope_path(raw: Path, cwd: Path, root: Path) -> Path:
    if raw.is_absolute():
        if raw.exists():
            return raw.resolve()
        raise UsageError(f"path `{raw}` does not exist")
    for base in (cwd, root):
        if (base / raw).exists():
            return (base / raw).resolve()
    raise UsageError(f"path `{raw}` does not exist")


def _shlex(text: str) -> list[str]:
    import shlex

    return shlex.split(text)
