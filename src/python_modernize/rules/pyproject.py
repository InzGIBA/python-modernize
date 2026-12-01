"""Structural ``pyproject.toml`` detectors referenced by ``catalog/pyproject-rules.toml``.

Every detector receives a :class:`ManifestContext` (lossless key spans + parsed data) and
yields :class:`ManifestEmission` objects.  Edits preserve comments, ordering, and formatting
because they are computed from exact key/value spans, never by re-serializing the document.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from python_modernize.engine.manifest_rules import ManifestEmission, remove_array_element
from python_modernize.engine.pep508 import normalize_name, parse_requirement
from python_modernize.engine.rule import Edit
from python_modernize.engine.version import Version

if TYPE_CHECKING:
    from python_modernize.engine.manifest_rules import ManifestContext

EOL_PYTHONS = ("3.6", "3.7", "3.8", "3.5", "3.4")
SPDX_KNOWN = {
    "MIT",
    "MIT-0",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "BSD-4-Clause",
    "ISC",
    "MPL-2.0",
    "GPL-2.0-only",
    "GPL-2.0-or-later",
    "GPL-3.0-only",
    "GPL-3.0-or-later",
    "LGPL-2.0-only",
    "LGPL-2.1-only",
    "LGPL-3.0-only",
    "LGPL-2.0-or-later",
    "LGPL-2.1-or-later",
    "LGPL-3.0-or-later",
    "AGPL-3.0-only",
    "AGPL-3.0-or-later",
    "Unlicense",
    "CC0-1.0",
    "CC-BY-4.0",
    "PSF-2.0",
    "Python-2.0",
    "Zlib",
    "WTFPL",
    "0BSD",
    "BSL-1.0",
    "EPL-1.0",
    "EPL-2.0",
    "EUPL-1.1",
    "EUPL-1.2",
    "CDDL-1.0",
    "CDDL-1.1",
    "NCSA",
    "PostgreSQL",
    "Nokia",
    "Artistic-2.0",
    "OFL-1.1",
    "CC-BY-SA-4.0",
    "LPPL-1.3c",
    "LPPL-1.2",
    "JSON",
    "CECILL-2.0",
    "CECILL-B",
    "CECILL-C",
    "MS-PL",
    "MS-RL",
    "CATOSL-1.1",
    "ErlPL-1.1",
    "UniLicense",
    "HPND",
    "UbuntuFont-1.0",
    "UPL-1.0",
    "ODbL-1.0",
    "DbCL-1.0",
    "GPL-1.0-only",
    "GPL-1.0-or-later",
    "AGPL-1.0",
    "QPL-1.0",
    "Sleepycat",
    "X11",
    "ZPL-2.0",
    "ZPL-2.1",
}
_SPDX_EXPR = re.compile(r"^[A-Za-z0-9.\-]+(?:\s+(?:OR|AND|WITH)\s+[A-Za-z0-9.\-]+)*$")
DEV_EXTRA_NAMES = {
    "dev",
    "develop",
    "development",
    "test",
    "tests",
    "testing",
    "docs",
    "doc",
    "lint",
    "typing",
    "dev-docs",
}


def requires_python_missing(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    project = ctx.table_data("project")
    if project is None or not isinstance(project, dict):
        return
    if ctx.index.get("project", "requires-python") is not None:
        return
    table = ctx.index.table("project")
    if table is None:
        return
    start, end = table.header_start, table.header_end
    yield ManifestEmission((start, end), scope_chain="project", sketch="project.requires-python")


def classifiers_eol(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    key = ctx.index.get("project", "classifiers")
    if key is None:
        return
    classifiers = ctx.table_data("project", "classifiers")
    if not isinstance(classifiers, list):
        return
    for index, raw in enumerate(classifiers):
        if not isinstance(raw, str):
            continue
        m = re.match(r"Programming Language :: Python :: (\d+\.\d+)$", raw)
        if m and m.group(1) in EOL_PYTHONS:
            edit = remove_array_element(ctx.text, key, index, remove_key_when_empty=True)
            span = (key.value_start, key.value_end)
            yield ManifestEmission(
                span,
                message=f"classifier `{raw}` targets an end-of-life Python; remove it",
                edits=(edit,) if edit else (),
                scope_chain="project.classifiers",
                sketch=raw,
            )


def tool_target_mismatch(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    project = ctx.table_data("project")
    requires = project.get("requires-python") if isinstance(project, dict) else None
    if not isinstance(requires, str):
        return
    from python_modernize.engine.version import parse_requires_python

    floor = parse_requires_python(requires)
    if floor is None:
        return
    checks = (
        ("tool", "ruff", "target-version"),
        ("tool", "black", "target-version"),
        ("tool", "mypy", "python_version"),
        ("tool", "pyright", "pythonVersion"),
    )
    for path in checks:
        key = ctx.index.get(*path)
        if key is None:
            continue
        raw = ctx.segment(key).strip().strip('"').strip("'")
        target = Version.parse_py_tag(raw) or Version.try_parse(raw)
        if target is None or target >= floor:
            continue
        new_value = (
            f'"py{floor.major}{floor.minor}"' if path[1] in ("ruff", "black") else f'"{floor}"'
        )
        yield ManifestEmission(
            (key.value_start, key.value_end),
            message=f"`{'.'.join(path)}` targets Python {target} but `requires-python` is `{requires}`",
            edits=(
                Edit(
                    key.value_start,
                    key.value_end,
                    new_value,
                    "align tool target with requires-python",
                ),
            ),
            replacement=new_value,
            scope_chain=".".join(path),
        )


def license_spdx(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    key = ctx.index.get("project", "license")
    if key is None or key.kind != "table":
        return
    raw = ctx.segment(key)
    text = re.search(r"text\s*=\s*[\"']([^\"']*)[\"']", raw)
    if not text:
        return
    expr = text.group(1).strip()
    if not _SPDX_EXPR.match(expr):
        yield ManifestEmission(
            (key.value_start, key.value_end),
            message="`license = { text = ... }` is replaced by a PEP 639 SPDX string; the text is not a valid SPDX expression",
            scope_chain="project.license",
        )
        return
    ids = re.split(r"\s+(?:OR|AND)\s+", expr)
    ids = [i.strip() for i in ids]
    if any(i not in SPDX_KNOWN for i in ids):
        yield ManifestEmission(
            (key.value_start, key.value_end),
            message=f"`license = {{ text = {expr!r} }}` is replaced by a PEP 639 SPDX string; `{expr}` is not a recognized SPDX identifier",
            edits=(
                Edit(key.value_start, key.value_end, f'"{expr}"', "PEP 639 license expression"),
            ),
            replacement=f'"{expr}"',
            check_notes=["verify the identifier is a valid SPDX license expression"],
            scope_chain="project.license",
        )
        return
    yield ManifestEmission(
        (key.value_start, key.value_end),
        message=f'`license = {{ text = {expr!r} }}` -> PEP 639 `license = "{expr}"` (setuptools >= 77, pip >= 25.1)',
        edits=(Edit(key.value_start, key.value_end, f'"{expr}"', "PEP 639 license expression"),),
        replacement=f'"{expr}"',
        scope_chain="project.license",
    )


def drop_wheel_build_requirement(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    key = ctx.index.get("build-system", "requires")
    if key is None or key.kind != "array":
        return
    backend = ctx.index.get("build-system", "build-backend")
    backend_text = ctx.segment(backend).strip().strip('"') if backend else ""
    if backend_text not in ("setuptools.build_meta", "setuptools.build_meta:__legacy__"):
        return
    requires = ctx.table_data("build-system", "requires")
    if not isinstance(requires, list) or not any(_req_name(r) == "setuptools" for r in requires):
        return
    for index, raw in enumerate(requires):
        if not isinstance(raw, str) or _req_name(raw) != "wheel":
            continue
        edit = remove_array_element(ctx.text, key, index)
        if edit:
            yield ManifestEmission(
                (edit.start, edit.end),
                message="`wheel` is no longer needed in `build-system.requires` (setuptools >= 70.1 builds wheels itself)",
                edits=(edit,),
                scope_chain="build-system.requires",
                sketch=raw,
            )


def legacy_build_backend(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    key = ctx.index.get("build-system", "build-backend")
    if key is None:
        return
    raw = ctx.segment(key)
    if raw in ('"setuptools.build_meta:__legacy__"', "'setuptools.build_meta:__legacy__'"):
        yield ManifestEmission(
            (key.value_start, key.value_end),
            message="`setuptools.build_meta:__legacy__` runs `setup.py`; prefer `setuptools.build_meta` with PEP 621 metadata",
            edits=(Edit(key.value_start, key.value_end, '"setuptools.build_meta"'),),
            replacement='"setuptools.build_meta"',
            check_notes=[
                "move `setup.py` metadata into `[project]`; `__legacy__` is only for projects that still rely on `setup.py`"
            ],
            scope_chain="build-system.build-backend",
        )


def dependency_groups(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    extras = ctx.table_data("project", "optional-dependencies")
    if not isinstance(extras, dict):
        return
    if ctx.index.table("dependency-groups") is not None:
        return
    for name, values in extras.items():
        if name in DEV_EXTRA_NAMES and isinstance(values, list):
            key = ctx.index.get("project", "optional-dependencies", name)
            span = (
                (key.value_start, key.value_end)
                if key
                else (ctx.index.table("project", "optional-dependencies").header_start,) * 2
            )
            yield ManifestEmission(
                span,
                message=f"optional dependency `{name}` looks like a development group; PEP 735 `[dependency-groups]` (pip >= 25.1, uv) keeps it out of the published metadata",
                scope_chain=f"project.optional-dependencies.{name}",
            )


def uv_dev_dependencies(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    table = ctx.index.table("tool", "uv", "dev-dependencies")
    if table is None:
        return
    yield ManifestEmission(
        (table.header_start, table.header_end),
        message="`[tool.uv.dev-dependencies]` is deprecated; use PEP 735 `[dependency-groups]` (uv >= 0.4.27)",
        scope_chain="tool.uv.dev-dependencies",
    )


def classifiers_missing_python(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    """Framework flavors override this with a Python-support matrix (see ``fastapi_modernize``/``django_modernize``)."""
    return
    yield  # pragma: no cover


def _req_name(raw: str) -> str:
    req = parse_requirement(raw)
    return (
        req.name
        if req is not None
        else normalize_name(re.split(r"[\[<>=!~ @;]", raw, maxsplit=1)[0])
    )


def python_floor_incompatible(ctx: ManifestContext) -> Iterable[ManifestEmission]:
    return
    yield  # pragma: no cover


DETECTORS = {
    "requires_python_missing": requires_python_missing,
    "classifiers_eol": classifiers_eol,
    "tool_target_mismatch": tool_target_mismatch,
    "license_spdx": license_spdx,
    "drop_wheel_build_requirement": drop_wheel_build_requirement,
    "legacy_build_backend": legacy_build_backend,
    "dependency_groups": dependency_groups,
    "uv_dev_dependencies": uv_dev_dependencies,
}
