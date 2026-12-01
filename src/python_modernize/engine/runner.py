"""Workspace runner: file discovery, parallel scanning, manifest & text rule passes.

``scan_project`` is the top-level entry used by the CLI (and by ``--fix`` re-scan passes):

1. enumerate files (``git ls-files`` inside a repository — which honors ``.gitignore``,
   ``.git/info/exclude`` and global ignores — or a pruned ``os.walk`` otherwise);
2. apply the config ``exclude`` globs and the requested :class:`ScanScope`
   (``-p`` packages, positional paths, or the exhaustive allowlist built from ``--diff``);
3. partition enabled rules per package version basis, build :class:`ScanTask` units and run
   them serially for small inputs or on a process pool for large ones;
4. run the structural ``pyproject.toml`` rules and the text rules;
5. sort findings deterministically by ``(path, span, rule)`` and aggregate statistics.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from multiprocessing import get_context
from pathlib import Path

from python_modernize.engine.catalog import CatalogBundle, RuleMeta, Track
from python_modernize.engine.config import EffectiveConfig
from python_modernize.engine.discovery import SKIP_DIRS, PackageModel, ProjectModel
from python_modernize.engine.errors import WorkspaceError
from python_modernize.engine.linter_config import load_ruff_ignores
from python_modernize.engine.manifest_rules import scan_pyproject_file
from python_modernize.engine.rule import Rule, registered_rules
from python_modernize.engine.scan import (
    FileScanResult,
    Finding,
    ScanStats,
    ScanTask,
    scan_python_file,
)
from python_modernize.engine.suppress import FileSuppressions
from python_modernize.engine.template import (
    TemplateScanTask,
    registered_template_rules,
    scan_template_file,
)
from python_modernize.engine.text_rules import CompiledTextRule, compile_text_rules, scan_text_file
from python_modernize.engine.version import Version

MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024
POOL_THRESHOLD = 48
TEMPLATE_SUFFIXES = (".html", ".htm")
HIDDEN_DIRS_WITH_TEXT = {".github", ".gitlab", ".circleci", ".buildkite", ".woodpecker"}


@dataclass(slots=True)
class ScanScope:
    packages: set[str] = field(default_factory=set)  # ``-p`` package names
    paths: list[Path] = field(default_factory=list)  # positional paths or diff allowlist
    paths_are_exhaustive: bool = False

    @property
    def restricted(self) -> bool:
        return self.paths_are_exhaustive or bool(self.paths) or bool(self.packages)


@dataclass(slots=True)
class BasisGroup:
    packages: list[str]
    versions: dict[str, Version]
    reliable: dict[str, bool]
    source_labels: dict[str, str]


@dataclass(slots=True)
class ScanReport:
    flavor_name: str
    covers: dict[str, tuple[Version, Version]]
    basis_groups: list[BasisGroup]
    warnings: list[str]
    findings: list[Finding]
    stats: ScanStats
    inline_keeps: dict[str, FileSuppressions]
    off_by_default: dict[str, int]
    project: ProjectModel
    catalog: CatalogBundle
    config: EffectiveConfig
    scanned_rule_ids: set[str]
    scanned_file_rules: set[tuple[str, str]] = field(default_factory=set)

    @property
    def findings_sorted(self) -> list[Finding]:
        return self.findings


# ----------------------------------------------------------------------------------------
# File discovery
# ----------------------------------------------------------------------------------------


def list_project_files(root: Path, vcs_root: Path | None) -> list[Path]:
    """All non-ignored files under ``root`` (untracked files included, like the Rust walker)."""
    if vcs_root is not None and (vcs_root / ".git").exists() and not (vcs_root / ".jj").is_dir():
        try:
            env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
            rel = root.relative_to(vcs_root).as_posix() if root != vcs_root else "."
            proc = subprocess.run(
                [
                    "git",
                    "--no-optional-locks",
                    "-c",
                    "core.quotepath=false",
                    "ls-files",
                    "-z",
                    "--cached",
                    "--others",
                    "--exclude-standard",
                    "--",
                    rel,
                ],
                cwd=str(vcs_root),
                capture_output=True,
                env=env,
                check=False,
            )
            if proc.returncode == 0:
                out: list[Path] = []
                for entry in proc.stdout.decode("utf-8", "surrogateescape").split("\0"):
                    if not entry:
                        continue
                    path = vcs_root / entry
                    if root == vcs_root or root in path.parents:
                        out.append(path)
                return out
        except OSError:
            pass
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in SKIP_DIRS
            and not d.endswith((".egg-info", ".dist-info"))
            and (not d.startswith(".") or d in HIDDEN_DIRS_WITH_TEXT)
        )
        for name in sorted(filenames):
            out.append(Path(dirpath) / name)
    return out


def _is_python(path: Path) -> bool:
    return path.suffix in (".py", ".pyi")


# ----------------------------------------------------------------------------------------
# Rules per package
# ----------------------------------------------------------------------------------------


@dataclass(slots=True)
class _RulePlan:
    rules: list[Rule]
    metas: dict[str, RuleMeta]
    only_off: dict[str, int]  # rule id -> placeholder (populated by the scan when sites are probed)


def _plan(
    rules: list,
    catalog: CatalogBundle,
    config: EffectiveConfig,
    pkg: PackageModel,
    rule_only: set[str],
    track: Track,
) -> tuple[list, dict[str, RuleMeta]]:
    """Enabled rules of one track for one package (filtered by config, CLI flags, and ``--rule``)."""
    enabled: list = []
    metas: dict[str, RuleMeta] = {}
    for rule in rules:
        meta = catalog.entries.get(rule.id)
        if meta is None or meta.track is not track:
            continue
        on, _only_off = config.is_rule_enabled(
            rule.id,
            aliases=meta.aliases,
            status=meta.status.value,
            default=meta.default.value,
            pkg_dir=pkg.pkg_dir,
        )
        if on:
            enabled.append(rule)
            metas[rule.id] = meta
    if rule_only:
        enabled = [
            r
            for r in enabled
            if r.id in rule_only or any(a in rule_only for a in metas[r.id].aliases)
        ]
        metas = {r.id: metas[r.id] for r in enabled}
    return enabled, metas


def plan_template_rules(
    flavor, catalog: CatalogBundle, config: EffectiveConfig, pkg: PackageModel, rule_only: set[str]
) -> tuple[list, dict[str, RuleMeta]]:
    """Enabled ``track = "template"`` rules for one package."""
    importlib.import_module(flavor.rules_path)  # registers the flavor's detectors
    return _plan(
        registered_template_rules(flavor.package), catalog, config, pkg, rule_only, Track.TEMPLATE
    )


def plan_rules(
    flavor, catalog: CatalogBundle, config: EffectiveConfig, pkg: PackageModel, rule_only: set[str]
) -> tuple[list[Rule], dict[str, RuleMeta], dict[str, Rule], dict[str, RuleMeta]]:
    """Split executable AST rules into enabled and *probe* (off-by-default) sets for one package."""
    importlib.import_module(flavor.rules_path)  # registers the flavor's detectors
    enabled: list[Rule] = []
    metas: dict[str, RuleMeta] = {}
    probes: dict[str, Rule] = {}
    probe_metas: dict[str, RuleMeta] = {}
    for rule in registered_rules(flavor.package):
        meta = catalog.entries.get(rule.id)
        if meta is None or meta.track is not Track.AST:
            continue
        on, only_off = config.is_rule_enabled(
            rule.id,
            aliases=meta.aliases,
            status=meta.status.value,
            default=meta.default.value,
            pkg_dir=pkg.pkg_dir,
        )
        if on:
            enabled.append(rule)
            metas[rule.id] = meta
        elif only_off:
            probes[rule.id] = rule
            probe_metas[rule.id] = meta
    if rule_only:
        enabled = [
            r
            for r in enabled
            if r.id in rule_only or any(a in rule_only for a in metas[r.id].aliases)
        ]
        metas = {r.id: metas[r.id] for r in enabled}
        probes, probe_metas = {}, {}
    return enabled, metas, probes, probe_metas


# ----------------------------------------------------------------------------------------
# Scan
# ----------------------------------------------------------------------------------------


def scan_project(
    project: ProjectModel,
    catalog: CatalogBundle,
    config: EffectiveConfig,
    scope: ScanScope,
    *,
    rule_only: set[str] | None = None,
    jobs: int | None = None,
    include_off_probes: bool = True,
) -> ScanReport:
    flavor = project.flavor
    rule_only = rule_only or set()
    warnings = [*project.warnings]
    stats = ScanStats()
    findings: list[Finding] = []
    inline_keeps: dict[str, FileSuppressions] = {}
    scanned_rule_ids: set[str] = set()
    scanned_file_rules: set[tuple[str, str]] = set()

    active_packages = _active_packages(project, scope)
    if scope.paths_are_exhaustive and not scope.paths:
        return _empty_report(project, catalog, config, warnings, stats)

    if not scope.restricted:
        stats.excluded_subprojects = list(project.excluded_subprojects)
    for pkg in project.packages:
        if pkg.python.version > catalog.covers_for("python")[1]:
            warnings.append(
                f"`{pkg.name}` targets Python {pkg.python.version}, newer than the catalog's coverage (Python {catalog.covers_for('python')[1]}); "
                "some rules may be missing"
            )
    basis_groups = _basis_groups(project, active_packages)

    files = list_project_files(project.root, project.vcs_root)
    linter = load_ruff_ignores(project.root, [p.pkg_dir for p in project.packages])
    py_files: list[tuple[Path, str, PackageModel]] = []
    template_files: list[tuple[Path, str, PackageModel]] = []
    pyproject_files: list[tuple[Path, str, PackageModel]] = []
    text_rules = compile_text_rules(catalog, config, project)
    template_rules_wanted = any(m.track is Track.TEMPLATE for m in catalog.entries.values())
    text_files: list[tuple[Path, str, PackageModel, list[CompiledTextRule]]] = []
    exhaustive = {p.resolve() for p in scope.paths}
    for path in files:
        if not path.is_file() and not path.is_symlink():
            continue
        try:
            rel = path.relative_to(project.root).as_posix()
        except ValueError:
            continue
        if config.is_excluded(path):
            continue
        if scope.paths_are_exhaustive and path.resolve() not in exhaustive:
            continue
        if scope.paths and not scope.paths_are_exhaustive:
            resolved = path.resolve()
            if not any(
                resolved == ep or ep in resolved.parents
                for ep in (d.resolve() for d in scope.paths)
            ):
                continue
        try:
            pkg = project.package_for(path)
        except WorkspaceError:
            continue
        if pkg not in active_packages:
            continue
        if _is_python(path):
            py_files.append((path, rel, pkg))
            continue
        if path.suffix in TEMPLATE_SUFFIXES and template_rules_wanted:
            template_files.append((path, rel, pkg))
            continue
        if path.name == "pyproject.toml":
            pyproject_files.append((path, rel, pkg))
            continue
        if text_rules:
            applicable = [r for r in text_rules if r.matches(rel)]
            if applicable:
                text_files.append((path, rel, pkg, applicable))

    del files

    # Partition tasks per package so rule plans are computed once per package.
    tasks: list[ScanTask] = []
    probe_counts: dict[str, int] = {}
    for pkg in active_packages:
        pkg_files = [(p, rel) for p, rel, owner in py_files if owner is pkg]
        if not pkg_files:
            continue
        enabled, metas, probes, probe_metas = plan_rules(flavor, catalog, config, pkg, rule_only)
        if probes and include_off_probes:
            # Off-by-default rules run as *probes* (reported only as a count in the summary).
            enabled = [*enabled, *probes.values()]
            metas = metas | probe_metas
        scanned_rule_ids.update(metas.keys())
        scanned_file_rules.update((rel, rule_id) for path, rel in pkg_files for rule_id in metas)
        for path, rel in pkg_files:
            codes = linter.codes_for(rel)
            task = ScanTask(
                path=path,
                rel_path=rel,
                package=pkg,
                flavor=flavor,
                rules=enabled,
                metas=metas,
                supersedes=catalog.supersedes_closure,
                ignored_lint_codes=codes,
            )
            tasks.append(task)

    # Template tasks share the pool with Python tasks (one result per task, same ordering).
    for pkg in active_packages:
        pkg_templates = [(p, rel) for p, rel, owner in template_files if owner is pkg]
        if not pkg_templates:
            continue
        enabled, metas = plan_template_rules(flavor, catalog, config, pkg, rule_only)
        if not enabled:
            continue
        scanned_rule_ids.update(metas.keys())
        for path, rel in pkg_templates:
            tasks.append(
                TemplateScanTask(
                    path=path,
                    rel_path=rel,
                    package=pkg,
                    flavor=flavor,
                    rules=enabled,
                    metas=metas,
                    supersedes=catalog.supersedes_closure,
                )
            )

    results = _run_tasks(tasks, jobs)
    for task, result in zip(tasks, results, strict=False):
        stats.merge(result.stats)
        if result.suppressions.keeps or result.suppressions.warnings:
            inline_keeps[task.rel_path] = result.suppressions
        warnings.extend(result.suppressions.warnings)
        for f in result.findings:
            meta = task.metas.get(f.rule_id)
            if (
                meta is not None
                and meta.default.value == "off"
                and not config.is_rule_enabled(
                    f.rule_id,
                    aliases=f.aliases,
                    status=f.status,
                    default=f.default,
                    pkg_dir=task.package.pkg_dir,
                )[0]
            ):
                probe_counts[f.rule_id] = probe_counts.get(f.rule_id, 0) + 1
                continue
            findings.append(f)

    # Manifest rules: root pyproject first, then package manifests.
    seen_manifests: set[Path] = set()
    ordered_manifests = sorted(
        pyproject_files, key=lambda t: (t[2] is not None and not t[2].is_root, t[1])
    )
    for path, rel, pkg in ordered_manifests:
        if path in seen_manifests:
            continue
        seen_manifests.add(path)
        for f in scan_pyproject_file(path, rel, pkg, catalog, config, project):
            findings.append(f)
            stats.pyproject_files_scanned += 1

    for path, rel, pkg, applicable in text_files:
        for f in scan_text_file(path, rel, pkg, applicable, catalog, config, project):
            findings.append(f)
        stats.text_files_scanned += 1

    findings.sort(key=lambda f: (f.rel_path, f.start, f.end, f.rule_id))
    stats.off_by_default_rule_sites = dict(
        sorted(probe_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    return ScanReport(
        flavor_name=flavor.name,
        covers={
            axis: catalog.covers_for(axis) for axis in ("python", *(a.name for a in flavor.axes))
        },
        basis_groups=basis_groups,
        warnings=warnings,
        findings=findings,
        stats=stats,
        inline_keeps=inline_keeps,
        off_by_default=stats.off_by_default_rule_sites,
        project=project,
        catalog=catalog,
        config=config,
        scanned_rule_ids=scanned_rule_ids,
        scanned_file_rules=scanned_file_rules,
    )


def _empty_report(
    project: ProjectModel,
    catalog: CatalogBundle,
    config: EffectiveConfig,
    warnings: list[str],
    stats: ScanStats,
) -> ScanReport:
    return ScanReport(
        project.flavor.name,
        {"python": catalog.covers_for("python")},
        [],
        warnings,
        [],
        stats,
        {},
        {},
        project,
        catalog,
        config,
        set(),
        set(),
    )


def _active_packages(project: ProjectModel, scope: ScanScope) -> list[PackageModel]:
    if scope.packages:
        return [
            p
            for p in project.packages
            if p.name in scope.packages or _norm(p.name) in {_norm(s) for s in scope.packages}
        ]
    if scope.restricted:
        resolved = [p.resolve() for p in scope.paths]
        out = []
        for pkg in project.packages:
            for rp in resolved:
                if rp == pkg.pkg_dir or pkg.pkg_dir in rp.parents or rp in pkg.pkg_dir.parents:
                    out.append(pkg)
                    break
        return out
    return list(project.packages)


def _norm(name: str) -> str:
    import re

    return re.sub(r"[-_.]+", "-", name).lower()


def _basis_groups(project: ProjectModel, active: list[PackageModel]) -> list[BasisGroup]:
    groups: dict[tuple[tuple[str, str], ...], BasisGroup] = {}
    for pkg in active:
        key = tuple(sorted((axis, str(v)) for axis, v in pkg.axis_versions.items()))
        group = groups.get(key)
        if group is None:
            group = BasisGroup(
                [],
                dict(pkg.axis_versions),
                dict(pkg.axes_reliable),
                {a: pkg.basis(a).source_label for a in pkg.axis_versions},
            )
            groups[key] = group
        group.packages.append(pkg.name)
    out = list(groups.values())
    for g in out:
        g.packages.sort()
    out.sort(key=lambda g: g.packages[0] if g.packages else "")
    return out


def _run_tasks(tasks: list[ScanTask], jobs: int | None) -> list:
    if not tasks:
        return []
    workers = _worker_count(len(tasks), jobs)
    if workers <= 1:
        return [_guarded_scan(task) for task in tasks]
    method = "fork" if sys.platform.startswith("linux") and hasattr(os, "fork") else "spawn"
    try:
        ctx = get_context(method)
        with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
            return list(pool.map(_guarded_scan, tasks, chunksize=4))
    except (OSError, ValueError, RuntimeError) as exc:
        # Pool unavailable (e.g. sandboxed environment): degrade to serial scanning.
        raise WorkspaceError(
            f"parallel scanning unavailable ({exc}); rerun with `--jobs 1`"
        ) from exc


def _guarded_scan(task: ScanTask):
    """Engine-level isolation: an unexpected crash on one file becomes a summary entry, never an aborted run."""
    try:
        return (
            scan_template_file(task)
            if isinstance(task, TemplateScanTask)
            else scan_python_file(task)
        )
    except Exception as exc:
        result = FileScanResult()
        result.stats.panicked_locations.append(
            f"{task.rel_path} engine ({type(exc).__name__}: {exc})"
        )
        result.rule_errors.append(f"{task.rel_path} engine ({type(exc).__name__}: {exc})")
        return result


def _worker_count(files: int, jobs: int | None) -> int:
    if jobs is None:
        env = os.environ.get("PYTHON_MODERNIZE_JOBS")
        jobs = int(env) if env and env.isdigit() else 0
    if jobs > 0:
        return min(jobs, files)
    if files < POOL_THRESHOLD:
        return 1
    cpu = os.process_cpu_count() if hasattr(os, "process_cpu_count") else (os.cpu_count() or 1)
    return max(1, min(cpu or 1, 8, (files + 7) // 8))
