"""``xtask stress-ui``: parser / engine stress testing on hostile and real-world inputs.

Runs every detector over (a) the running interpreter's whole standard library — thousands
of real files with every syntax level in use — and (b) synthetic pathological inputs (deep
nesting, huge literals, odd encodings).  Fails on any detector crash, any out-of-bounds or
misaligned span, or any single file exceeding ``--max-ms``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from python_modernize.engine.catalog import load_catalog
from python_modernize.engine.rule import registered_rules
from python_modernize.engine.scan import ScanTask, scan_python_file
from python_modernize.engine.version import Version


def _synthetic_sources() -> list[tuple[str, str]]:
    return [
        ("deep_parens.py", "x = " + "(" * 900 + "1" + ")" * 900 + "\n"),
        ("deep_list.py", "x = " + "[" * 700 + "]" * 700 + "\n"),
        (
            "deep_if.py",
            "".join(f"{'    ' * i}if x{i}:\n" for i in range(300)) + f"{'    ' * 300}pass\n",
        ),
        ("huge_literal.py", "x = [" + ", ".join(str(i) for i in range(60000)) + "]\n"),
        ("long_call.py", "f(" + ", ".join(f"a{i}" for i in range(2000)) + ")\n"),
        ("bom_crlf.py", "\ufeffx = 1  # noqa\r\ny = 'ünïcödé'\r\n"),
        ("mixed_enc.py", "# -*- coding: latin-1 -*-\nx = 'caf\xe9'\n"),
        (
            "typing_torture.py",
            "from typing import *\nx: Optional[Union[List[Dict[str, Any]], Tuple[int, ...]]] = None\n",
        ),
        (
            "many_strings.py",
            "\n".join(f"s{i} = '{'#' * 3} not a comment {i}'" for i in range(2000)) + "\n",
        ),
    ]


def stress_ui(
    flavor, *, max_ms: float = 200.0, python_stdlib: bool = True, report: bool = True
) -> int:
    catalog = load_catalog(flavor)
    rules = registered_rules(flavor.package)
    metas = {m.id: m for m in catalog.entries.values() if m.track.value == "ast"}
    root = (
        Path(sys.base_prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    )
    files: list[Path] = []
    if python_stdlib and root.is_dir():
        files = [
            p
            for p in root.rglob("*.py")
            if "test" not in p.parts and p.stat().st_size <= 2 * 1024 * 1024
        ]
    with _tmp_project() as tmp:
        for name, text in _synthetic_sources():
            path = tmp / name
            path.write_text(text, encoding="utf-8")
            files.append(path)
        from python_modernize.engine.discovery import DiscoveryOptions, ProjectModel

        project = ProjectModel.discover(
            flavor, DiscoveryOptions(cwd=tmp, assume_versions={"python": Version((3, 15))})
        )
        pkg = project.package_for(tmp)
        timings: list[float] = []
        failures: list[str] = []
        scanned = 0
        for path in files:
            task = ScanTask(
                path=path,
                rel_path=path.name,
                package=pkg,
                flavor=flavor,
                rules=rules,
                metas=metas,
                supersedes=catalog.supersedes_closure,
                ignored_lint_codes=frozenset(),
            )
            started = time.perf_counter()
            result = scan_python_file(task)
            elapsed = (time.perf_counter() - started) * 1000
            if result.rule_errors:
                failures.extend(result.rule_errors)
            if result.stats.files_with_parse_errors:
                continue
            scanned += 1
            timings.append(elapsed)
            if elapsed > max_ms:
                failures.append(f"{path.name} took {elapsed:.1f} ms (> {max_ms} ms)")
            text = result.context.source if result.context else ""
            for f in result.findings:
                if not (0 <= f.start <= f.end <= len(text)) or f.start_line < 1 or f.start_col < 1:
                    failures.append(
                        f"{path.name}: finding {f.rule_id} has invalid span {f.start}..{f.end}"
                    )
                    break
        timings.sort()
        if report:
            p50 = timings[len(timings) // 2] if timings else 0
            p99 = timings[int(len(timings) * 0.99)] if timings else 0
            print(
                f"stress-ui: files_scanned={scanned} p50_file_ms={p50:.2f} p99_file_ms={p99:.2f} "
                f"max_file_ms={timings[-1] if timings else 0:.2f} failures={len(failures)}"
            )
        for failure in failures[:20]:
            print(f"error: {failure}")
        return 1 if failures else 0


class _tmp_project:
    def __init__(self) -> None:
        import tempfile

        self._tmp = tempfile.TemporaryDirectory(prefix="pm-stress-")

    def __enter__(self) -> Path:
        root = Path(self._tmp.name)
        (root / "pyproject.toml").write_text(
            '[project]\nname = "stress"\nversion = "0"\n', encoding="utf-8"
        )
        return root

    def __exit__(self, *exc) -> None:
        self._tmp.cleanup()
