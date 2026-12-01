"""Entry point for the ``python-modernize`` console script."""

from __future__ import annotations

import sys

from python_modernize.engine.app import run_cli
from python_modernize.flavor import FLAVOR


def main(argv: list[str] | None = None) -> int:
    return run_cli(FLAVOR, argv)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
