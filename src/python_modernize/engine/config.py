"""Hierarchical ``.<tool>.toml`` configuration (``config.rs`` of the family).

```toml
required-version = "0.1"        # exact match or prefix + "."
enable = ["pep758-except"]      # turn on `default = "off"` / `preview` rules
disable = ["typing-optional"]   # turn rules off
preview = false                 # include `status = "preview"` rules
exclude = ["benchmarks/**"]     # glob paths (relative to this config file)

# Baseline suppressions — form 1: path-keyed table
[keep."src/app.py"]
"typing-optional" = "legacy wire format is `null`-tolerant by contract"
"functools-cache" = { verdict = "keep", fingerprint = "0123456789abcdef", contains = "lru_cache", reason = "..." }

# form 2: array of tables (also what `--write-keep` appends)
[[keep-entry]]
rule = "functools-cache"
path = "src/**/*.py"            # exact path or glob
scope = "class:Job::fn:run"     # optional: `class:`/`fn:` chain segment
contains = "lru_cache"          # optional: substring of the matched text or context
fingerprint = "0123456789abcd"  # optional: 8–16 hex chars (prefix match)
verdict = "keep"                # or "not-applicable"
reason = "required — explains why the older form is kept"
```

Layering mirrors ``cargo-modernize``: the project-root config plus one config per package
directory; ``exclude`` globs are unioned, keep rules are unioned, and enable/disable
precedence is CLI > package > root.  Unknown keys are rejected (so typos never silently
disable a rule) and unknown *rule ids* are reported as warnings.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from python_modernize.engine.errors import ConfigError
from python_modernize.engine.fingerprint import is_hex_fingerprint

TOP_KEYS = frozenset(
    {"required-version", "enable", "disable", "preview", "exclude", "keep", "keep-entry"}
)
KEEP_ENTRY_KEYS = frozenset(
    {"rule", "path", "scope", "contains", "fingerprint", "verdict", "reason"}
)
KEEP_SHORT_KEYS = frozenset({"verdict", "fingerprint", "contains", "reason"})
_GLOB_SPECIALS = re.compile(r"[*?\[{]")


@dataclass(frozen=True, slots=True)
class KeepRule:
    rule_id: str
    path_pattern: str
    reason: str
    scope: str | None = None
    contains: str | None = None
    fingerprint: str | None = None
    verdict: str = "keep"
    base_dir: Path | None = None
    source: str = ""  # config file label for warnings


@dataclass(slots=True)
class _Layer:
    dir: Path
    label: str  # file name for diagnostics
    enable: set[str] = field(default_factory=set)
    disable: set[str] = field(default_factory=set)
    preview: bool | None = None
    excludes: list[str] = field(default_factory=list)
    keeps: list[KeepRule] = field(default_factory=list)


@dataclass(slots=True)
class EffectiveConfig:
    tool_name: str
    tool_version: str
    root: Path
    root_layer: _Layer
    package_layers: dict[Path, _Layer]
    cli_enable: set[str]
    cli_disable: set[str]
    cli_only: set[str]
    cli_preview: bool
    warnings: list[str]
    catalog_has_rule: object
    _matchers: dict[str, re.Pattern[str]] = field(default_factory=dict)

    # -- rule enablement ----------------------------------------------------------------
    def is_rule_enabled(
        self,
        rule_id: str,
        *,
        aliases: Iterable[str] = (),
        status: str = "stable",
        default: str = "on",
        pkg_dir: Path | None = None,
    ) -> tuple[bool, bool]:
        """``(enabled, only_off)`` — mirrors ``EffectiveConfig::is_rule_enabled``."""
        names = {rule_id, *aliases}
        if self.cli_only:
            return (bool(names & self.cli_only), False)
        pkg = self._package_layer(pkg_dir)
        if names & self.cli_disable:
            return (False, False)
        if pkg is not None and names & pkg.disable and not names & self.cli_enable:
            return (False, False)
        if (
            names & self.root_layer.disable
            and not (pkg is not None and names & pkg.enable)
            and not names & self.cli_enable
        ):
            return (False, False)
        explicitly_enabled = (
            bool(names & self.cli_enable)
            or (pkg is not None and bool(names & pkg.enable))
            or bool(names & self.root_layer.enable)
        )
        preview = self.cli_preview or (
            (
                pkg.preview
                if pkg is not None and pkg.preview is not None
                else self.root_layer.preview
            )
            or False
        )
        if status == "preview" and not preview and not explicitly_enabled:
            return (False, False)
        if default == "off" and not explicitly_enabled:
            return (False, True)
        return (True, False)

    def _package_layer(self, pkg_dir: Path | None) -> _Layer | None:
        if pkg_dir is None:
            return None
        return self.package_layers.get(pkg_dir)

    # -- excludes -----------------------------------------------------------------------
    def is_excluded(self, path: Path | PurePosixPath) -> bool:
        """True when ``path`` (absolute or project-relative) matches an ``exclude`` glob of any layer."""
        abs_path = Path(path)
        if not abs_path.is_absolute():
            abs_path = self.root / abs_path
        try:
            resolved = abs_path.resolve()
        except OSError:
            resolved = abs_path
        for layer in (self.root_layer, *self.package_layers.values()):
            try:
                rel = resolved.relative_to(layer.dir.resolve()).as_posix()
                base_ok = True
            except (ValueError, OSError):
                rel, base_ok = abs_path.relative_to(self.root).as_posix(), False
            for pattern in layer.excludes:
                if has_glob_chars(pattern):
                    if base_ok and self._glob_match(pattern, rel):
                        return True
                elif (
                    base_ok and (rel == pattern or rel.startswith(pattern.rstrip("/") + "/"))
                ) or (rel == pattern or rel.startswith(pattern.rstrip("/") + "/")):
                    return True
        return False

    def _glob_match(self, pattern: str, text: str) -> bool:
        regex = self._matchers.get(pattern)
        if regex is None:
            regex = compile_glob(pattern)
            self._matchers[pattern] = regex
        return regex.match(text) is not None

    @property
    def keep_rules(self) -> list[KeepRule]:
        return [
            *self.root_layer.keeps,
            *(k for layer in self.package_layers.values() for k in layer.keeps),
        ]


def compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a ``gitignore``-style glob (``*``, ``**``, ``?``, ``[...]``, ``{a,b}``) to a regex."""
    pattern = pattern.replace("\\", "/")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    if not _GLOB_SPECIALS.search(pattern):
        # Literal path: the path itself or anything inside it.
        return re.compile(rf"^{re.escape(pattern.strip('/'))}(?:/.*)?$")
    i = 0
    out: list[str] = ["^"]
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                out.append("(?:.*)")
                i += 2
                if pattern.startswith("/", i):
                    i += 1
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = j
        elif c == "{":
            j = pattern.find("}", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                alts = [
                    compile_glob(alt).pattern.strip("^$") for alt in pattern[i + 1 : j].split(",")
                ]
                out.append("(?:" + "|".join(alts) + ")")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    out.append("$")
    return re.compile("".join(out))


def has_glob_chars(pattern: str) -> bool:
    return bool(_GLOB_SPECIALS.search(pattern))


def load_config(
    *,
    flavor_name: str,
    config_file: str,
    tool_version: str,
    root: Path,
    package_dirs: list[Path],
    cli_enable: Iterable[str],
    cli_disable: Iterable[str],
    cli_only: Iterable[str],
    cli_preview: bool,
    catalog,
) -> EffectiveConfig:
    warnings: list[str] = []
    root_layer = _load_layer(root / config_file, tool_version, flavor_name)
    package_layers: dict[Path, _Layer] = {}
    for pkg_dir in package_dirs:
        if pkg_dir == root:
            continue
        layer = _load_layer(pkg_dir / config_file, tool_version, flavor_name)
        if layer is not None:
            package_layers[pkg_dir] = layer
    cfg = EffectiveConfig(
        tool_name=flavor_name,
        tool_version=tool_version,
        root=root,
        root_layer=root_layer or _Layer(root, config_file),
        package_layers=package_layers,
        cli_enable={s.strip() for s in cli_enable if s.strip()},
        cli_disable={s.strip() for s in cli_disable if s.strip()},
        cli_only={s.strip() for s in cli_only if s.strip()},
        cli_preview=cli_preview,
        warnings=warnings,
        catalog_has_rule=catalog.has_rule,
    )
    _validate_rule_ids(cfg, catalog, warnings)
    return cfg


def _load_layer(path: Path, tool_version: str, flavor_name: str) -> _Layer | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"failed to read `{path}`: {exc}") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"`{path}`: {exc}") from exc
    label = path.name
    unknown = sorted(set(data) - TOP_KEYS)
    if unknown:
        raise ConfigError(f"`{label}`: unknown key(s) {unknown}; allowed: {sorted(TOP_KEYS)}")
    layer = _Layer(path.parent, path.name)
    req = data.get("required-version")
    if req is not None:
        req = str(req).lstrip("=")
        if not (tool_version == req or tool_version.startswith(req + ".")):
            raise ConfigError(
                f"`{label}` requires {flavor_name} version `{req}`, but running version is `{tool_version}`"
            )
    for key, target in (("enable", layer.enable), ("disable", layer.disable)):
        raw = data.get(key, [])
        if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
            raise ConfigError(f"`{label}`: `{key}` must be an array of non-empty strings")
        target.update(s.strip() for s in raw)
    preview = data.get("preview")
    if preview is not None and not isinstance(preview, bool):
        raise ConfigError(f"`{label}`: `preview` must be a boolean")
    layer.preview = preview
    excludes = data.get("exclude", [])
    if not isinstance(excludes, list) or not all(
        isinstance(x, str) and x.strip() for x in excludes
    ):
        raise ConfigError(f"`{label}`: `exclude` must be an array of non-empty strings")
    layer.excludes = [
        e.strip().replace("\\", "/").lstrip("./")
        if e.strip().startswith("./")
        else e.strip().replace("\\", "/")
        for e in excludes
    ]
    for path_pattern, table in (data.get("keep") or {}).items():
        if not isinstance(table, dict):
            raise ConfigError(f"`{label}` [keep.{path_pattern!r}]: expected a table")
        for rule_id, spec in table.items():
            if is_hex_fingerprint(rule_id):
                raise ConfigError(
                    f"`{label}` [keep.{path_pattern!r}]: bare fingerprint hash `{rule_id}` is not allowed as a rule id"
                )
            rule_id = rule_id.strip()
            if not rule_id:
                raise ConfigError(f"`{label}` [keep.{path_pattern!r}]: empty rule id")
            if isinstance(spec, str):
                if not spec.strip():
                    raise ConfigError(
                        f"`{label}` [keep.{path_pattern!r}] `{rule_id}`: reason must be a non-empty string"
                    )
                layer.keeps.append(
                    KeepRule(
                        rule_id, path_pattern, spec.strip(), base_dir=path.parent, source=label
                    )
                )
            elif isinstance(spec, dict):
                unknown = sorted(set(spec) - KEEP_SHORT_KEYS)
                if unknown:
                    raise ConfigError(
                        f"`{label}` [keep.{path_pattern!r}] `{rule_id}`: unknown key(s) {unknown}"
                    )
                reason = spec.get("reason")
                if not isinstance(reason, str) or not reason.strip():
                    raise ConfigError(
                        f"`{label}` [keep.{path_pattern!r}] `{rule_id}`: `reason` is required"
                    )
                layer.keeps.append(
                    KeepRule(
                        rule_id,
                        path_pattern,
                        reason.strip(),
                        contains=spec.get("contains") or None,
                        fingerprint=_check_fingerprint(spec.get("fingerprint"), label, rule_id),
                        verdict=str(spec.get("verdict", "keep")),
                        base_dir=path.parent,
                        source=label,
                    )
                )
            else:
                raise ConfigError(
                    f"`{label}` [keep.{path_pattern!r}] `{rule_id}`: expected a reason string or table"
                )
    for index, raw in enumerate(data.get("keep-entry", [])):
        where = f"`{label}` [[keep-entry]#{index}]"
        if not isinstance(raw, dict):
            raise ConfigError(f"{where}: expected a table")
        unknown = sorted(set(raw) - KEEP_ENTRY_KEYS)
        if unknown:
            raise ConfigError(f"{where}: unknown key(s) {unknown}")
        rule_id = str(raw.get("rule", "")).strip()
        path_pattern = str(raw.get("path", "")).strip()
        reason = raw.get("reason")
        if not rule_id:
            raise ConfigError(f"{where}: `rule` is required")
        if is_hex_fingerprint(rule_id):
            raise ConfigError(
                f"{where}: bare fingerprint hash `{rule_id}` is not allowed as a rule id"
            )
        if not path_pattern:
            raise ConfigError(f"{where}: `path` is required")
        if not isinstance(reason, str) or not reason.strip():
            raise ConfigError(f"{where}: `reason` is required and must be a non-empty string")
        scope = raw.get("scope")
        if scope is not None and (not isinstance(scope, str) or not scope.strip()):
            raise ConfigError(f"{where}: `scope` must be a non-empty string")
        contains = raw.get("contains")
        if contains is not None and (not isinstance(contains, str) or not contains.strip()):
            raise ConfigError(f"{where}: `contains` must be a non-empty string")
        verdict = str(raw.get("verdict", "keep"))
        if verdict not in ("keep", "not-applicable"):
            raise ConfigError(f"{where}: `verdict` must be `keep` or `not-applicable`")
        layer.keeps.append(
            KeepRule(
                rule_id,
                path_pattern,
                reason.strip(),
                scope=scope.strip() if isinstance(scope, str) else None,
                contains=contains.strip() if isinstance(contains, str) else None,
                fingerprint=_check_fingerprint(raw.get("fingerprint"), label, rule_id),
                verdict=verdict,
                base_dir=path.parent,
                source=label,
            )
        )
    return layer


