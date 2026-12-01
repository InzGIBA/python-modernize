"""Tool flavors: one engine, three catalogs.

A :class:`ToolFlavor` is the complete description of one ``*-modernize`` tool: its name,
config file, inline-keep prefix, version axis (Python for ``python-modernize``, the
framework release for ``fastapi-modernize`` / ``django-modernize``), where its catalog
and rule detectors live, and which distribution versions discovery must report.  The
engine is written against this abstraction only, so the framework tools are thin
flavor modules plus a catalog and a rules package.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from python_modernize.engine.version import Version

VersionAxisKind = Literal["python", "framework"]


@dataclass(frozen=True, slots=True)
class VersionAxis:
    """One version dimension a flavor gates rules on."""

    name: str  # inventory ``axis`` value: ``python`` / ``fastapi`` / ``django``
    label: str  # human label used in reports: ``Python`` / ``FastAPI`` / ``Django``
    kind: VersionAxisKind
    distribution: str | None = None  # PyPI distribution whose version is tracked (framework axes)
    flag: str = "--assume-python-version"  # CLI override flag for this axis
    covers: tuple[Version, Version] | None = None  # catalog coverage for this axis


@dataclass(frozen=True, slots=True)
class ToolFlavor:
    name: str  # ``python-modernize``
    package: str  # ``python_modernize`` (importable package holding ``catalog/`` and ``rules/``)
    version: str
    subject: str  # ``Python`` / ``FastAPI`` / ``Django``
    primary_axis: VersionAxis
    secondary_axes: tuple[VersionAxis, ...] = ()
    catalog_subdir: str = "catalog"
    rules_module: str = "rules"
    guidelines_title: str = "python-modern-guidelines"
    docs_url: str = ""
    code_prefix: str = "python_modernize"

    def runtime_version(self) -> str:
        """Version of the installed flavor package (keeps `--version` honest after local edits)."""
        import importlib

        try:
            return str(getattr(importlib.import_module(self.package), "__version__", self.version))
        except Exception:
            return self.version

    @property
    def config_file(self) -> str:
        return f".{self.name}.toml"

    @property
    def keep_prefix(self) -> str:
        return self.name

    @property
    def manifest_path(self) -> str:
        return f"{self.package}.{self.catalog_subdir}".replace("/", ".")

    @property
    def rules_path(self) -> str:
        return f"{self.package}.{self.rules_module}"

    def axis(self, name: str) -> VersionAxis | None:
        if self.primary_axis.name == name:
            return self.primary_axis
        for axis in self.secondary_axes:
            if axis.name == name:
                return axis
        return None

    @property
    def axes(self) -> tuple[VersionAxis, ...]:
        return (self.primary_axis, *self.secondary_axes)

    @property
    def python_axis(self) -> VersionAxis:
        return self.axis("python") or PYTHON_AXIS

    def axis_label(self, axis_name: str) -> str:
        axis = self.axis(axis_name)
        return axis.label if axis is not None else axis_name

    def display(self, axis_name: str, version: Version | None) -> str:
        """``Python 3.11`` / ``FastAPI (unknown)`` for reports and warnings."""
        label = self.axis_label(axis_name)
        return f"{label} {version}" if version is not None else f"{label} (unknown)"

    @property
    def primary_covers(self) -> tuple[Version, Version]:
        covers = self.primary_axis.covers or PYTHON_COVERS
        return covers


PYTHON_COVERS = (Version((3, 9)), Version((3, 15)))
PYTHON_AXIS = VersionAxis(
    "python", "Python", "python", None, "--assume-python-version", PYTHON_COVERS
)
