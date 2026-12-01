"""``xtask bench``: scanner throughput and context-efficiency measurements.

* **Scanner** — wall-clock time to scan the running interpreter's whole standard library with
  every enabled detector of the flavor (single process): files/s and ms/file, plus the slowest
  files so regressions have a face.
* **Context efficiency** — bytes of the progressive-disclosure outputs an agent actually
  loads (`guidelines list --impact high --format compact`, the full `guidelines list`, the text
  report of a legacy project, one batched `explain`) versus the naive baseline of pasting every
  passport.  Bytes are converted to a rough token estimate (4 bytes / token) so the numbers can
  be compared with a model's context budget.

Run with ``uv run xtask bench`` (or ``uv run python -m xtask.bench``); ``--json`` prints
machine-readable output, ``--repeat N`` averages the scanner run.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from python_modernize.engine.app import run_cli
from python_modernize.engine.catalog import load_catalog
from python_modernize.engine.discovery import DiscoveryOptions, ProjectModel
from python_modernize.engine.rule import registered_rules
from python_modernize.engine.scan import ScanTask, scan_python_file
from python_modernize.engine.template import registered_template_rules

BYTES_PER_TOKEN = 4


class _Out:
    def __init__(self) -> None:
        self.chunks: list[str] = []

    def write(self, text: str) -> int:
        self.chunks.append(text)
        return len(text)

    def write_error(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        return None

    @property
    def text(self) -> str:
        return "".join(self.chunks)


class _Stdin:
    def read(self) -> str:
        return ""


def _stdlib_files() -> list[Path]:
    root = (
        Path(sys.base_prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    )
    if not root.is_dir():
        return []
    return [
        p
        for p in root.rglob("*.py")
        if "test" not in p.parts and p.stat().st_size <= 2 * 1024 * 1024
    ]


def bench_scanner(flavor, *, repeat: int = 1, limit: int | None = None) -> dict:
    catalog = load_catalog(flavor)
    import importlib

    importlib.import_module(flavor.rules_path)
    rules = registered_rules(flavor.package)
    template_rules = registered_template_rules(flavor.package)
    metas = {m.id: m for m in catalog.entries.values() if m.track.value in ("ast", "template")}
    files = _stdlib_files()
    if limit:
        files = files[:limit]
    with tempfile.TemporaryDirectory(prefix="pm-bench-") as tmp:
        root = Path(tmp)
        (root / "pyproject.toml").write_text(
            '[project]\nname = "bench"\nversion = "0.0.0"\nrequires-python = ">=3.8"\n[tool.ruff]\n',
            encoding="utf-8",
        )
        project = ProjectModel.discover(flavor, DiscoveryOptions(cwd=root))
        pkg = project.packages[0]
        tasks = [
            ScanTask(
                path=p,
                rel_path=str(p),
                package=pkg,
                flavor=flavor,
                rules=rules,
                metas=metas,
                supersedes=catalog.supersedes_closure,
                ignored_lint_codes=frozenset(),
            )
            for p in files
        ]
        runs: list[float] = []
        slowest: list[tuple[float, str]] = []
        findings = 0
        for _ in range(max(1, repeat)):
            slowest = []
            findings = 0
            started = time.perf_counter()
            for task in tasks:
                t0 = time.perf_counter()
                findings += len(scan_python_file(task).findings)
                elapsed = time.perf_counter() - t0
                if elapsed > 0.005:
                    slowest.append((elapsed, task.path.name))
            runs.append(time.perf_counter() - started)
        elapsed = min(runs)
        slowest.sort(reverse=True)
        return {
            "files": len(files),
            "bytes": sum(p.stat().st_size for p in files),
            "seconds": round(elapsed, 3),
            "files_per_second": round(len(files) / elapsed, 1) if elapsed else None,
            "ms_per_file": round(elapsed * 1000 / len(files), 3) if files else None,
            "mb_per_second": round(sum(p.stat().st_size for p in files) / 1e6 / elapsed, 1)
            if elapsed
            else None,
            "findings": findings,
            "rules": len(rules) + len(template_rules),
            "slowest": [(name, round(ms * 1000, 1)) for ms, name in slowest[:5]],
        }


def _run(flavor, args: list[str], cwd: Path) -> int:
    out = _Out()
    previous = Path.cwd()
    import os

    os.chdir(cwd)
    try:
        run_cli(flavor, args, stdin=_Stdin(), stdout=out)
    finally:
        os.chdir(previous)
    return len(out.text.encode("utf-8"))


def bench_context(flavor) -> dict:
    catalog_dir = _catalog_dir(flavor)
    with tempfile.TemporaryDirectory(prefix="pm-bench-ctx-") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        shutil.copytree(catalog_dir / "fixtures", root / "src" / "fixtures")
        (root / "pyproject.toml").write_text(
            '[project]\nname = "legacy"\nversion = "0.0.0"\nrequires-python = ">=3.9"\n[tool.ruff]\n',
            encoding="utf-8",
        )
        high = _run(flavor, ["guidelines", "list", "--impact", "high", "--format", "compact"], root)
        full = _run(flavor, ["guidelines", "list"], root)
        report = _run(flavor, [], root)
        metas = sorted(catalog_dir.glob("entries/*.toml"))
        explain_ids = [
            m.id for m in load_catalog(flavor).entries.values() if m.track.value == "ast"
        ][:8]
        explain = _run(flavor, ["explain", *explain_ids], root)
        baseline = sum(p.stat().st_size for p in metas)
        return {
            "guidelines_high_compact": high,
            "guidelines_full_text": full,
            "text_report_fixtures": report,
            "explain_batch_of_8": explain,
            "catalog_passports_bytes": baseline,
        }


def _catalog_dir(flavor) -> Path:
    from importlib import resources

    return Path(str(resources.files(flavor.package) / flavor.catalog_subdir))


def _tokens(n: int) -> int:
    return n // BYTES_PER_TOKEN


def bench(flavor, *, repeat: int = 1, limit: int | None = None, as_json: bool = False) -> int:
    scanner = bench_scanner(flavor, repeat=repeat, limit=limit)
    context = bench_context(flavor)
    if as_json:
        print(json.dumps({"scanner": scanner, "context": context}, indent=2))
        return 0
    print(f"{flavor.name} {flavor.version} — bench")
    print()
    print("scanner (stdlib, single process, all detectors enabled)")
    print(f"  files            {scanner['files']}")
    print(f"  rules            {scanner['rules']}")
    print(f"  seconds          {scanner['seconds']}")
    print(f"  files/s          {scanner['files_per_second']}")
    print(f"  ms/file          {scanner['ms_per_file']}")
    print(f"  MB/s             {scanner['mb_per_second']}")
    print(f"  findings         {scanner['findings']}")
    if scanner["slowest"]:
        print(
            "  slowest          " + ", ".join(f"{name} {ms} ms" for name, ms in scanner["slowest"])
        )
    print()
    print("context efficiency (bytes -> ~tokens at 4 bytes/token)")
    for key, value in context.items():
        print(f"  {key:<26} {value:>8} B  {_tokens(value):>6} tok")
    print(
        f"  compact index vs passports: {context['catalog_passports_bytes'] // max(1, context['guidelines_high_compact'])}x smaller"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="xtask.bench", description="Scanner and context-efficiency benchmark"
    )
    parser.add_argument("--flavor", default="python")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--limit", type=int, default=None, help="Scan only the first N stdlib files"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    from xtask.main import _flavor

    return bench(_flavor(args.flavor), repeat=args.repeat, limit=args.limit, as_json=args.json)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