def _check_fingerprint(raw: object, label: str, rule_id: str) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not is_hex_fingerprint(text):
        raise ConfigError(
            f"`{label}` keep for `{rule_id}`: `fingerprint` must be 8 to 16 hexadecimal characters"
        )
    return text.lower()


def _validate_rule_ids(cfg: EffectiveConfig, catalog, warnings: list[str]) -> None:
    def check(rule_id: str, source: str) -> None:
        if not catalog.has_rule(rule_id):
            warnings.append(
                f"unknown rule `{rule_id}` in {source} (ignored); "
                f"run `{cfg.tool_name} guidelines list` to see valid rule IDs"
            )

    for rule_id in sorted(cfg.cli_enable):
        check(rule_id, "--enable")
    for rule_id in sorted(cfg.cli_disable):
        check(rule_id, "--disable")
    for layer in (cfg.root_layer, *cfg.package_layers.values()):
        for rule_id in sorted(layer.enable | layer.disable):
            check(rule_id, f"`{layer.label}`")

    def guideline_only(rule_id: str, source: str) -> None:
        meta = catalog.lookup(rule_id)
        if meta is not None and meta.is_guideline:
            warnings.append(
                f"rule `{rule_id}` in {source} is guideline-only (C4) and has no scanner detector; "
                f"run `{cfg.tool_name} explain {rule_id}`"
            )

    for rule_id in sorted(cfg.cli_only):
        guideline_only(rule_id, "--rule")
    for rule_id in sorted(cfg.cli_enable):
        guideline_only(rule_id, "--enable")
    for layer in (cfg.root_layer, *cfg.package_layers.values()):
        for rule_id in sorted(layer.enable):
            guideline_only(rule_id, f"`{layer.label}`")


