"""Version model shared by every ``*-modernize`` flavor.

A :class:`Version` is a release tuple such as ``(3, 12)`` (Python minor series) or
``(0, 118)`` / ``(4, 2)`` (framework releases).  Trailing zero components beyond the
second are normalized away, so ``0.118.0 == 0.118`` and ``3.10.0 == 3.10`` compare the
way humans expect — never the way string comparison does (``"3.9" > "3.10"``).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

_VERSION_RE = re.compile(r"^\s*v?(\d+(?:\.\d+)*)(?:[a-zA-Z.+_-].*)?\s*$")
_PY_TAG_RE = re.compile(r"^\s*(?:python|py|cp|pp)?\s*(\d)\.?(\d{1,2})(?:\.\d+)?\s*$", re.I)
_SPEC_RE = re.compile(r"^\s*(===|==|!=|<=|>=|~=|<|>)\s*([^\s,;]+)\s*$")

SpecifierOp = Literal[">=", "<=", ">", "<", "==", "!=", "~=", "===", "?="]


@dataclass(frozen=True, slots=True, order=True)
class Version:
    """A release version: a tuple of integers (pre-release / post-release suffixes are ignored)."""

    parts: tuple[int, ...]

    def __post_init__(self) -> None:
        if not self.parts:
            raise ValueError("Version requires at least one release component")

    # -- constructors -------------------------------------------------------------------
    @classmethod
    def parse(cls, raw: str | Version | tuple[int, ...]) -> Version:
        """Parse ``"3.10"``, ``"3.10.4"``, ``"0.118.0"``, ``"4.2rc1"``, ``"5.1.post1"``."""
        if isinstance(raw, Version):
            return raw
        if isinstance(raw, tuple):
            return cls(cls._normalize(tuple(int(p) for p in raw)))
        m = _VERSION_RE.match(raw)
        if m is None:
            raise ValueError(f"invalid version `{raw}`")
        return cls(cls._normalize(tuple(int(p) for p in m.group(1).split("."))))

    @staticmethod
    def _normalize(parts: tuple[int, ...]) -> tuple[int, ...]:
        if any(p < 0 for p in parts):
            raise ValueError("version components must be non-negative")
        trimmed = list(parts)
        while len(trimmed) > 2 and trimmed[-1] == 0:
            trimmed.pop()
        return tuple(trimmed)

    @classmethod
    def try_parse(cls, raw: str | None) -> Version | None:
        if raw is None:
            return None
        try:
            return cls.parse(raw)
        except ValueError:
            return None

    @classmethod
    def parse_py_tag(cls, raw: str) -> Version | None:
        """Parse ``"py310"`` / ``"py3.10"`` / ``"310"`` / ``"3.10"`` (ruff ``target-version`` style)."""
        m = _PY_TAG_RE.match(raw)
        if m is None:
            return None
        return cls((int(m.group(1)), int(m.group(2))))

    # -- views --------------------------------------------------------------------------
    @property
    def major(self) -> int:
        return self.parts[0]

    @property
    def minor(self) -> int:
        return self.parts[1] if len(self.parts) > 1 else 0

    def series(self, width: int = 2) -> Version:
        """The release *series*: ``(3, 12, 4)`` -> ``(3, 12)``; ``(0, 118)`` -> ``(0, 118)``."""
        return Version(self.parts[:width])

    def next_patch(self) -> Version:
        return Version((*self.parts[:-1], self.parts[-1] + 1))

    def __str__(self) -> str:
        return ".".join(str(p) for p in self.parts)

    def __format__(self, spec: str) -> str:
        return format(str(self), spec)


@dataclass(frozen=True, slots=True)
class SpecifierClause:
    op: SpecifierOp
    text: str
    version: Version | None  # ``None`` for wildcard / unparsable clauses
    wildcard: bool = False


@dataclass(frozen=True, slots=True)
class SpecifierSet:
    """A PEP 440 specifier set such as ``">=3.10,<4"`` or ``">=0.115"``."""

    clauses: tuple[SpecifierClause, ...]

    @classmethod
    def parse(cls, raw: str | None) -> SpecifierSet:
        clauses: list[SpecifierClause] = []
        for chunk in re.split(r"\s*,\s*", (raw or "").strip()):
            if not chunk:
                continue
            m = _SPEC_RE.match(chunk)
            if m is None:
                # A bare version (e.g. ``fastapi 0.118.0``) means ``==``.
                version = Version.try_parse(chunk)
                if version is None:
                    clauses.append(SpecifierClause("?", chunk, None))
                else:
                    clauses.append(SpecifierClause("==", chunk, version))
                continue
            op, text = m.group(1), m.group(2)
            wildcard = text.endswith(".*") or text == "*"
            version = None if wildcard else Version.try_parse(text)
            clauses.append(SpecifierClause(op, text, version, wildcard))  # type: ignore[arg-type]
        return cls(tuple(clauses))

    @property
    def empty(self) -> bool:
        return not self.clauses

    def __str__(self) -> str:
        return ",".join(c.op + c.text for c in self.clauses)

    def minimum(self, series: int = 2) -> Version | None:
        """The lowest version that satisfies every lower bound (upper bounds are ignored).

        ``>=3.10.4`` -> ``3.10`` (modernization idioms are per minor series); ``>3.9`` -> ``3.10``;
        ``~=0.116.1`` -> ``0.116``; ``==0.118.*`` -> ``0.118``.  Returns ``None`` when no bound is
        parsable (e.g. only ``<4`` or an unparsable clause), which callers treat as "unknown".
        """
        best: Version | None = None
        for clause in self.clauses:
            if clause.op not in (">=", ">", "==", "===", "~="):
                continue  # upper bounds (``<``, ``<=``, ``!=``) never raise the minimum
            if clause.version is None:
                if clause.wildcard and clause.op in ("==", "==="):
                    candidate = Version.try_parse(clause.text[:-2])
                    if candidate is not None:
                        candidate = candidate.series(series)
                        best = candidate if best is None else max(best, candidate)
                continue
            candidate = clause.version
            if clause.op == ">":
                candidate = candidate.next_patch()
            candidate = candidate.series(series)
            if best is None or candidate > best:
                best = candidate
        return best


def parse_requires_python(raw: str | None) -> Version | None:
    """Extract the minimum Python minor series from a ``requires-python`` / ``python_requires`` value."""
    return SpecifierSet.parse(raw).minimum(series=2)


def iter_versions(lo: Version, hi: Version) -> Iterator[Version]:
    """Yield ``lo`` and successive *minor series* up to ``hi`` (``3.9, 3.10, ..., 3.15``)."""
    cur = lo.series(2)
    while cur <= hi.series(2):
        yield cur
        cur = Version((cur.parts[0], cur.parts[1] + 1))
