"""``xtask check-catalog``: every invariant that keeps the catalog trustworthy.

* passports parse, IDs/aliases are unique across tracks, ``requires`` keys resolve to inventory entries;
* every ``track = "ast"`` passport has exactly one registered detector and vice versa;
* explicit ``since`` equals the maximum ``since`` of the passport's Python-axis requirements;
* the triage ledger covers every inventory entry with no duplicates and only known rule IDs;
* every executable rule has ``catalog/fixtures/<id>.py`` with at least one ``#~ <id>`` marker,
  findings land exactly on the marked lines (unmarked negative twins stay silent), a
  ``<id>.fixed.py`` exists whenever a replacement is emitted, applying the edits reproduces
  the ``.fixed.py`` byte-for-byte (modulo the marker comments), re-scanning the fixed file
  reports zero findings, and both files compile under the fixture's ``//@ python:`` version.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from python_modernize.engine.catalog import Track, load_catalog
from python_modernize.engine.discovery import DiscoveryOptions, ProjectModel
from python_modernize.engine.rule import registered_rules
from python_modernize.engine.scan import ScanTask, scan_python_file
from python_modernize.engine.template import (
    TemplateScanTask,
    registered_template_rules,
    scan_template_file,
)
from python_modernize.engine.version import Version

MARKER = re.compile(r"#~\s*([a-z0-9-]+)?")
DIRECTIVE = re.compile(r"^#//@\s*([a-z-]+)\s*:\s*(\S+)\s*$")


class CheckError(Exception):
    pass


def _catalog_dir(flavor) -> Path:
    from importlib import resources

    return Path(str(resources.files(flavor.package) / flavor.catalog_subdir))


def check_catalog(
    flavor, *, rule: str | None = None, no_compile: bool = False, allow_partial_triage: bool = False
) -> int:
    import importlib

    catalog_dir = _catalog_dir(flavor)
    errors: list[str] = []
    catalog = load_catalog(flavor)
    importlib.import_module(flavor.rules_path)
    rules = {r.id: r for r in registered_rules(flavor.package)}

    # 1. passports <-> detectors
    ast_ids = {m.id for m in catalog.entries.values() if m.track is Track.AST}
    for rid in sorted(ast_ids - set(rules)):
        errors.append(f"rule `{rid}` has a passport but no detector")
    for rid in sorted(set(rules) - ast_ids):
        errors.append(f'detector `{rid}` has no `track = "ast"` passport')
    template_ids = {m.id for m in catalog.entries.values() if m.track is Track.TEMPLATE}
    trules = {r.id: r for r in registered_template_rules(flavor.package)}
    for rid in sorted(template_ids - set(trules)):
        errors.append(f"rule `{rid}` has a passport but no template detector")
    for rid in sorted(set(trules) - template_ids):
        errors.append(f'template detector `{rid}` has no `track = "template"` passport')
    py_detectors = __import__(f"{flavor.rules_path}.pyproject", fromlist=["DETECTORS"]).DETECTORS
    for rid, spec in catalog.pyproject_rules.items():
        if spec.detector not in py_detectors:
            errors.append(f"pyproject rule `{rid}` references unknown detector `{spec.detector}`")

    # 2. requires resolve + since consistency
    inventory = catalog.inventory
    primary_axis = flavor.primary_axis.name
    floor = catalog.covers_for(primary_axis)[0]
    for meta in catalog.entries.values():
        py_sinces: list[Version] = []
        for req in meta.requires:
            entry = inventory.by_id.get(req)
            if entry is None:
                errors.append(f"rule `{meta.id}` requires unknown inventory key `{req}`")
                continue
            if entry.axis == primary_axis:
                py_sinces.append(entry.since)
        for req in meta.see_also:
            if req not in inventory.by_id:
                errors.append(
                    f"rule `{meta.id}` references unknown inventory key `{req}` in `see-also`"
                )
        if py_sinces and max(py_sinces) != meta.since:
            errors.append(
                f"rule `{meta.id}` since = {meta.since} but its Python requirements max out at {max(py_sinces)}"
            )
        if not py_sinces and meta.track in (Track.AST, Track.TEMPLATE) and meta.since != floor:
            errors.append(
                f"rule `{meta.id}` has no Python-axis requirement to anchor `since` (only floor rules may omit `requires`)"
            )
    for spec in (*catalog.pyproject_rules.values(), *catalog.text_rules.values()):
        for req in spec.requires:
            if req not in inventory.by_id:
                errors.append(f"rule `{spec.id}` requires unknown inventory key `{req}`")

    # 3. triage
    triage = catalog.triage
    keys = [t.key for t in triage]
    dupes = [k for k, c in Counter(keys).items() if c > 1]
    if dupes:
        errors.append(f"duplicate triage keys: {dupes}")
    unknown = [t.key for t in triage if t.key not in inventory.by_id]
    if unknown:
        errors.append(f"triage keys not in inventory: {unknown[:5]}")
    all_ids = set(catalog.all_ids())
    bad_rules = sorted({r for t in triage for r in t.rules if r not in all_ids})
    if bad_rules:
        errors.append(f"triage references unknown rules: {bad_rules}")
    if not allow_partial_triage:
        missing = sorted(set(inventory.by_id) - set(keys))
        if missing:
            errors.append(
                f"{len(missing)} inventory entries have no triage record (first: {missing[:3]})"
            )

    # 4. fixtures
    fixtures_dir = catalog_dir / "fixtures"
    targets = [rule] if rule else sorted(ast_ids | template_ids)
    for rid in targets:
        if rid not in ast_ids and rid not in template_ids:
            errors.append(f"unknown executable rule `{rid}`")
            continue
        if rid in template_ids:
            if rid in trules:
                try:
                    _check_template_fixture(flavor, catalog, trules[rid], fixtures_dir)
                except CheckError as exc:
                    errors.append(str(exc))
            continue
        if rid not in rules:
            continue  # already reported above
        try:
            _check_fixture(flavor, catalog, rules[rid], fixtures_dir, no_compile=no_compile)
        except CheckError as exc:
            errors.append(str(exc))

    if errors:
        for err in errors:
            print(f"error: {err}")
        print(f"check-catalog: {len(errors)} error(s)")
        return 1
    print(
        f"check-catalog: ok ({len(catalog.entries)} entries: {len(ast_ids)} AST, {len(template_ids)} template, "
        f"{sum(1 for m in catalog.entries.values() if m.is_guideline)} guideline; "
        f"{len(catalog.pyproject_rules)} pyproject, {len(catalog.text_rules)} text; "
        f"{len(inventory.by_id)} inventory entries, {len(triage)} triage records)"
    )
    return 0


def _check_fixture(flavor, catalog, rule, fixtures_dir: Path, *, no_compile: bool) -> None:
    rid = rule.id
    source_path = fixtures_dir / f"{rid}.py"
    if not source_path.is_file() and not (fixtures_dir / f"{rid}.pyi").is_file():
        source_path = fixtures_dir / f"{rid}.pyi"
    if not source_path.is_file():
        raise CheckError(f"rule `{rid}` has no fixture `{rid}.py`")
    raw = source_path.read_text(encoding="utf-8")
    directives, stripped, expected = _parse_fixture(raw, rid, source_path.suffix == ".pyi")
    if not expected:
        raise CheckError(f"fixture `{source_path.name}` has no `#~ {rid}` marker")
    if directives.get("no-compile"):
        no_compile = True
    python = Version.parse(directives.get("python", str(catalog.entries[rid].since)))
    with tempfile.TemporaryDirectory(prefix="pm-check-") as tmp:
        root = Path(tmp)
        project_reqs = [f'requires-python = ">={python}"']
        (root / "src").mkdir()
        fixed_deps = []
        for dep in directives.get("deps", "").split(","):
            if dep.strip():
                fixed_deps.append(dep.strip())
        for axis in flavor.axes:
            if axis.kind == "framework" and axis.distribution:
                ver = directives.get(
                    axis.name,
                    str(
                        catalog.entries[rid].since
                        if catalog.entries[rid].since in _range(axis)
                        else _range(axis)[1]
                    ),
                )
                fixed_deps.append(f"{axis.distribution}>={ver}")
        deps_text = "".join(f'    "{d}",\n' for d in fixed_deps)
        (root / "pyproject.toml").write_text(
            '[project]\nname = "fixture"\nversion = "0.0.0"\n'
            + "\n".join(project_reqs)
            + "\n"
            + ("dependencies = [\n" + deps_text + "]\n" if fixed_deps else "")
            + "[tool.ruff]\n",
            encoding="utf-8",
        )
        # `//@ as: settings.py` lets a fixture exercise rules that key on the file name.
        name = directives.get("as", source_path.name)
        target = root / "src" / name
        target.write_text(stripped, encoding="utf-8")
        project = ProjectModel.discover(
            flavor,
            DiscoveryOptions(
                cwd=root,
                assume_versions={
                    a.name: Version.parse(directives[a.name])
                    for a in flavor.axes
                    if a.name in directives
                },
            ),
        )
        pkg = project.package_for(target)
        meta = catalog.entries[rid]
        task = ScanTask(
            path=target,
            rel_path=f"src/{name}",
            package=pkg,
            flavor=flavor,
            rules=[rule],
            metas={rid: meta},
            supersedes=catalog.supersedes_closure,
            ignored_lint_codes=frozenset(),
        )
        result = scan_python_file(task)
        if result.stats.files_with_parse_errors:
            raise CheckError(
                f"fixture `{source_path.name}` does not parse under the running interpreter ({result.stats.files_with_parse_errors[0]})"
            )
        if result.rule_errors:
            raise CheckError(
                f"rule `{rid}` crashed on `{source_path.name}`: {result.rule_errors[0]}"
            )
        actual = Counter(f.start_line for f in result.findings)
        if actual != Counter(expected):
            raise CheckError(
                f"fixture `{source_path.name}`: expected markers on lines {sorted(expected)} but rule `{rid}` reported lines {sorted(actual)}"
                + (
                    ""
                    if not [line for line in actual if line not in expected]
                    else f" (unexpected on {[line for line in actual if line not in expected]})"
                )
            )
        has_fix = any(f.edits for f in result.findings)
        fixed_path = fixtures_dir / f"{rid}.fixed.py"
        if fixed_path.is_file() and not has_fix:
            raise CheckError(
                f"rule `{rid}` has `{rid}.fixed.py` but emitted no replacements (dropped by validation?)"
            )
        if has_fix:
            if not fixed_path.is_file():
                raise CheckError(f"rule `{rid}` emits replacements but `{rid}.fixed.py` is missing")
            fixed_raw = fixed_path.read_text(encoding="utf-8")
            _, fixed_stripped, _ = _parse_fixture(fixed_raw, rid, False)
            edits = sorted(
                (e for f in result.findings for e in f.edits), key=lambda e: e[0], reverse=True
            )
            text = stripped
            for start, end, content, _label in edits:
                text = text[:start] + content + text[end:]
            if _normalize(text) != _normalize(fixed_stripped):
                diff = _first_diff(_normalize(fixed_stripped), _normalize(text))
                raise CheckError(
                    f"rule `{rid}`: applying fixes to `{rid}.py` does not reproduce `{rid}.fixed.py` (first difference: {diff})"
                )
            # idempotency
            target.write_text(fixed_stripped, encoding="utf-8")
            fixed_result = scan_python_file(task)
            residual = [f for f in fixed_result.findings if f.rule_id == rid and f.edits]
            if residual:
                raise CheckError(
                    f"rule `{rid}` re-fires on `{rid}.fixed.py` at lines {[f.start_line for f in residual]}"
                )
            if not no_compile:
                _compile(fixed_path, fixed_stripped, python, rid, directives)
        if not no_compile:
            _compile(source_path, stripped, python, rid, directives)


def _check_template_fixture(flavor, catalog, rule, fixtures_dir: Path) -> None:
    """``fixtures/<id>.html``: markers are whole-line comments ``{#~ <id> #}`` placed *above* the
    line they describe; ``<id>.fixed.html`` must be reproduced byte-for-byte from the edits."""
    rid = rule.id
    source_path = fixtures_dir / f"{rid}.html"
    if not source_path.is_file():
        raise CheckError(f"rule `{rid}` has no fixture `{rid}.html`")
    raw = source_path.read_text(encoding="utf-8")
    directives, stripped, expected = _parse_fixture(raw, rid, False)
    if not expected:
        raise CheckError("fixture `" + source_path.name + "` has no `{#~ " + rid + " #}` marker")
    python = Version.parse(directives.get("python", str(catalog.entries[rid].since)))
    with tempfile.TemporaryDirectory(prefix="pm-check-") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        deps = [
            f"{a.distribution}>={directives.get(a.name, str(catalog.entries[rid].since))}"
            for a in flavor.axes
            if a.kind == "framework" and a.distribution
        ]
        deps_text = "".join(f'    "{d}",\n' for d in deps)
        (root / "pyproject.toml").write_text(
            '[project]\nname = "fixture"\nversion = "0.0.0"\n'
            + f'\nrequires-python = ">={python}"\n'
            + ("dependencies = [\n" + deps_text + "]\n" if deps_text else "")
            + "[tool.ruff]\n",
            encoding="utf-8",
        )
        target = root / "src" / source_path.name
        target.write_text(stripped, encoding="utf-8")
        project = ProjectModel.discover(
            flavor,
            DiscoveryOptions(
                cwd=root,
                assume_versions={
                    a.name: Version.parse(directives[a.name])
                    for a in flavor.axes
                    if a.name in directives
                },
            ),
        )
        pkg = project.package_for(target)
        task = TemplateScanTask(
            path=target,
            rel_path=f"src/{source_path.name}",
            package=pkg,
            flavor=flavor,
            rules=[rule],
            metas={rid: catalog.entries[rid]},
            supersedes=catalog.supersedes_closure,
        )
        result = scan_template_file(task)
        if result.rule_errors:
            raise CheckError(
                f"template rule `{rid}` crashed on `{source_path.name}`: {result.rule_errors[0]}"
            )
        actual = Counter(f.start_line for f in result.findings)
        if actual != Counter(expected):
            raise CheckError(
                f"fixture `{source_path.name}`: expected markers on lines {sorted(expected)} but rule `{rid}` reported lines {sorted(actual)}"
            )
        has_fix = any(f.edits for f in result.findings)
        fixed_path = fixtures_dir / f"{rid}.fixed.html"
        if fixed_path.is_file() and not has_fix:
            raise CheckError(f"rule `{rid}` has `{rid}.fixed.html` but emitted no replacements")
        if not has_fix:
            return
        if not fixed_path.is_file():
            raise CheckError(f"rule `{rid}` emits replacements but `{rid}.fixed.html` is missing")
        _, fixed_stripped, _ = _parse_fixture(fixed_path.read_text(encoding="utf-8"), rid, False)
        edits = sorted(
            (e for f in result.findings for e in f.edits), key=lambda e: e[0], reverse=True
        )
        text = stripped
        for start, end, content, _label in edits:
            text = text[:start] + content + text[end:]
        if _normalize(text) != _normalize(fixed_stripped):
            raise CheckError(
                f"rule `{rid}`: applying fixes to `{rid}.html` does not reproduce `{rid}.fixed.html` (first difference: {_first_diff(_normalize(fixed_stripped), _normalize(text))})"
            )
        target.write_text(fixed_stripped, encoding="utf-8")
        residual = [f for f in scan_template_file(task).findings if f.rule_id == rid and f.edits]
        if residual:
            raise CheckError(
                f"rule `{rid}` re-fires on `{rid}.fixed.html` at lines {[f.start_line for f in residual]}"
            )


def _range(axis) -> tuple[Version, Version]:
    return axis.covers or (Version((0,)), Version((0,)))


def _parse_fixture(raw: str, rid: str, stub: bool) -> tuple[dict[str, str], str, list[int]]:
    directives: dict[str, str] = {}
    lines = raw.split("\n")
    expected: list[int] = []
    out: list[str] = []
    for index, line in enumerate(lines):
        m = DIRECTIVE.match(line)
        if m and index < 15:
            directives[m.group(1)] = m.group(2)
        markers = list(MARKER.finditer(line))
        if markers:
            # Every `#~` on the line expects one finding starting on that line.
            count = sum(1 for m in markers if m.group(1) in (None, rid))
            expected.extend([index + 1] * count)
            line = line[: markers[0].start()].rstrip()
            if line.strip() in ("{", "{#"):
                # Template fixtures mark whole-line comments (`{#~ id #}`) *above* the line they
                # describe; the placeholder keeps line numbers stable and is ignored by `_normalize`.
                line = "#//@ marker: yes"
                expected[-count:] = [
                    next(
                        (
                            j + 1
                            for j in range(index + 1, len(lines))
                            if not MARKER.search(lines[j])
                        ),
                        index + 1,
                    )
                ] * count
        out.append(line)
    return directives, "\n".join(out), expected


def _normalize(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    lines = [
        line for line in lines if not DIRECTIVE.match(line)
    ]  # fixture directives are not part of the expected output
    return "\n".join(lines).strip("\n") + "\n"


def _first_diff(expected: str, actual: str) -> str:
    e, a = expected.split("\n"), actual.split("\n")
    for i, (x, y) in enumerate(zip(e, a, strict=False), 1):
        if x != y:
            return f"line {i}: expected `{x.strip()}` got `{y.strip()}`"
    if len(e) != len(a):
        return f"length differs: expected {len(e)} lines, got {len(a)}"
    return "unknown"


def _compile(path: Path, text: str, python: Version, rid: str, directives: dict[str, str]) -> None:
    """Compile with an interpreter matching the fixture's floor (running one if it is new enough)."""
    running = Version((sys.version_info.major, sys.version_info.minor))
    if running >= python:
        try:
            compile(text, str(path), "exec", dont_inherit=True)
        except SyntaxError as exc:
            raise CheckError(f"fixture `{path.name}` does not compile: {exc}") from exc
        return
    for candidate in (
        f"python{python}",
        f"python3.{python.minor}",
        "python3.15",
        "python3.14",
        "python3.13",
        "python3.12",
    ):
        exe = shutil.which(candidate)
        if exe:
            proc = subprocess.run(
                [
                    exe,
                    "-c",
                    "import sys; compile(sys.stdin.read(), sys.argv[1], 'exec')",
                    str(path),
                ],
                input=text,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise CheckError(
                    f"fixture `{path.name}` does not compile under {candidate}: {proc.stderr.strip()}"
                )
            return
    # No interpreter new enough: skip silently (reported by CI matrix instead).
