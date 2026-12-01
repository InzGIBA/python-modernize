"""Project-level Ruff configuration that suppresses findings (the ``[lints.clippy]`` analog).

When the project's ``pyproject.toml`` / ``ruff.toml`` / ``.ruff.toml`` ignores a Ruff rule
that a modernization rule maps to with ``relation = "same-fix"`` (``[tool.ruff.lint]
ignore = ["UP006"]`` or ``per-file-ignores``), the corresponding finding is suppressed —
the same way ``cargo-modernize`` honors ``[lints.clippy] allow``.  Only the project root
and package directories are consulted; nothing is executed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from python_modernize.engine.config import compile_glob, has_glob_chars
from python_modernize.engine.discovery import _read_toml

_ALL_CODES = "ALL"


@dataclass(frozen=True, slots=True)
class LinterIgnoreConfig:
    """Project-level Ruff ignores (``[tool.ruff.lint] ignore`` / ``per-file-ignores``)."""

    global_codes: frozenset[str]
    per_file: tuple[tuple[str, frozenset[str]], ...]

    def codes_for(self, rel_path: str) -> frozenset[str]:
        codes = set(self.global_codes)
        name = Path(rel_path).name
        for pattern, extra in self.per_file:
            if has_glob_chars(pattern):
                if compile_glob(pattern).match(rel_path) or compile_glob(pattern).match(name):
                    codes |= extra
            elif pattern == rel_path or name == pattern:
                codes |= extra
        return frozenset(codes)


def load_ruff_ignores(root: Path, pkg_dirs: list[Path]) -> LinterIgnoreConfig:
    global_codes: set[str] = set()
    per_file: list[tuple[str, frozenset[str]]] = []
    seen: set[Path] = set()
    for base in (root, *pkg_dirs):
        if base in seen:
            continue
        seen.add(base)
        for name in ("pyproject.toml", "ruff.toml", ".ruff.toml"):
            path = base / name
            if not path.is_file():
                continue
            data = _read_toml(path, [])
            if name == "pyproject.toml":
                tool = (
                    data.get("tool", {}).get("ruff", {})
                    if isinstance(data.get("tool"), dict)
                    else {}
                )
            else:
                tool = data
            if not isinstance(tool, dict):
                continue
            lint = tool.get("lint", tool)
            if not isinstance(lint, dict):
                continue
            codes: set[str] = set()
            for key in ("ignore", "extend-ignore"):
                for code in _codes(lint.get(key)):
                    codes.add(code.upper())
            if _ALL_CODES in codes:
                return LinterIgnoreConfig(frozenset({*codes, "*"}), tuple(per_file))  # type: ignore[arg-type]
            global_codes |= codes
            for pattern, ignored in (lint.get("per-file-ignores") or {}).items():
                if isinstance(pattern, str):
                    per_file.append((pattern, frozenset(c.upper() for c in _codes(ignored))))
            # Legacy ``[tool.ruff] ignore`` lives at the tool level when ``lint`` is absent.
            if lint is tool:
                global_codes |= {c.upper() for c in _codes(tool.get("ignore"))}
    return LinterIgnoreConfig(frozenset(global_codes), tuple(per_file))


def _codes(raw) -> list[str]:
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(c) for c in raw]
    return []
