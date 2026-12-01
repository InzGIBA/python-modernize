"""Command-line entry for ``python -m xtask``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from python_modernize.engine.flavor import ToolFlavor


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="xtask", description="Maintainer tooling for *-modernize catalogs"
    )
    parser.add_argument(
        "--flavor",
        default="python",
        help="Flavor to operate on: python, fastapi, django (default: python)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    inv = sub.add_parser(
        "inventory", help="Regenerate catalog/inventory/*.toml and catalog/triage.toml"
    )
    inv.add_argument("--catalog", help="Catalog directory (default: the flavor's packaged catalog)")
    chk = sub.add_parser("check-catalog", help="Verify passports, detectors, triage, and fixtures")
    chk.add_argument("--rule", help="Check a single rule")
    chk.add_argument("--no-compile", action="store_true", help="Skip compiling fixtures")
    chk.add_argument("--allow-partial-triage", action="store_true")
    exp = sub.add_parser("export-ruff-candidates", help="Export C4 guidelines as Markdown")
    exp.add_argument("--out", help="Write to this path instead of stdout")
    st = sub.add_parser(
        "stress-ui", help="Stress every detector on the stdlib and pathological inputs"
    )
    st.add_argument("--max-ms", type=float, default=200.0)
    st.add_argument(
        "--no-stdlib", action="store_true", help="Skip the running interpreter's stdlib corpus"
    )
    bn = sub.add_parser("bench", help="Scanner throughput and context-efficiency measurements")
    bn.add_argument("--repeat", type=int, default=1, help="Average the scanner run over N passes")
    bn.add_argument("--limit", type=int, help="Scan only the first N stdlib files")
    bn.add_argument("--json", action="store_true", help="Machine-readable output")
    args = parser.parse_args(argv)

    flavor = _flavor(args.flavor)
    if args.command == "inventory":
        from xtask import inventory as inv_mod
        from xtask import triage_data as py_triage

        catalog_dir = Path(args.catalog) if args.catalog else _catalog_dir(flavor)
        data = inv_mod.data_module(flavor)
        written = inv_mod.write_inventories(catalog_dir, data)
        triage_path = catalog_dir / "triage.toml"
        classify = getattr(data, "classify", py_triage.classify)
        title = getattr(data, "TRIAGE_TITLE", "Python 3.8..=3.15")
        triage_path.write_text(
            inv_mod.render_triage(catalog_dir, classify, title), encoding="utf-8"
        )
        for path in written:
            print(f"wrote {path}")
        print(f"wrote {triage_path}")
        return 0
    if args.command == "check-catalog":
        from xtask import check

        return check.check_catalog(
            flavor,
            rule=args.rule,
            no_compile=args.no_compile,
            allow_partial_triage=args.allow_partial_triage,
        )
    if args.command == "export-ruff-candidates":
        from xtask import export

        return export.export_ruff_candidates(flavor, args.out)
    if args.command == "stress-ui":
        from xtask import stress

        return stress.stress_ui(flavor, max_ms=args.max_ms, python_stdlib=not args.no_stdlib)
    if args.command == "bench":
        from xtask import bench

        return bench.bench(flavor, repeat=args.repeat, limit=args.limit, as_json=args.json)
    return 2


def _flavor(name: str) -> ToolFlavor:
    if name == "python":
        from python_modernize.flavor import FLAVOR

        return FLAVOR
    if name == "fastapi":
        from fastapi_modernize.flavor import FLAVOR

        return FLAVOR
    if name == "django":
        from django_modernize.flavor import FLAVOR

        return FLAVOR
    raise SystemExit(f"unknown flavor `{name}`")


def _catalog_dir(flavor: ToolFlavor) -> Path:
    from importlib import resources

    return Path(str(resources.files(flavor.package) / flavor.catalog_subdir))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


def main_cli() -> int:
    return main(sys.argv[1:])
