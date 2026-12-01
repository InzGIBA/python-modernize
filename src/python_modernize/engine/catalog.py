"""Catalog bundle: rule passports, release inventories, triage ledger, and file-rule specs.

A *passport* (``catalog/entries/*.toml`` ``[[entry]]``) is the single source of truth for a
rule: its class (``c1`` exact / ``c3`` check / ``c4`` guideline-only), impact, the upstream
stabilizations it ``requires`` (``"<version>::<kind>::<feature>"`` keys that must resolve in
the release inventory), confidence, default state, behavioral differences, SemVer impact,
when to keep the old form, related Ruff lints, and before/after examples.  The executable
detectors in ``python_modernize.rules`` bind to passports 1:1 by ``id``.

Loading is strict: unknown keys, duplicate IDs, unresolved ``requires`` keys, or enum
values outside their domain raise :class:`CatalogError` immediately, so a malformed catalog
can never produce silently wrong findings.  Inventories and the triage ledger are loaded
lazily because the scanner itself only needs passports.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from enum import StrEnum
from importlib import resources
from typing import Literal

from python_modernize.engine.errors import CatalogError
from python_modernize.engine.flavor import ToolFlavor
from python_modernize.engine.version import Version


class RuleClass(StrEnum):
    C1 = "c1"
    C2 = "c2"
    C3 = "c3"
    C4 = "c4"

    @property
    def label(self) -> str:
        return self.value.upper()


class RuleImpact(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return {"high": 3, "medium": 2, "low": 1}[self.value]


class Confidence(StrEnum):
    EXACT = "exact"
    CHECK = "check"

    @property
    def rank(self) -> int:
        return 2 if self is Confidence.EXACT else 1


class RuleStatus(StrEnum):
    STABLE = "stable"
    PREVIEW = "preview"


class RuleDefault(StrEnum):
    ON = "on"
    OFF = "off"


class SemverImpact(StrEnum):
    NONE = "none"
    BREAKING = "breaking"
    COMMITMENT = "commitment"


class Track(StrEnum):
    AST = "ast"
    TEMPLATE = "template"
    PYPROJECT = "pyproject"
    TEXT = "text"
    GUIDELINE = "guideline-only"


class Applicability(StrEnum):
    MACHINE = "MachineApplicable"
    MAYBE = "MaybeIncorrect"
    PLACEHOLDERS = "HasPlaceholders"
    UNSPECIFIED = "Unspecified"

    @property
    def rank(self) -> int:
        return {Applicability.MACHINE: 0, Applicability.MAYBE: 1, Applicability.PLACEHOLDERS: 2}[
            self
        ]

    @property
    def fix_label(self) -> str:
        """Ruff-style fix applicability label used in JSON output."""
        return {Applicability.MACHINE: "safe", Applicability.MAYBE: "unsafe"}.get(
            self, "display_only"
        )


DIAGNOSTIC_ONLY = "DiagnosticOnly"


class VerifiedBy(StrEnum):
    BUILD = "build"
    READING = "reading"


RuffRelation = Literal["same-fix", "risk"]

_ENTRY_KEYS = frozenset(
    {
        "id",
        "aliases",
        "class",
        "impact",
        "track",
        "since",
        "py-since",
        "summary",
        "message",
        "requires",
        "see-also",
        "requires-dependency",
        "supersedes",
        "check",
        "annotation",
        "backport",
        "confidence",
        "status",
        "default",
        "earned",
        "behavior",
        "semver",
        "keep-when",
        "verified-by",
        "ruff-lint",
        "ruff-candidate-note",
        "pylint",
        "before-example",
        "after-example",
    }
)
_BEHAVIOR_AXES = ("evaluation", "evaluation-count", "exceptions", "type-checking", "runtime")


@dataclass(frozen=True, slots=True)
class Behavior:
    """Structured behavioral differences between the legacy and modern forms."""

    evaluation: str
    evaluation_count: str
    exceptions: str
    type_checking: str
    runtime: str

    @classmethod
    def parse(cls, raw: dict, where: str) -> Behavior:
        missing = [k for k in _BEHAVIOR_AXES if k not in raw]
        unknown = [k for k in raw if k not in _BEHAVIOR_AXES]
        if missing or unknown:
            raise CatalogError(
                f"{where}: behavior table must have exactly {_BEHAVIOR_AXES} "
                f"(missing: {missing or 'none'}; unknown: {unknown or 'none'})"
            )
        return cls(
            evaluation=str(raw["evaluation"]),
            evaluation_count=str(raw["evaluation-count"]),
            exceptions=str(raw["exceptions"]),
            type_checking=str(raw["type-checking"]),
            runtime=str(raw["runtime"]),
        )


@dataclass(frozen=True, slots=True)
class RuffLint:
    name: str
    relation: RuffRelation

    @property
    def code(self) -> str:
        """Normalized Ruff code (``UP033``) — Ruff lint names are case-insensitive in config."""
        return self.name.strip().upper()


@dataclass(frozen=True, slots=True)
class RuleMeta:
    id: str
    cls: RuleClass
    impact: RuleImpact
    track: Track
    since: Version
    summary: str
    message: str
    requires: tuple[str, ...]
    py_since: Version | None = None  # framework flavors: minimum Python this rule's fix needs
    aliases: tuple[str, ...] = ()
    see_also: tuple[str, ...] = ()
    requires_dependency: str | None = None
    supersedes: tuple[str, ...] = ()
    check: str | None = None
    annotation: bool = False
    backport: str | None = None
    confidence: Confidence = Confidence.CHECK
    status: RuleStatus = RuleStatus.STABLE
    default: RuleDefault = RuleDefault.ON
    earned: Applicability | None = None
    behavior: Behavior | None = None
    semver: SemverImpact = SemverImpact.NONE
    keep_when: str | None = None
    verified_by: VerifiedBy | None = None
    ruff_lints: tuple[RuffLint, ...] = ()
    ruff_candidate_note: str | None = None
    pylint: tuple[str, ...] = ()
    before_example: str | None = None
    after_example: str | None = None
    source: str = ""

    @property
    def same_fix_ruff_lints(self) -> tuple[RuffLint, ...]:
        return tuple(lint for lint in self.ruff_lints if lint.relation == "same-fix")

    @property
    def is_executable(self) -> bool:
        return self.track is not Track.GUIDELINE

    @property
    def is_guideline(self) -> bool:
        return self.track is Track.GUIDELINE

    @property
    def display_track(self) -> str:
        return self.track.value


@dataclass(frozen=True, slots=True)
class PyprojectRule:
    """Structural ``pyproject.toml`` rule evaluated over lossless key spans (``pyproject_rules``)."""

    id: str
    since: Version
    detector: str
    summary: str
    confidence: Confidence
    status: RuleStatus
    default: RuleDefault
    earned: Applicability | None
    behavior: Behavior | None
    semver: SemverImpact
    keep_when: str | None
    explanation: str | None
    check_message: str | None
    verified_by: VerifiedBy | None
    requires: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TextRule:
    """Regex rule over CI workflows, Dockerfiles, scripts, and docs (``text_rules``)."""

    id: str
    since: Version
    summary: str
    confidence: Confidence
    status: RuleStatus
    default: RuleDefault
    keep_when: str | None
    explanation: str | None
    check_message: str | None
    verified_by: VerifiedBy | None
    files: tuple[str, ...]
    pattern: str
    replacement: str | None
    exclude_files: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    behavior: Behavior | None = None
    earned: Applicability | None = None
    semver: SemverImpact = SemverImpact.NONE


# ----------------------------------------------------------------------------------------
# Inventory & triage (lazy)
# ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InventoryItem:
    item_kind: str
    paths: tuple[str, ...]
    signature: str | None
    docs_url: str | None
    module: str | None = None


@dataclass(frozen=True, slots=True)
class InventoryEntry:
    id: str
    kind: str
    feature: str | None
    since: Version
    axis: str
    summary: str | None
    docs_url: str | None
    items: tuple[InventoryItem, ...]
    removed_in: Version | None = None
    reference: str | None = None


@dataclass(frozen=True, slots=True)
class TriageEntry:
    key: str
    since: Version
    outcome: str
    rules: tuple[str, ...]
    reason: str | None
    checked_sources: tuple[str, ...]


TRIAGE_OUTCOMES = ("rule", "no-old-form", "needs-types", "ecosystem-package", "out-of-scope")


@dataclass(slots=True)
class Inventory:
    by_id: dict[str, InventoryEntry]
    covers: dict[str, tuple[Version, Version]]  # axis -> (lo, hi)


# ----------------------------------------------------------------------------------------
# Bundle
# ----------------------------------------------------------------------------------------


@dataclass(slots=True)
class CatalogBundle:
    flavor: ToolFlavor
    entries: dict[str, RuleMeta]
    aliases: dict[str, str]
    pyproject_rules: dict[str, PyprojectRule]
    text_rules: dict[str, TextRule]
    covers: dict[str, tuple[Version, Version]]
    supersedes_closure: dict[str, frozenset[str]] = field(default_factory=dict, init=False)
    _inventory: Inventory | None = field(default=None, init=False)
    _triage: list[TriageEntry] | None = field(default=None, init=False)

    # -- lookup --------------------------------------------------------------------------
    def lookup(self, rule_id: str) -> RuleMeta | None:
        meta = self.entries.get(rule_id)
        if meta is None:
            canonical = self.aliases.get(rule_id)
            if canonical is not None:
                meta = self.entries.get(canonical)
        return meta

    def require(self, rule_id: str) -> RuleMeta:
        meta = self.lookup(rule_id)
        if meta is None:
            raise CatalogError(f"unknown rule `{rule_id}` in active catalog")
        return meta

    def has_rule(self, rule_id: str) -> bool:
        return rule_id in self.entries or rule_id in self.aliases

    def canonical(self, rule_id: str) -> str:
        meta = self.lookup(rule_id)
        if meta is None:
            raise CatalogError(f"unknown rule `{rule_id}` in active catalog")
        return meta.id

    def all_ids(self) -> list[str]:
        """Every rule id across tracks (AST, pyproject, text)."""
        return [*self.entries, *self.pyproject_rules, *self.text_rules]

    def covers_for(self, axis: str) -> tuple[Version, Version]:
        return self.covers.get(axis) or (Version((0,)), Version((0,)))

    def superseded_by(self, rule_id: str) -> frozenset[str]:
        return self.supersedes_closure.get(rule_id, frozenset())

    def rules_meta_sorted(self) -> list[RuleMeta]:
        return sorted(
            self.entries.values(),
            key=lambda m: (_desc(m.since), -m.impact.rank, m.id),
        )

    # -- lazy inventories ----------------------------------------------------------------
    @property
    def inventory(self) -> Inventory:
        inv = self._inventory
        if inv is None:
            inv = _load_inventory(self.flavor)
            self._inventory = inv
        return inv

    @property
    def triage(self) -> list[TriageEntry]:
        tri = self._triage
        if tri is None:
            tri = _load_triage(self.flavor)
            self._triage = tri
        return tri

    def fixtures(self) -> dict[str, str]:
        return _load_fixtures(self.flavor)


_BUNDLES: dict[tuple[str, str, str], CatalogBundle] = {}


def load_catalog(flavor: ToolFlavor) -> CatalogBundle:
    """Load (and memoize) the catalog of ``flavor`` for the current process."""
    key = (flavor.package, flavor.version, flavor.name)
    cached = _BUNDLES.get(key)
    if cached is not None:
        return cached
    root = resources.files(flavor.package) / flavor.catalog_subdir
    entries: dict[str, RuleMeta] = {}
    aliases: dict[str, str] = {}
    for name in _sorted_files(root / "entries", ".toml"):
        _parse_entries(root / "entries" / name, f"catalog/entries/{name}", entries, aliases)
    pyproject_rules = _parse_pyproject_rules(root / "pyproject-rules.toml")
    text_rules = _parse_text_rules(root / "text-rules.toml")
    _check_id_uniqueness(entries, pyproject_rules, text_rules)
    covers = _parse_covers(root / "inventory")
    for axis in flavor.axes:
        # A framework flavor's inventory only records its own axis; secondary axes (Python)
        # take the coverage declared on the axis itself so floor warnings stay accurate.
        if axis.covers is not None and axis.name not in covers:
            covers[axis.name] = axis.covers
    bundle = CatalogBundle(
        flavor=flavor,
        entries=entries,
        aliases=aliases,
        pyproject_rules=pyproject_rules,
        text_rules=text_rules,
        covers=covers,
    )
    _build_supersedes_closure(bundle, entries)
    _BUNDLES[key] = bundle
    return bundle


def _sorted_files(traversable, suffix: str) -> list[str]:
    return sorted(p.name for p in traversable.iterdir() if p.name.endswith(suffix))


def _read_text(traversable) -> str:
    return traversable.read_text(encoding="utf-8")


def _load_toml(traversable, where: str) -> dict:
    try:
        return tomllib.loads(_read_text(traversable))
    except tomllib.TOMLDecodeError as exc:
        raise CatalogError(f"{where}: {exc}") from exc
    except FileNotFoundError as exc:
        raise CatalogError(f"{where}: missing catalog file") from exc


def _check_keys(where: str, table: dict, allowed: frozenset[str]) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise CatalogError(f"{where}: unknown key(s) {unknown}")


def _enum(where: str, field_name: str, raw, enum_cls, default=None):
    if raw is None:
        if default is not None:
            return default
        raise CatalogError(f"{where}: missing required key `{field_name}`")
    try:
        return enum_cls(str(raw))
    except ValueError as exc:
        raise CatalogError(f"{where}: invalid `{field_name}` value `{raw}`") from exc


def _version(where: str, field_name: str, raw) -> Version:
    parsed = Version.try_parse(raw)
    if parsed is None:
        raise CatalogError(f"{where}: invalid `{field_name}` value `{raw!r}`")
    return parsed


def _str_list(where: str, field_name: str, raw) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise CatalogError(f"{where}: `{field_name}` must be an array of non-empty strings")
    return tuple(raw)


def _parse_entries(
    traversable, where: str, entries: dict[str, RuleMeta], aliases: dict[str, str]
) -> None:
    data = _load_toml(traversable, where)
    raw_entries = data.get("entry")
    if not isinstance(raw_entries, list):
        raise CatalogError(f"{where}: expected at least one `[[entry]]`")
    for index, raw in enumerate(raw_entries):
        loc = f"{where}[[entry]#{index}]"
        _check_keys(loc, raw, _ENTRY_KEYS)
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise CatalogError(f"{loc}: missing `id`")
        where_id = f"{where} `{rule_id}`"
        requires = _str_list(where_id, "requires", raw.get("requires"))
        see_also = _str_list(where_id, "see-also", raw.get("see-also"))
        for key in requires:
            if key.count("::") < 2:
                raise CatalogError(
                    f"{where_id}: `requires` key `{key}` must look like `<version>::<kind>::<feature>`"
                )
        summary = raw.get("summary")
        message = raw.get("message")
        if not isinstance(summary, str) or not summary.strip():
            raise CatalogError(f"{where_id}: missing `summary`")
        if not isinstance(message, str) or not message.strip():
            raise CatalogError(f"{where_id}: missing `message`")
        behavior_raw = raw.get("behavior", "none")
        if isinstance(behavior_raw, str):
            if behavior_raw != "none":
                raise CatalogError(
                    f'{where_id}: `behavior` string must be `"none"` or a 5-axis table'
                )
            behavior = None
        elif isinstance(behavior_raw, dict):
            behavior = Behavior.parse(behavior_raw, f"{where_id} [entry.behavior]")
        else:
            raise CatalogError(f'{where_id}: `behavior` must be `"none"` or a table')
        ruff_raw = raw.get("ruff-lint") or []
        if isinstance(ruff_raw, dict):
            ruff_raw = [ruff_raw]
        ruff_lints: list[RuffLint] = []
        for item in ruff_raw:
            if not isinstance(item, dict) or set(item) != {"name", "relation"}:
                raise CatalogError(
                    f"{where_id}: `ruff-lint` entries need exactly `name` and `relation`"
                )
            relation = item["relation"]
            if relation not in ("same-fix", "risk"):
                raise CatalogError(f"{where_id}: `ruff-lint.relation` must be `same-fix` or `risk`")
            ruff_lints.append(RuffLint(str(item["name"]), relation))
        track = _enum(where_id, "track", raw.get("track"), Track)
        cls = _enum(where_id, "class", raw.get("class"), RuleClass)
        if (track is Track.GUIDELINE) != (cls is RuleClass.C4):
            raise CatalogError(
                f'{where_id}: `c4` requires `track = "guideline-only"` and vice versa'
            )
        earned_raw = raw.get("earned")
        earned = (
            None if earned_raw is None else _enum(where_id, "earned", earned_raw, Applicability)
        )
        if earned is not None and behavior is not None:
            raise CatalogError(f'{where_id}: `earned` fixes require `behavior = "none"`')
        if (
            cls is RuleClass.C1
            and _enum(where_id, "confidence", raw.get("confidence"), Confidence)
            is not Confidence.EXACT
        ):
            raise CatalogError(f'{where_id}: `c1` rules must have `confidence = "exact"`')
        meta = RuleMeta(
            id=rule_id,
            aliases=_str_list(where_id, "aliases", raw.get("aliases")),
            cls=cls,
            impact=_enum(where_id, "impact", raw.get("impact"), RuleImpact),
            track=track,
            since=_version(where_id, "since", raw.get("since")),
            summary=summary.strip(),
            message=message.strip(),
            requires=requires,
            py_since=_version(where_id, "py-since", raw["py-since"])
            if raw.get("py-since") is not None
            else None,
            see_also=see_also,
            requires_dependency=(raw.get("requires-dependency") or None),
            supersedes=_str_list(where_id, "supersedes", raw.get("supersedes")),
            check=(raw.get("check") or None),
            annotation=bool(raw.get("annotation", False)),
            backport=(raw.get("backport") or None),
            confidence=_enum(where_id, "confidence", raw.get("confidence"), Confidence),
            status=_enum(where_id, "status", raw.get("status"), RuleStatus),
            default=_enum(where_id, "default", raw.get("default"), RuleDefault),
            earned=earned,
            behavior=behavior,
            semver=_enum(where_id, "semver", raw.get("semver"), SemverImpact),
            keep_when=(raw.get("keep-when") or None),
            verified_by=(
                None
                if raw.get("verified-by") is None
                else _enum(where_id, "verified-by", raw["verified-by"], VerifiedBy)
            ),
            ruff_lints=tuple(ruff_lints),
            ruff_candidate_note=(raw.get("ruff-candidate-note") or None),
            pylint=_str_list(where_id, "pylint", raw.get("pylint")),
            before_example=_multiline(where_id, "before-example", raw.get("before-example")),
            after_example=_multiline(where_id, "after-example", raw.get("after-example")),
            source=where,
        )
        if rule_id in entries or rule_id in aliases:
            raise CatalogError(f"{where_id}: duplicate rule id `{rule_id}`")
        entries[rule_id] = meta
        for alias in meta.aliases:
            if alias in aliases or alias in entries:
                raise CatalogError(f"{where_id}: duplicate alias `{alias}`")
            aliases[alias] = rule_id


def _multiline(where: str, field_name: str, raw) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise CatalogError(f"{where}: `{field_name}` must be a multi-line string")
    return raw


_PYPROJECT_RULE_KEYS = frozenset(
    {
        "id",
        "since",
        "confidence",
        "status",
        "default",
        "earned",
        "behavior",
        "semver",
        "detector",
        "summary",
        "explanation",
        "keep-when",
        "check-message",
        "verified-by",
        "requires",
        "aliases",
    }
)
_TEXT_RULE_KEYS = frozenset(
    {
        "id",
        "requires",
        "since",
        "confidence",
        "status",
        "default",
        "behavior",
        "summary",
        "explanation",
        "check-message",
        "keep-when",
        "verified-by",
        "files",
        "exclude-files",
        "pattern",
        "replacement",
        "aliases",
    }
)


def _parse_common_rule(raw: dict, where: str, allowed: frozenset[str]) -> dict:
    _check_keys(where, raw, allowed)
    rule_id = raw.get("id")
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise CatalogError(f"{where}: missing `id`")
    where_id = f"{where} `{rule_id}`"
    behavior_raw = raw.get("behavior", "none")
    if isinstance(behavior_raw, str):
        if behavior_raw != "none":
            raise CatalogError(f'{where_id}: `behavior` string must be `"none"`')
        behavior = None
    else:
        behavior = Behavior.parse(behavior_raw, f"{where_id} behavior")
    earned_raw = raw.get("earned")
    return {
        "id": rule_id,
        "aliases": _str_list(where_id, "aliases", raw.get("aliases")),
        "since": _version(where_id, "since", raw.get("since")),
        "requires": _str_list(where_id, "requires", raw.get("requires")),
        "confidence": _enum(where_id, "confidence", raw.get("confidence"), Confidence),
        "status": _enum(where_id, "status", raw.get("status"), RuleStatus),
        "default": _enum(where_id, "default", raw.get("default"), RuleDefault),
        "earned": None
        if earned_raw is None
        else _enum(where_id, "earned", earned_raw, Applicability),
        "behavior": behavior,
        "semver": _enum(where_id, "semver", raw.get("semver"), SemverImpact, SemverImpact.NONE),
        "keep_when": raw.get("keep-when") or None,
        "explanation": raw.get("explanation") or None,
        "check_message": raw.get("check-message") or None,
        "verified_by": None
        if raw.get("verified-by") is None
        else _enum(where_id, "verified-by", raw["verified-by"], VerifiedBy),
        "summary": (raw.get("summary") or "").strip() or None,
    }


def _parse_pyproject_rules(traversable) -> dict[str, PyprojectRule]:
    data = _load_toml(traversable, "catalog/pyproject-rules.toml")
    rules: dict[str, PyprojectRule] = {}
    for index, raw in enumerate(data.get("rule", [])):
        where = f"catalog/pyproject-rules.toml [[rule]#{index}]"
        common = _parse_common_rule(raw, where, _PYPROJECT_RULE_KEYS)
        detector = raw.get("detector")
        if not isinstance(detector, str) or not detector:
            raise CatalogError(f"{where}: missing `detector`")
        if not common["summary"]:
            raise CatalogError(f"{where}: missing `summary`")
        rules[common["id"]] = PyprojectRule(detector=detector, **common)
    return rules


def _parse_text_rules(traversable) -> dict[str, TextRule]:
    data = _load_toml(traversable, "catalog/text-rules.toml")
    rules: dict[str, TextRule] = {}
    for index, raw in enumerate(data.get("rule", [])):
        where = f"catalog/text-rules.toml [[rule]#{index}]"
        common = _parse_common_rule(raw, where, _TEXT_RULE_KEYS)
        files = _str_list(where, "files", raw.get("files"))
        pattern = raw.get("pattern")
        if not files:
            raise CatalogError(f"{where}: `files` globs are required")
        if not isinstance(pattern, str) or not pattern:
            raise CatalogError(f"{where}: `pattern` regex is required")
        replacement = raw.get("replacement")
        if replacement is not None and not isinstance(replacement, str):
            raise CatalogError(f"{where}: `replacement` must be a string")
        if not common["summary"]:
            raise CatalogError(f"{where}: missing `summary`")
        rules[common["id"]] = TextRule(
            files=files,
            pattern=pattern,
            replacement=replacement,
            exclude_files=_str_list(where, "exclude-files", raw.get("exclude-files")),
            **common,
        )
    return rules


def _check_id_uniqueness(
    entries: dict[str, RuleMeta], pyproject_rules: dict, text_rules: dict
) -> None:
    seen: dict[str, str] = {}
    for source, ids in (
        ("entries", entries.keys()),
        ("pyproject-rules", pyproject_rules.keys()),
        ("text-rules", text_rules.keys()),
    ):
        for rule_id in ids:
            if rule_id in seen:
                raise CatalogError(
                    f"duplicate rule id `{rule_id}` in catalog/{seen[rule_id]} and catalog/{source}"
                )
            seen[rule_id] = source


def _build_supersedes_closure(bundle: CatalogBundle, entries: dict[str, RuleMeta]) -> None:
    """Transitive ``supersedes`` closure with cycle detection (mirrors ``build.rs`` validation)."""
    direct: dict[str, set[str]] = {}
    for meta in entries.values():
        targets: set[str] = set()
        for target in meta.supersedes:
            resolved = entries[target].id if target in entries else bundle.aliases.get(target)
            if resolved is None:
                raise CatalogError(f"rule `{meta.id}` supersedes unknown rule `{target}`")
            targets.add(resolved)
        direct[meta.id] = targets

    def closure(rule_id: str, stack: tuple[str, ...]) -> frozenset[str]:
        if rule_id in stack:
            raise CatalogError(f"`supersedes` cycle: {' -> '.join((*stack, rule_id))}")
        out: set[str] = set()
        for target in direct.get(rule_id, ()):
            out.add(target)
            out |= closure(target, (*stack, rule_id))
        return frozenset(out)

    for rule_id in entries:
        bundle.supersedes_closure[rule_id] = closure(rule_id, ())


def _parse_covers(inventory_dir) -> dict[str, tuple[Version, Version]]:
    """Read only the ``axis``/``covers`` headers of inventory files (cheap) for coverage bounds."""
    covers: dict[str, tuple[Version, Version]] = {}
    for name in _sorted_files(inventory_dir, ".toml"):
        header = _parse_inventory_header(
            _read_text(inventory_dir / name), f"catalog/inventory/{name}"
        )
        axis = header.get("axis", "python")
        version = Version.try_parse(header.get("version"))
        if version is None:
            continue
        lo, hi = covers.get(axis, (version, version))
        covers[axis] = (min(lo, version), max(hi, version))
    return covers


def _parse_inventory_header(text: str, where: str) -> dict:
    """Extract scalar top-level keys before the first ``[[entry]]`` without parsing the whole file."""
    header: dict = {}
    for line in text.splitlines():
        if line.lstrip().startswith("[["):
            break
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            header[key] = value[1:-1]
        elif value.isdigit():
            header[key] = int(value)
    if "axis" not in header:
        header["axis"] = "python"
    return header


def _load_inventory(flavor: ToolFlavor) -> Inventory:
    root = resources.files(flavor.package) / flavor.catalog_subdir / "inventory"
    by_id: dict[str, InventoryEntry] = {}
    covers: dict[str, tuple[Version, Version]] = {}
    for name in _sorted_files(root, ".toml"):
        where = f"catalog/inventory/{name}"
        data = _load_toml(root / name, where)
        axis = data.get("axis", "python")
        file_version = Version.try_parse(
            data.get("version") or data.get("python_version") or data.get("framework_version")
        )
        if file_version is not None:
            lo, hi = covers.get(axis, (file_version, file_version))
            covers[axis] = (min(lo, file_version), max(hi, file_version))
        for index, raw in enumerate(data.get("entry", [])):
            loc = f"{where} [[entry]#{index}]"
            entry_id = raw.get("id")
            if not isinstance(entry_id, str) or "::" not in entry_id:
                raise CatalogError(f"{loc}: missing or malformed `id`")
            since = _version(loc, "since", raw.get("since"))
            if axis != "python" or not entry_id.startswith(f"{since}::"):
                # ids are version-prefixed; keep them authoritative
                pass
            items_raw = raw.get("items", [])
            items: list[InventoryItem] = []
            for item in items_raw:
                paths = _str_list(loc, "items.paths", item.get("paths"))
                items.append(
                    InventoryItem(
                        item_kind=str(item.get("item_kind", "fn")),
                        paths=paths,
                        signature=item.get("signature"),
                        docs_url=item.get("docs_url"),
                        module=item.get("module"),
                    )
                )
            removed_raw = raw.get("removed-in")
            entry = InventoryEntry(
                id=entry_id,
                kind=str(raw.get("kind", "lib")),
                feature=raw.get("feature"),
                since=since,
                axis=axis,
                summary=raw.get("summary"),
                docs_url=raw.get("docs_url"),
                items=tuple(items),
                removed_in=None if removed_raw is None else Version.try_parse(removed_raw),
                reference=raw.get("reference"),
            )
            if entry_id in by_id:
                raise CatalogError(f"{loc}: duplicate inventory id `{entry_id}`")
            by_id[entry_id] = entry
    return Inventory(by_id=by_id, covers=covers)


def _load_triage(flavor: ToolFlavor) -> list[TriageEntry]:
    where = "catalog/triage.toml"
    data = _load_toml(
        resources.files(flavor.package) / flavor.catalog_subdir / "triage.toml", where
    )
    out: list[TriageEntry] = []
    seen: set[str] = set()
    for index, raw in enumerate(data.get("entry", [])):
        key = raw.get("key")
        if not isinstance(key, str):
            raise CatalogError(f"{where} [[entry]#{index}]: missing `key`")
        if key in seen:
            raise CatalogError(f"{where}: duplicate triage key `{key}`")
        seen.add(key)
        outcome = raw.get("outcome")
        if outcome not in TRIAGE_OUTCOMES:
            raise CatalogError(f"{where} `{key}`: invalid outcome `{outcome}`")
        out.append(
            TriageEntry(
                key=key,
                since=_version(where, "since", raw.get("since")),
                outcome=outcome,
                rules=_str_list(where, "rules", raw.get("rules")),
                reason=raw.get("reason"),
                checked_sources=_str_list(where, "checked-sources", raw.get("checked-sources")),
            )
        )
    return out


def _load_fixtures(flavor: ToolFlavor) -> dict[str, str]:
    root = resources.files(flavor.package) / flavor.catalog_subdir / "fixtures"
    out: dict[str, str] = {}
    for path in root.iterdir():
        if path.name.endswith((".py", ".pyi")):
            out[path.name] = _read_text(path)
    return out


def _desc(v: Version) -> tuple[int, ...]:
    """Descending sort key for a version (negated, zero-padded components)."""
    parts = ((*v.parts, 0, 0, 0))[:3]
    return tuple(-p for p in parts)
