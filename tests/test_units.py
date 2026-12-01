"""Unit tests for the version model, PEP 508 parsing, and project discovery."""

from __future__ import annotations

import tomllib
from pathlib import Path

from python_modernize.engine.discovery import DiscoveryOptions, ProjectModel
from python_modernize.engine.pep508 import (
    normalize_name,
    parse_requirement,
    parse_requirements_text,
)
from python_modernize.engine.version import SpecifierSet, Version, parse_requires_python
from python_modernize.flavor import FLAVOR


def test_version_parsing_and_normalization() -> None:
    assert str(Version.parse("3.10.4")) == "3.10.4"
    assert Version.parse("0.118.0") == Version.parse("0.118")
    assert Version.parse("3.9") < Version.parse("3.10")
    assert Version.parse("4.2") < Version.parse("4.2.1") < Version.parse("4.3")
    assert Version.parse_py_tag("py310") == Version((3, 10))
    assert Version.parse_py_tag("310") == Version((3, 10))
    assert Version.parse_py_tag("nope") is None
    assert f"{Version.parse('3.11'):<5}" == "3.11 "
    with __import__("pytest").raises(ValueError):
        Version.parse("alpha")


def test_specifier_minimum() -> None:
    assert SpecifierSet.parse(">=3.10.4,<4").minimum() == Version((3, 10))
    assert SpecifierSet.parse(">3.9,<4").minimum() == Version((3, 10))
    assert SpecifierSet.parse("~=0.116.1").minimum() == Version((0, 116))
    assert SpecifierSet.parse("==0.118.*").minimum() == Version((0, 118))
    assert SpecifierSet.parse("<4").minimum() is None
    assert parse_requires_python(">=3.8") == Version((3, 8))


def test_requirement_parsing() -> None:
    req = parse_requirement('Django>=4.2,<5.1 ; python_version >= "3.10"')
    assert req is not None and req.name == "django" and str(req.specifier) == ">=4.2,<5.1"
    assert req.marker == 'python_version >= "3.10"'
    assert normalize_name("typing_extensions") == "typing-extensions"
    pinned = parse_requirement("fastapi[standard]==0.118.0")
    assert pinned is not None and pinned.pinned == "0.118" and pinned.extras == ("standard",)
    assert parse_requirement("-r base.txt") is None
    assert parse_requirement("# comment") is None
    assert parse_requirement("uvicorn @ https://example.test/u.whl").url  # type: ignore[union-attr]
    assert [r.name for r in parse_requirements_text("a==1.0  # pinned\nb>=2 \\\n ,<3\nc\n")] == [
        "a",
        "b",
        "c",
    ]


def _project(tmp_path: Path, **kwargs) -> Path:
    from tests.conftest import make_project

    return make_project(tmp_path / "p", **kwargs)


def test_discovery_prefers_requires_python_over_classifiers(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        extra_pyproject='classifiers = ["Programming Language :: Python :: 3.12", "Programming Language :: Python :: 3.13"]\n',
    )
    project = ProjectModel.discover(FLAVOR, DiscoveryOptions(cwd=root))
    pkg = project.package_for(root / "app" / "main.py")
    assert pkg.python.version == Version((3, 11)) and pkg.python.reliable
    assert pkg.python.source_label == "pyproject.toml requires-python"
    assert any("classifiers start at Python 3.12" in w for w in project.warnings)


def test_discovery_tooling_target_fallback(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "pyproject.toml").write_text('[tool.ruff]\ntarget-version = "py312"\n')
    project = ProjectModel.discover(FLAVOR, DiscoveryOptions(cwd=tmp_path / "p"))
    assert project.packages[0].python.version == Version((3, 12))
    assert project.packages[0].python.source_label == "[tool.ruff] target-version"


def test_discovery_running_interpreter_is_unreliable(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "app.py").write_text("x = 1\n")
    project = ProjectModel.discover(FLAVOR, DiscoveryOptions(cwd=tmp_path / "p"))
    pkg = project.packages[0]
    assert not pkg.python.reliable and pkg.python.source_label == "running interpreter"
    assert any("no declared Python version" in w for w in project.warnings)


def test_discovery_framework_axis_from_declared_requirement(tmp_path: Path) -> None:
    from python_modernize.engine.flavor import ToolFlavor, VersionAxis

    flavor = ToolFlavor(
        name="fastapi-modernize",
        package="fastapi_modernize",
        version="0.1.0",
        subject="FastAPI",
        primary_axis=VersionAxis(
            "fastapi", "FastAPI", "framework", "fastapi", "--assume-fastapi-version"
        ),
        secondary_axes=(
            VersionAxis("python", "Python", "python", None, "--assume-python-version"),
        ),
    )
    root = _project(tmp_path, deps=("fastapi>=0.115.0", "pydantic>=2.7"))
    project = ProjectModel.discover(flavor, DiscoveryOptions(cwd=root))
    pkg = project.package_for(root / "app" / "main.py")
    assert (
        pkg.frameworks["fastapi"].version == Version((0, 115))
        and pkg.frameworks["fastapi"].reliable
    )
    assert pkg.has_dependency("pydantic")
    override = ProjectModel.discover(
        flavor, DiscoveryOptions(cwd=root, assume_versions={"fastapi": Version((0, 165))})
    )
    assert override.package_for(root / "app" / "main.py").frameworks["fastapi"].version == Version(
        (0, 165)
    )


def test_discovery_lockfile_pins(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "django"\nversion = "5.1.3"\n'
    )
    project = ProjectModel.discover(FLAVOR, DiscoveryOptions(cwd=root))
    dep = project.package_for(root / "app" / "main.py").dependencies["django"]
    assert dep.locked == Version((5, 1, 3))


def test_config_is_valid_toml_and_excludes_fixtures() -> None:
    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / ".python-modernize.toml").read_text())
    assert any("fixtures" in glob for glob in data["exclude"])
