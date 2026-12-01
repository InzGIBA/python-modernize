"""Minimal PEP 508 / PEP 503 parsing (no third-party dependencies).

Only what version discovery needs: the distribution name, extras, the version specifier
set, the environment marker, and direct-URL references.  Markers are kept as text and
never evaluated — a requirement such as ``tomli>=1.1.0; python_version < "3.11"`` is
still recorded, with its marker attached.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from python_modernize.engine.version import SpecifierSet

_NAME_RE = re.compile(r"^\s*(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*")
_EXTRAS_RE = re.compile(r"^\[\s*(?P<extras>[^\]]*)\]\s*")
_REQ_DIRECTIVE_PREFIXES = (
    "-r",
    "-c",
    "-e",
    "--requirement",
    "--constraint",
    "--editable",
    "-i",
    "-f",
    "--index-url",
    "--extra-index-url",
    "--no-index",
    "--find-links",
    "--trusted-host",
    "--pre",
    "--no-pre",
    "--require-hashes",
    "--no-deps",
    "--only-binary",
    "--no-binary",
    "--prefer-binary",
    "--require-virtualenv",
    "--use-feature",
    "--config-settings",
    "-Z",
    "--break-system-packages",
)

ReqSource = Literal["project", "optional", "build-system", "requirements", "lock", "installed"]


def normalize_name(name: str) -> str:
    """PEP 503 normalization: lowercase, runs of ``-``/``_``/``.`` collapse to ``-``."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True, slots=True)
class Requirement:
    raw_name: str
    specifier: SpecifierSet
    extras: tuple[str, ...] = ()
    marker: str | None = None
    url: str | None = None
    source: ReqSource = "project"
    origin: str | None = None  # file the requirement was read from

    @property
    def name(self) -> str:
        return normalize_name(self.raw_name)

    @property
    def pinned(self) -> str | None:
        """The exact version when the specifier is a single ``==`` (non-wildcard) clause."""
        clauses = self.specifier.clauses
        if len(clauses) == 1 and clauses[0].op in ("==", "===") and clauses[0].version is not None:
            return str(clauses[0].version)
        return None

    def __str__(self) -> str:
        text = self.raw_name
        if self.extras:
            text += f"[{','.join(self.extras)}]"
        if self.url:
            text += f" @ {self.url}"
        if not self.specifier.empty:
            text += str(self.specifier)
        if self.marker:
            text += f" ; {self.marker}"
        return text


def parse_requirement(
    line: str, *, source: ReqSource = "project", origin: str | None = None
) -> Requirement | None:
    """Parse one PEP 508 requirement line.  Returns ``None`` for blank lines and comments."""
    text = _strip_comment(line).strip()
    if not text:
        return None
    if text.startswith(_REQ_DIRECTIVE_PREFIXES) or text[:1] == "-":
        # ``-e git+https://...#egg=name`` / ``-r other.txt`` / ``--index-url ...``
        return None
    marker: str | None = None
    url: str | None = None
    # Split off the marker (first unquoted ``;``).
    semi = _find_unquoted(text, ";")
    if semi != -1:
        marker = text[semi + 1 :].strip() or None
        text = text[:semi].strip()
    # Direct reference: ``name @ url``.
    at = _find_unquoted(text, "@")
    if at != -1:
        url = text[at + 1 :].strip() or None
        text = text[:at].strip()
    m = _NAME_RE.match(text)
    if m is None:
        return None
    name = m.group("name")
    rest = text[m.end() :]
    extras: tuple[str, ...] = ()
    em = _EXTRAS_RE.match(rest)
    if em is not None:
        extras = tuple(
            normalize_name(e.strip()) for e in em.group("extras").split(",") if e.strip()
        )
        rest = rest[em.end() :]
    return Requirement(
        raw_name=name,
        specifier=SpecifierSet.parse(rest.strip()),
        extras=extras,
        marker=marker,
        url=url,
        source=source,
        origin=origin,
    )


def _strip_comment(line: str) -> str:
    """Drop a ``#`` comment that starts a line or follows whitespace (PEP 508 §file format)."""
    if line.startswith("#"):
        return ""
    for m in re.finditer(r"#", line):
        if m.start() == 0 or line[m.start() - 1] in " \t":
            return line[: m.start()]
    return line


def _find_unquoted(text: str, needle: str) -> int:
    quote: str | None = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == needle:
            return i
    return -1


def parse_requirements_text(text: str, *, origin: str | None = None) -> list[Requirement]:
    """Parse a ``requirements.txt`` body, joining backslash continuations and skipping directives."""
    joined = text.replace("\\\n", " ").replace("\\\r\n", " ")
    reqs: list[Requirement] = []
    for line in joined.splitlines():
        req = parse_requirement(line, source="requirements", origin=origin)
        if req is not None:
            reqs.append(req)
    return reqs


def installed_version(name: str) -> str | None:
    """Version of an installed distribution in the *running* interpreter, if any.

    The result is only meaningful when the tool runs inside the analyzed project's
    environment (``uv run python-modernize`` / ``pipx install`` into the venv); callers
    therefore treat it as an *unreliable* basis and cap autofix applicability.
    """
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None