def config_keep_matches_finding(rule: KeepRule, finding, *, require_fingerprint: bool) -> bool:
    """All specified criteria must match (path AND rule AND scope AND contains AND fingerprint)."""
    base = rule.base_dir or Path(".")
    try:
        rel = Path(finding.disk_path).resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError, AttributeError):
        rel = finding.rel_path
    pattern = rule.path_pattern.replace("\\", "/")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    if has_glob_chars(pattern):
        if not compile_glob(pattern).match(rel.lstrip("./") if rel.startswith("./") else rel):
            return False
    elif rel != pattern:
        return False
    if rule.rule_id != finding.rule_id and rule.rule_id not in finding.aliases:
        return False
    if rule.scope:
        sel = rule.scope
        chain = finding.scope_chain
        if not (chain == sel or chain.endswith(f"::{sel}")):
            stripped = chain
            for prefix in (
                "mod:",
                "impl:",
                "trait:",
                "fn:",
                "class:",
                "const:",
                "static:",
                "type:",
                "lambda:",
            ):
                stripped = stripped.replace(prefix, "")
            parts = [p for p in stripped.split("::") if p]
            if sel not in parts:
                return False
    if (
        rule.contains
        and rule.contains not in finding.matched_text
        and not any(rule.contains in line for _, line in finding.context_lines)
    ):
        return False
    return not (
        rule.fingerprint
        and require_fingerprint
        and not finding.fingerprint.lower().startswith(rule.fingerprint.lower())
    )


