"""Project discovery: the ``WorkspaceModel`` of the Python family.

A *project* is the directory tree rooted at the nearest (topmost) project marker —
``pyproject.toml`` / ``setup.py`` / ``setup.cfg`` — bounded by the VCS root.  Every
directory with a marker becomes a :class:`PackageModel` (the analog of a Cargo package):
its minimum Python version (the MSRV analog, from ``requires-python`` / ``python_requires``
/ tooling targets / classifiers / ``.python-version``), the framework versions declared for
it (``fastapi-modernize`` / ``django-modernize``), and its declared dependencies.

Nothing here executes project code or spawns the project's interpreter: all facts come
from static metadata, with the *running* interpreter and installed distributions used only
as explicitly "unreliable" fallbacks that cap autofix applicability.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from python_modernize.engine.errors import WorkspaceError
from python_modernize.engine.flavor import ToolFlavor
from python_modernize.engine.pep508 import (
    Requirement,
    installed_version,
    normalize_name,
    parse_requirement,
    parse_requirements_text,
)
from python_modernize.engine.version import SpecifierSet, Version, parse_requires_python

PROJECT_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg")
VCS_MARKERS = (".git", ".jj", ".hg", ".svn")
SKIP_DIRS = frozenset(
    {
        ".git",
        ".jj",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".tox",
        ".nox",
        ".eggs",
        ".direnv",
        ".cache",
        ".parcel-cache",
        ".venv",
        "venv",
        "env",
        ".env",
        "site-packages",
        "dist-packages",
        "dist",
        "build",
        ".idea",
        ".vscode",
        ".devcontainer",
        ".terraform",
        ".serverless",
        ".next",
        ".nuxt",
    }
)
VENDOR_DIRS = frozenset(
    {"vendor", "_vendor", "third_party", "thirdparty", "3rdparty", "external", "extern"}
)
EGG_INFO_SUFFIXES = (".egg-info", ".dist-info", ".whl")


@dataclass(frozen=True, slots=True)
class VersionBasis:
    """Where a version gate came from and whether it can be trusted for autofix."""

    axis: str
    version: Version
    reliable: bool
    source_label: str


@dataclass(slots=True)
class Dependency:
    """Everything declared about one distribution name across all metadata sources."""

    name: str
    requirements: list[Requirement] = field(default_factory=list)
    lock_versions: list[Version] = field(default_factory=list)
    installed: str | None = None

    @property
    def minimum(self) -> Version | None:
        """Lowest declared lower bound across requirements (exact pins win)."""
        pins = [r.specifier.clauses[0].version for r in self.requirements if r.pinned]
        if pins:
            return max(pins)
        bounds = [spec for r in self.requirements for spec in [r.specifier.minimum()]]
        bounds = [b for b in bounds if b is not None]
        return min(bounds) if bounds else None

    @property
    def locked(self) -> Version | None:
        return self.lock_versions[0] if self.lock_versions else None


@dataclass(slots=True)
class PackageModel:
    name: str
    pkg_dir: Path
    manifest_path: Path | None
    is_root: bool
    is_workspace_member: bool
    python: VersionBasis
    frameworks: dict[str, VersionBasis]
    dependencies: dict[str, Dependency]
    is_published: bool | None = None  # ``None`` = unknown

    @property
    def axis_versions(self) -> dict[str, Version | None]:
        out: dict[str, Version | None] = {"python": self.python.version}
        out.update({axis: basis.version for axis, basis in self.frameworks.items()})
        return out

    @property
    def axes_reliable(self) -> dict[str, bool]:
        out = {"python": self.python.reliable}
        out.update({axis: basis.reliable for axis, basis in self.frameworks.items()})
        return out

    def basis(self, axis: str) -> VersionBasis:
        if axis == "python":
            return self.python
        basis = self.frameworks.get(axis)
        if basis is None:
            return VersionBasis(axis, Version((0,)), False, "unknown")
        return basis

    def has_dependency(self, name: str) -> bool:
        return normalize_name(name) in self.dependencies

    def dependency_version(self, name: str) -> Version | None:
        dep = self.dependencies.get(normalize_name(name))
        if dep is None:
            return None
        return dep.minimum or dep.locked


@dataclass(slots=True)
class ProjectModel:
    root: Path
    packages: list[PackageModel]
    vcs_root: Path | None
    warnings: list[str]
    flavor: ToolFlavor
    excluded_subprojects: list[str] = field(default_factory=list)
    lock_versions: dict[str, list[Version]] = field(default_factory=dict)

    def package_for(self, path: Path) -> PackageModel:
        """Owning package: the deepest package whose directory contains ``path``."""
        best: PackageModel | None = None
        best_depth = -1
        for pkg in self.packages:
            if not path.is_relative_to(pkg.pkg_dir):
                continue
            depth = len(pkg.pkg_dir.parts)
            if depth > best_depth:
                best, best_depth = pkg, depth
        if best is None:
            raise WorkspaceError(f"no package owns `{path}`")
        return best

    def find_package(self, name: str) -> PackageModel | None:
        wanted = normalize_name(name)
        for pkg in self.packages:
            if normalize_name(pkg.name) == wanted:
                return pkg
        return None

    @property
    def package_dirs(self) -> list[Path]:
        return [pkg.pkg_dir for pkg in self.packages]

    @classmethod
    def discover(cls, flavor: ToolFlavor, opts: DiscoveryOptions | None = None) -> ProjectModel:
        return discover_project(flavor, opts or DiscoveryOptions())

    def detect_guidelines_bounds(self) -> tuple[Version | None, dict[str, Version | None]]:
        """Max version per axis across all packages (used by ``guidelines list`` auto-detection)."""
        python_max: Version | None = None
        axes: dict[str, Version | None] = {}
        for pkg in self.packages:
            if python_max is None or pkg.python.version > python_max:
                python_max = pkg.python.version
            for axis, basis in pkg.frameworks.items():
                cur = axes.get(axis)
                if cur is None or (basis.version is not None and basis.version > cur):
                    axes[axis] = basis.version
        return python_max, axes

    def basis_groups(self) -> list[tuple[dict[str, Version], list[str]]]:
        """Packages grouped by identical version bases (for the ``basis:`` report header)."""
        groups: dict[tuple[tuple[str, str], ...], list[str]] = {}
        for pkg in self.packages:
            key = tuple(sorted((axis, str(v)) for axis, v in pkg.axis_versions.items()))
            groups.setdefault(key, []).append(pkg.name)
        out = []
        for key, names in sorted(groups.items()):
            out.append(({axis: Version.parse(v) for axis, v in key}, sorted(names)))
        return out


@dataclass(slots=True)
class DiscoveryOptions:
    manifest_path: Path | None = None
    cwd: Path | None = None
    assume_versions: dict[str, Version] = field(default_factory=dict)  # axis name -> override
    explicit_target_paths: list[Path] = field(default_factory=list)


# ----------------------------------------------------------------------------------------
# Discovery
# ----------------------------------------------------------------------------------------


def discover_project(flavor: ToolFlavor, opts: DiscoveryOptions) -> ProjectModel:
    cwd = (opts.cwd or Path.cwd()).resolve()
    start = cwd
    if opts.manifest_path is not None:
        mp = opts.manifest_path if opts.manifest_path.is_absolute() else cwd / opts.manifest_path
        if not mp.exists():
            raise WorkspaceError(f"`--manifest-path` target `{opts.manifest_path}` does not exist")
        start = mp.resolve() if mp.is_dir() else mp.resolve().parent
    vcs_root = _find_vcs_root(start)
    root = _find_project_root(start, vcs_root)
    warnings: list[str] = []
    packages: list[PackageModel] = []
    excluded: list[str] = []
    lock_versions = _read_locks(root)
    explicit = [p.resolve() for p in opts.explicit_target_paths if p.exists()]

    marker_dirs = _find_marker_dirs(root, vcs_root, explicit, excluded)
    if not marker_dirs or root not in marker_dirs:
        # No marker at the root: synthesize a root package so loose scripts still get scanned.
        packages.append(
            _build_package(flavor, root, None, True, True, opts, lock_versions, warnings, root)
        )
    for pkg_dir in marker_dirs:
        is_root = pkg_dir == root
        packages.append(
            _build_package(
                flavor,
                pkg_dir,
                _marker(pkg_dir),
                is_root,
                True,
                opts,
                lock_versions,
                warnings,
                root,
            )
        )
    packages.sort(key=lambda p: str(p.pkg_dir))
    if not any(p.is_root for p in packages):
        packages[0].is_root = True
    # Give nested packages access to root requirements when they declare none themselves.
    root_pkgs = [p for p in packages if p.is_root]
    if root_pkgs:
        root_deps = root_pkgs[0].dependencies
        for pkg in packages:
            if pkg.is_root:
                continue
            for name, dep in root_deps.items():
                pkg.dependencies.setdefault(name, dep)
    return ProjectModel(
        root=root,
        packages=packages,
        vcs_root=vcs_root,
        warnings=warnings,
        flavor=flavor,
        excluded_subprojects=sorted(excluded),
        lock_versions=lock_versions,
    )


def _marker(pkg_dir: Path) -> Path | None:
    for name in PROJECT_MARKERS:
        candidate = pkg_dir / name
        if candidate.is_file():
            return candidate
    return None


def _find_vcs_root(start: Path) -> Path | None:
    for cur in (start, *start.parents):
        if any((cur / m).exists() for m in VCS_MARKERS):
            return cur
    return None


def _find_project_root(start: Path, vcs_root: Path | None) -> Path:
    """Topmost directory with a project marker between ``start`` and the VCS root."""
    ceiling = (
        vcs_root
        if vcs_root is not None and (start == vcs_root or vcs_root in start.parents)
        else start
    )
    found: Path | None = None
    chain = [start]
    if ceiling != start:
        chain.extend(p for p in start.parents if p == ceiling or ceiling in p.parents)
    for cur in reversed(chain):  # top-down so the topmost marker wins
        if _marker(cur) is not None:
            found = cur
            break
    if found is not None:
        return found
    # Fall back: a directory with Python sources / requirements but no packaging marker.
    for cur in chain:  # nearest-first
        if (
            any(cur.glob("requirements*.txt"))
            or (cur / "Pipfile").is_file()
            or any(cur.glob("*.py"))
        ):
            return cur
    return (
        vcs_root
        if vcs_root is not None and (vcs_root in start.parents or vcs_root == start)
        else start
    )


def _find_marker_dirs(
    root: Path, vcs_root: Path | None, explicit: list[Path], excluded: list[str]
) -> list[Path]:
    out: list[Path] = []
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > 8 or not cur.is_dir():
            continue
        try:
            entries = sorted(os_scandir(cur), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            name = entry.name
            if name in SKIP_DIRS or name.endswith(EGG_INFO_SUFFIXES) or name.startswith(".git"):
                continue
            child = Path(entry.path)
            # Vendored third-party projects are excluded unless explicitly targeted.
            vendored = depth == 0 and name in VENDOR_DIRS and _contains_marker(child)
            if vendored and not any(p == child or child in p.parents for p in explicit):
                excluded.append(str(child.relative_to(root)))
                continue
            if _marker(child) is not None:
                out.append(child)
            stack.append((child, depth + 1))
    return out


def _contains_marker(path: Path, depth: int = 3) -> bool:
    if _marker(path) is not None:
        return True
    if depth == 0:
        return False
    try:
        return any(
            child.is_dir() and _contains_marker(child, depth - 1) for child in path.iterdir()
        )
    except OSError:
        return False


def os_scandir(path: Path) -> list[os.DirEntry[str]]:
    with os.scandir(path) as it:
        return list(it)


# ----------------------------------------------------------------------------------------
# Package metadata
# ----------------------------------------------------------------------------------------


def _build_package(
    flavor: ToolFlavor,
    pkg_dir: Path,
    manifest: Path | None,
    is_root: bool,
    is_member: bool,
    opts: DiscoveryOptions,
    lock_versions: dict[str, list[Version]],
    warnings: list[str],
    project_root: Path,
) -> PackageModel:
    pyproject = _read_toml(pkg_dir / "pyproject.toml", warnings)
    setup_cfg = _read_config_parser(pkg_dir / "setup.cfg")
    setup_py_src = _read_text(pkg_dir / "setup.py")
    name = _project_name(pkg_dir, pyproject, setup_cfg, setup_py_src)
    requirements = _collect_requirements(
        pkg_dir, pyproject, setup_cfg, setup_py_src, project_root if is_root else None
    )
    deps: dict[str, Dependency] = {}
    for req in requirements:
        deps.setdefault(req.name, Dependency(req.name)).requirements.append(req)
    for dist, versions in lock_versions.items():
        deps.setdefault(dist, Dependency(dist)).lock_versions.extend(versions)
    python = _python_basis(flavor, pkg_dir, pyproject, setup_cfg, setup_py_src, opts, warnings)
    frameworks: dict[str, VersionBasis] = {}
    for axis in flavor.axes:
        if axis.kind != "framework" or axis.distribution is None:
            continue
        dep = deps.get(normalize_name(axis.distribution))
        if dep is not None:
            _fill_installed(deps, (axis.distribution,))
        frameworks[axis.name] = _framework_basis(axis, opts, dep, warnings)
    return PackageModel(
        name=name,
        pkg_dir=pkg_dir,
        manifest_path=manifest,
        is_root=is_root,
        is_workspace_member=is_member,
        python=python,
        frameworks=frameworks,
        dependencies=deps,
    )


def _project_name(pkg_dir: Path, pyproject: dict, setup_cfg: dict, setup_py_src: str | None) -> str:
    project = pyproject.get("project") if isinstance(pyproject, dict) else None
    if isinstance(project, dict) and isinstance(project.get("name"), str):
        return project["name"]
    poetry = pyproject.get("tool", {}).get("poetry", {}) if isinstance(pyproject, dict) else {}
    if isinstance(poetry, dict) and isinstance(poetry.get("name"), str):
        return poetry["name"]
    if setup_cfg:
        name = setup_cfg.get("metadata", {}).get("name")
        if isinstance(name, str) and name:
            return name
    if setup_py_src:
        m = re.search(r"""name\s*=\s*["']([A-Za-z0-9._-]+)["']""", setup_py_src)
        if m:
            return m.group(1)
    return pkg_dir.name


def _read_text(path: Path, limit: int = 2 * 1024 * 1024) -> str | None:
    try:
        with path.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        return None
    for encoding in ("utf-8", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _read_toml(path: Path, warnings: list[str]) -> dict:
    text = _read_text(path)
    if text is None:
        return {}
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        warnings.append(f"`{path.name}` could not be parsed ({exc}); its metadata was ignored")
        return {}


def _read_config_parser(path: Path) -> dict:
    import configparser

    text = _read_text(path)
    if text is None:
        return {}
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return {}
    out: dict[str, dict[str, str]] = {}
    for section in parser.sections():
        out[section] = dict(parser.items(section))
    return out


def _read_locks(root: Path) -> dict[str, list[Version]]:
    """Exact versions from the lockfiles commonly used in Python projects."""
    out: dict[str, list[Version]] = {}

    def add(name: str, version: str | None) -> None:
        parsed = Version.try_parse(version or "")
        if parsed is not None:
            out.setdefault(normalize_name(name), []).append(parsed)

    for lock in ("uv.lock", "poetry.lock", "pdm.lock"):
        data = _read_toml(root / lock, [])
        for pkg in data.get("package", []):
            if isinstance(pkg, dict):
                add(str(pkg.get("name", "")), str(pkg.get("version", "")) or None)
    pipfile_lock = root / "Pipfile.lock"
    text = _read_text(pipfile_lock)
    if text:
        try:
            data = json.loads(text)
            for group in ("default", "develop"):
                for name, info in (data.get(group) or {}).items():
                    if isinstance(info, dict):
                        add(name, str(info.get("version", "")).removeprefix("=="))
        except json.JSONDecodeError:
            pass
    return out


def _collect_requirements(
    pkg_dir: Path,
    pyproject: dict,
    setup_cfg: dict,
    setup_py_src: str | None,
    requirements_root: Path | None,
) -> list[Requirement]:
    reqs: list[Requirement] = []

    def add_line(line: str, source: str, origin: str) -> None:
        req = parse_requirement(line, source=source, origin=origin)  # type: ignore[arg-type]
        if req is not None:
            reqs.append(req)

    project = pyproject.get("project", {})
    if isinstance(project, dict):
        for line in project.get("dependencies", []) or []:
            if isinstance(line, str):
                add_line(line, "project", "pyproject.toml")
        for extra in (project.get("optional-dependencies") or {}).values():
            if isinstance(extra, list):
                for line in extra:
                    if isinstance(line, str):
                        add_line(line, "optional", "pyproject.toml")
    build = pyproject.get("build-system", {})
    if isinstance(build, dict):
        for line in build.get("requires", []) or []:
            if isinstance(line, str):
                add_line(line, "build-system", "pyproject.toml")
    poetry = pyproject.get("tool", {}).get("poetry", {})
    if isinstance(poetry, dict):
        for name, spec in (poetry.get("dependencies") or {}).items():
            if isinstance(spec, str):
                add_line(f"{name}{spec}", "project", "pyproject.toml")
            elif isinstance(spec, dict) and "git" not in spec:
                version = spec.get("version")
                if isinstance(version, str):
                    extras = f"[{','.join(spec.get('extras', []))}]" if spec.get("extras") else ""
                    add_line(f"{name}{extras}{version}", "project", "pyproject.toml")
        for group in (poetry.get("group") or {}).values():
            if isinstance(group, dict):
                for name, spec in (group.get("dependencies") or {}).items():
                    if isinstance(spec, str):
                        add_line(f"{name}{spec}", "optional", "pyproject.toml")
                    elif isinstance(spec, dict) and isinstance(spec.get("version"), str):
                        add_line(f"{name}{spec['version']}", "optional", "pyproject.toml")
        for group in (poetry.get("dev-dependencies") or {}).values():
            if isinstance(group, dict):
                for name, spec in group.items():
                    if isinstance(spec, str):
                        add_line(f"{name}{spec}", "optional", "pyproject.toml")
        python_spec = (poetry.get("dependencies") or {}).get("python")
        if isinstance(python_spec, str):
            add_line(f"python{python_spec}", "project", "pyproject.toml")
    pdm = pyproject.get("tool", {}).get("pdm", {})
    if isinstance(pdm, dict):
        for line in pdm.get("dependencies", []) or []:
            if isinstance(line, str):
                add_line(line, "project", "pyproject.toml")
    options = setup_cfg.get("options", {})
    for line in _split_lines(options.get("install_requires")):
        add_line(line, "project", "setup.cfg")
    for section, values in setup_cfg.items():
        if section.startswith("options.extras_require") and isinstance(values, dict):
            for line in _split_lines(
                values.get(section.split(":")[-1]) if ":" in section else None
            ):
                add_line(line, "optional", "setup.cfg")
    if setup_py_src:
        for m in re.finditer(r"""install_requires\s*=\s*(\[[^\]]*\])""", setup_py_src, re.S):
            for item in re.findall(r"""["']([^"']+)["']""", m.group(1)):
                add_line(item, "project", "setup.py")
    # requirements files: nearest first, then (for the root package) nothing else.
    roots = [pkg_dir] + (
        [requirements_root] if requirements_root and requirements_root != pkg_dir else []
    )
    for base in roots:
        for req_file in sorted(base.glob("requirements*.txt")) + sorted(
            base.glob("requirements*.in")
        ):
            text = _read_text(req_file)
            if text:
                reqs.extend(parse_requirements_text(text, origin=str(req_file)))
        for constraints in base.glob("constraints*.txt"):
            text = _read_text(constraints)
            if text:
                reqs.extend(parse_requirements_text(text, origin=str(constraints)))
    # A distribution installed in the running interpreter counts as "present" (dev environment).
    return reqs


def _split_lines(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        return [line for line in value.splitlines() if line.strip()]
    return []


# ----------------------------------------------------------------------------------------
# Version bases
# ----------------------------------------------------------------------------------------

_PY_CLASSIFIER = re.compile(r"Programming Language :: Python :: (\d+)\.(\d+)\b")
_PYTHON_REQUIRES_PY = re.compile(r"""python_requires\s*=\s*["']([^"']+)["']""")
_TARGET_KEYS = (
    (("tool", "ruff"), "target-version"),
    (("tool", "black"), "target-version"),
    (("tool", "mypy"), "python_version"),
    (("tool", "pyright"), "pythonVersion"),
    (("tool", "isort"), "py"),
    (("tool", "uv"), "requires-python"),
)


def _python_basis(
    flavor: ToolFlavor,
    pkg_dir: Path,
    pyproject: dict,
    setup_cfg: dict,
    setup_py_src: str | None,
    opts: DiscoveryOptions,
    warnings: list[str],
) -> VersionBasis:
    assumed = opts.assume_versions.get("python")
    if assumed is not None:
        return VersionBasis("python", assumed, True, "--assume-python-version")
    declared: list[tuple[Version, str]] = []
    classifier_floor: tuple[Version, str] | None = None

    def add(version: Version | None, label: str) -> None:
        if version is not None:
            declared.append((version, label))

    project = pyproject.get("project", {})
    if isinstance(project, dict):
        add(parse_requires_python(project.get("requires-python")), "pyproject.toml requires-python")
        classifiers = [c for c in project.get("classifiers", []) if isinstance(c, str)]
        cls_versions = [
            Version((int(m.group(1)), int(m.group(2))))
            for c in classifiers
            if (m := _PY_CLASSIFIER.match(c))
        ]
        if cls_versions:
            classifier_floor = (min(cls_versions), "pyproject.toml classifiers")
    add(
        parse_requires_python(setup_cfg.get("options", {}).get("python_requires")),
        "setup.cfg python_requires",
    )
    if setup_py_src:
        m = _PYTHON_REQUIRES_PY.search(setup_py_src)
        if m:
            add(parse_requires_python(m.group(1)), "setup.py python_requires")
    poetry_python = (
        pyproject.get("tool", {}).get("poetry", {}).get("dependencies", {}).get("python")
    )
    if isinstance(poetry_python, str):
        add(
            SpecifierSet.parse(poetry_python).minimum(),
            "pyproject.toml [tool.poetry.dependencies] python",
        )
    pipfile = pkg_dir / "Pipfile"
    if pipfile.is_file():
        text = _read_text(pipfile)
        if text:
            m = re.search(
                r"""^\[requires\][^\[]*?python_version\s*=\s*["']([^"']+)["']""", text, re.M | re.S
            )
            if m:
                add(Version.try_parse(m.group(1)), "Pipfile [requires] python_version")
    if declared:
        declared.sort(key=lambda c: c[0])
        chosen = declared[0]
        higher = [c for c in declared[1:] if c[0] > chosen[0]]
        if higher:
            warnings.append(
                f"`{pkg_dir.name}`: Python version sources disagree (using {chosen[1]} = Python {chosen[0]}; "
                f"also found {', '.join(f'{label} = Python {v}' for v, label in higher)})"
            )
        if classifier_floor is not None and classifier_floor[0] > chosen[0]:
            warnings.append(
                f"`{pkg_dir.name}`: classifiers start at Python {classifier_floor[0]} but {chosen[1]} allows Python {chosen[0]}"
            )
        return VersionBasis("python", chosen[0], True, chosen[1])
    if classifier_floor is not None:
        return VersionBasis("python", classifier_floor[0], True, classifier_floor[1])
    # Tooling targets (ruff / black / mypy / pyright / isort / uv) declare the supported floor too.
    tool_version, tool_label = _tooling_target(pkg_dir, pyproject)
    if tool_version is not None:
        return VersionBasis("python", tool_version, True, tool_label or "tooling target")
    python_version_file = pkg_dir / ".python-version"
    if not python_version_file.is_file():
        python_version_file = (
            pkg_dir.parent / ".python-version"
            if (pkg_dir.parent / ".python-version").is_file()
            else None
        )
    if python_version_file is not None:
        text = (_read_text(python_version_file) or "").strip().splitlines()
        parsed = Version.try_parse(text[0].strip()) if text else None
        if parsed is not None:
            warnings.append(
                f"`{pkg_dir.name}`: no `requires-python`; using `{python_version_file.name}` = Python {parsed.series(2)} "
                "(unreliable — declare `requires-python` or pass `--assume-python-version`)"
            )
            return VersionBasis("python", parsed.series(2), False, f"{python_version_file.name}")
    running = Version((sys.version_info.major, sys.version_info.minor))
    warnings.append(
        f"`{pkg_dir.name}`: no declared Python version; assuming the running interpreter (Python {running}) "
        "(unreliable — declare `requires-python` or pass `--assume-python-version`)"
    )
    return VersionBasis("python", running, False, "running interpreter")


def _tooling_target(pkg_dir: Path, pyproject: dict) -> tuple[Version | None, str | None]:
    """Tooling targets (ruff / black / mypy / pyright / isort / uv) also declare the supported floor."""
    for path, key in _TARGET_KEYS:
        node: Any = pyproject
        for part in path:
            node = node.get(part, {}) if isinstance(node, dict) else {}
        raw = node.get(key) if isinstance(node, dict) else None
        label = f"[{'.'.join(path)}] {key}"
        if isinstance(raw, str):
            parsed = Version.parse_py_tag(raw) or Version.try_parse(raw)
            if parsed is not None and parsed >= Version((3,)):
                return parsed.series(2), label
        if isinstance(raw, list) and raw:
            tags = [Version.parse_py_tag(str(r)) for r in raw]
            tags = [t for t in tags if t is not None]
            if tags:
                return min(tags).series(2), label
    # Stand-alone configuration files next to the package.
    ruff = _read_toml(pkg_dir / "ruff.toml", []) or _read_toml(pkg_dir / ".ruff.toml", [])
    raw = ruff.get("target-version")
    if isinstance(raw, str):
        parsed = Version.parse_py_tag(raw)
        if parsed is not None:
            return parsed.series(2), "ruff.toml target-version"
    mypy_ini = pkg_dir / "mypy.ini"
    if mypy_ini.is_file():
        m = re.search(r"^\s*python_version\s*=\s*(\d+\.\d+)", _read_text(mypy_ini) or "", re.M)
        if m:
            parsed = Version.try_parse(m.group(1))
            if parsed:
                return parsed.series(2), "mypy.ini python_version"
    pyright = _read_text(pkg_dir / "pyrightconfig.json")
    if pyright:
        m = re.search(r'"pythonVersion"\s*:\s*"(\d+\.\d+)"', pyright)
        if m:
            parsed = Version.try_parse(m.group(1))
            if parsed:
                return parsed.series(2), "pyrightconfig.json pythonVersion"
    return None, None


def _framework_basis(
    axis: Any, opts: DiscoveryOptions, dep: Dependency | None, warnings: list[str]
) -> VersionBasis:
    assumed = opts.assume_versions.get(axis.name)
    if assumed is not None:
        return VersionBasis(axis.name, assumed, True, axis.flag)
    if dep is not None and dep.minimum is not None:
        return VersionBasis(axis.name, dep.minimum, True, f"declared requirement `{dep.name}`")
    if dep is not None and dep.locked is not None:
        warnings.append(
            f"no declared `{axis.distribution}` requirement; using lockfile pin {axis.label} {dep.locked} "
            f"(unreliable — declare a version range or pass {axis.flag})"
        )
        return VersionBasis(axis.name, dep.locked, False, "lockfile pin")
    if dep is not None and dep.installed:
        parsed = Version.try_parse(dep.installed)
        if parsed is not None:
            warnings.append(
                f"no declared `{axis.distribution}` requirement; using installed {axis.label} {parsed} "
                f"(unreliable — declare a version range or pass {axis.flag})"
            )
            return VersionBasis(axis.name, parsed, False, "installed distribution")
    latest = axis.covers[1] if axis.covers else Version((0,))
    warnings.append(
        f"no `{axis.distribution}` requirement found; assuming {axis.label} {latest} "
        f"(unreliable — pass {axis.flag} to override)"
    )
    return VersionBasis(axis.name, latest, False, "assumed")


def _fill_installed(deps: dict[str, Dependency], names: tuple[str, ...]) -> None:
    for name in names:
        dep = deps.get(normalize_name(name))
        if dep is not None and dep.installed is None:
            dep.installed = installed_version(name)


def iter_python_files(root: Path) -> Iterator[Path]:
    for path in root.rglob("*.py"):
        if path.is_file():
            yield path