def write_keep_entries(path: Path, entries: Iterable[dict], tool_name: str) -> int:
    """Append ``[[keep-entry]]`` rows idempotently; returns the number of rows added."""
    path = path
    existing_text = path.read_text(encoding="utf-8") if path.is_file() else ""
    try:
        existing = tomllib.loads(existing_text) if existing_text else {}
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"`{path}`: {exc}") from exc
    have = {
        (
            str(e.get("path", "")).replace("\\", "/").lstrip("./"),
            str(e.get("rule", "")).strip(),
            str(e.get("fingerprint", "")).strip(),
        )
        for e in existing.get("keep-entry", [])
        if isinstance(e, dict)
    }
    fresh: list[dict] = []
    for entry in entries:
        key = (
            str(entry["path"]).replace("\\", "/"),
            str(entry["rule"]).strip(),
            str(entry["fingerprint"]).strip(),
        )
        if key not in have:
            have.add(key)
            fresh.append(entry)
    if not fresh:
        return 0
    fresh.sort(key=lambda e: (e["path"], e["rule"], e["fingerprint"]))
    blocks: list[str] = []
    if not existing_text.strip():
        blocks.append(f"# {tool_name} baseline: intentional legacy forms kept with a reason.\n")
    for entry in fresh:
        blocks.append(
            "\n[[keep-entry]]\n"
            f"rule = {_toml_str(entry['rule'])}\n"
            f"path = {_toml_str(entry['path'])}\n"
            f"fingerprint = {_toml_str(entry['fingerprint'])}\n"
            f"reason = {_toml_str(entry['reason'])}\n"
        )
    text = existing_text
    if text and not text.endswith("\n"):
        text += "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{id(blocks):x}")
    tmp.write_text(text + "".join(blocks), encoding="utf-8")
    tmp.replace(path)
    return len(fresh)


def _toml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
