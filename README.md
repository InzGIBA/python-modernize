# python-modernize

**Modernize Python projects with version-accurate idioms across Python 3.8 – 3.15: an open knowledge catalog, an AI-agent skill, and a fast read-only AST scanner with transactional `--fix`.**

`python-modernize` knows — release by release — what CPython added, deprecated, and removed, and tells you **only** what applies to *your* project: every rule is gated on the Python floor the project actually declares (`requires-python`, `python_requires`, Poetry, Pipfile, classifiers, tooling targets), so a project on `requires-python = ">=3.9"` is never told to use `asyncio.TaskGroup`, while a project on `>=3.12` sees everything up to PEP 695 and the `distutils` removal.

It is the Python-flavored reimplementation of the [`cargo-modernize`](https://github.com/Dankosik/cargo-modernize) architecture — a curated **Open Knowledge Catalog**, a **progressive-disclosure agent skill**, and a **fast, read-only scanner** that never touches your working tree unless you opt into `--fix` — and the **engine** reused by [`fastapi-modernize`](https://github.com/inzgiba/fastapi-modernize) and [`django-modernize`](https://github.com/inzgiba/django-modernize).

```
format 1
basis: legacy-app Python 3.11 (pyproject.toml requires-python); catalog covers Python 3.8-3.15

datetime-utcnow  since 3.11  2 sites
  `datetime.utcnow()` / `utcfromtimestamp()` are deprecated since Python 3.12: use aware datetimes with `datetime.UTC` (PEP 615 zoneinfo)
  keep when: the naive datetime is intentionally compared against naive database values
  check by build: `datetime.now(UTC)` is aware — code that subtracts naive datetimes or serializes them with `isoformat()` sees the `+00:00` suffix
  MaybeIncorrect
  9a3e1c0d  app/clock.py:42  datetime.utcnow()  ->  datetime.now(UTC)
  7b21f0aa  app/clock.py:57  datetime.utcfromtimestamp(ts)  ->  datetime.fromtimestamp(ts, UTC)

typing-optional  since 3.10  1 site
  Use `X | None` instead of `typing.Optional[X]` (PEP 604)
  keep when: annotations are evaluated at runtime by a library that predates PEP 604 (Pydantic v1, older dataclasses backport)
  MachineApplicable
  5c0d2f77  app/models.py:8  Optional[str]  ->  str | None

summary: 3 sites in 2 rules; Ruff messages not supplied
```

## Why

Python's modernizations are **version-dependent**. `X | None` needs 3.10, `datetime.UTC` and `asyncio.TaskGroup` need 3.11, `match` needs 3.10, PEP 695 generics need 3.12, `distutils` and `imp` are gone in 3.12, `datetime.utcnow()` is deprecated in 3.12 and removed in 3.15 — and an annotation-only use is fine on an older interpreter when it is lazily evaluated (`from __future__ import annotations`, `TYPE_CHECKING`, stubs). Linters check only the interpreter they run on, `pyupgrade` rewrites without a knowledge catalog, and generic AI advice guesses versions.

`python-modernize` is built on three principles:

1. **Open Knowledge Catalog** — every rule is a TOML *passport* (`catalog/entries/*.toml`) with its exact Python version (`since`), the release-inventory records that justify it (`requires`), impact, class (`C1` exact rewrite / `C3` check / `C4` guideline), behavior differences (evaluation, evaluation count, exceptions, type-checking, runtime), SemVer impact, *when to keep the old form*, a `check` note, confidence, Ruff lint mappings (`same-fix` / `risk`), and before/after examples. The catalog is generated from release inventories (`catalog/inventory/3.8.toml` … `3.15.toml`) and a triage ledger (`catalog/triage.toml`) that records, for every upstream change, which rule covers it.
2. **Progressive-disclosure agent skill** — `skills/python-modern-guidelines/SKILL.md` teaches AI agents to load a compact, project-scoped index first (`guidelines list`), pull full details only for relevant IDs (`explain`), and verify changed lines after editing (`--diff`). The compact index is ~95× smaller than the passports it summarizes (`uv run xtask bench`).
3. **Fast, read-only scanner** — a zero-dependency stdlib-only AST scanner with lexical scope / import resolution (aliases, shadowing, star-imports), lazy-annotation awareness, per-package floor detection, dependency gates, Ruff `# noqa` respect and deduplication, intra-file conflict resolution, stable fingerprints, inline keeps, and an opt-in transactional `--fix --verify`.

## What it knows

The catalog covers Python **3.8 – 3.15** (203 release-inventory records derived from *What's New*, PEP texts, and the deprecation schedule):

| Area | Examples |
| --- | --- |
| Typing | `Optional[X]` → `X \| None` (3.10, PEP 604); `Union[A, B]` → `A \| B`; `List` / `Dict` / `Tuple` → builtins (3.9, PEP 585); `typing.Text`; `Self` (3.11), `TypeIs` (3.13), `TypeAlias` (3.10); PEP 695 generics (3.12); `typing_extensions` mirrors |
| Stdlib | `functools.lru_cache(maxsize=None)` → `cache` (3.9); `datetime.utcnow()` → `now(UTC)` (3.11, deprecated 3.12); `asyncio.get_event_loop()` / policies; `asyncio.to_thread` (3.9); `hashlib.file_digest` (3.11); `itertools.pairwise` / `batched` (3.10 / 3.12); `zoneinfo` (3.9); `tomli` → `tomllib` (3.11); `int.bit_count()`; `dict` merge; `logging.warn()`; `calendar` constants; `heapq` private max API |
| Syntax | PEP 758 `except` without parentheses (3.14); self-documenting f-strings (3.8); pattern matching, `TaskGroup`, `asyncio.timeout` (guidelines) |
| Removals | APIs and modules removed in 3.12 / 3.13 / 3.14 / 3.15 (`distutils`, `imp`, `asynchat`, `asyncore`, `smtpd`, `asyncio.coroutine`, `pkgutil.ImpImporter`, `ssl.wrap_socket`, `typing.io` / `typing.re`, `unittest` assert aliases, `cgi`, `cgitb`, `telnetlib`, …) |
| Security | `tarfile.extractall(filter="data")` (3.12, PEP 706); `hashlib.md5(usedforsecurity=False)` (3.9) |
| Project files | EOL Python in CI matrices and classifiers; `requires-python` ↔ classifiers ↔ `[tool.ruff]` / mypy / pyright target mismatches; SPDX license expression (PEP 639); `wheel` from `build-system.requires` (PEP 517); legacy build backends; `python setup.py install` in scripts; `lib2to3`-based tooling |
| Guidelines (`C4`) | structural pattern matching (3.10), `TaskGroup` / `timeout` (3.11), `ExceptionGroup` / `except*` (3.11), `Self` / `LiteralString` / `Never`, PEP 695 generics, `TypedDict` / `ParamSpec`, `dataclass(slots=True)` (3.10), `kw_only`, t-strings (3.14), deferred annotations (PEP 649), `deepupdate`-style `dict | dict`, `zip(strict=True)` (3.10), `pathlib` everywhere |

Rules are classified as `C1` (**exact**, behavior preserving — machine-applicable), `C3` (**check** — a rewrite you must verify, `MaybeIncorrect`), or `C4` (**guideline-only** idioms that need type information a syntax scanner cannot have; they appear in `guidelines list` and `explain`, never as scan findings).

## Install

The tool runs on Python 3.11+ and analyzes projects targeting any Python 3.8+ version without installing them. It has **zero runtime dependencies** (stdlib `ast`, `tokenize`, `tomllib` only).

```sh
uv tool install python-modernize          # or: pipx install python-modernize
curl -LsSf https://raw.githubusercontent.com/inzgiba/python-modernize/main/install.sh | sh
```

## Quick start

```sh
cd my-project

python-modernize                               # text report (read-only)
python-modernize --format compact              # one line per finding, cargo style
python-modernize --check                       # exit 1 when anything is reported
python-modernize --diff --format compact       # only the lines changed in the working tree
python-modernize --diff main --check           # CI gate on a PR branch
python-modernize --fix --verify                # apply MachineApplicable edits, syntax-check, roll back on failure
python-modernize --fix --verify --allow-maybe-incorrect --verify-cmd "pytest -q"
```

The Python floor is detected per package from `requires-python`, `python_requires`, Poetry's `[tool.poetry.dependencies] python`, Pipfile, classifiers, `[tool.ruff]` / mypy / pyright targets, `.python-version` (unreliable), or the running interpreter (last resort) — and the basis is printed with every report. Files that use a newer syntax than the running interpreter can parse are reported, never crash the run; run on the newest Python you have (CI uses 3.14).

### Guidelines for agents and humans

```sh
python-modernize guidelines list --impact high --format compact   # compact index for this project
python-modernize guidelines list --python 3.12 --class c4         # what raising the floor to 3.12 unlocks
python-modernize explain typing-optional datetime-utcnow asyncio-taskgroup tar-extraction-filter
python-modernize why datetime-utcnow app/clock.py:42              # why a finding is (not) here, gate by gate
```

`explain` prints the before/after example, the behavioral differences, SemVer impact, *when to keep the old form*, the `check` note, the Ruff lint relation, and links to the docs / PEP. `why` reports every gate — config, version, dependency, parse, root kind, the detector's own rejections, keeps / `noqa`, conflict supersession.

## Fix mode

`--fix` is opt-in and transactional:

- only `MachineApplicable` edits are applied unless `--allow-maybe-incorrect` is passed (`datetime.utcnow()` → aware datetimes, `tarfile` extraction filters, and removals that need a replacement value are `MaybeIncorrect` — read their `check` notes first);
- requires a clean Git working tree (or `--allow-dirty`), applies edits leaf-first with overlap deferral across up to four passes, and never writes a file it cannot re-parse;
- `--verify` syntax-checks every touched file and rolls everything back byte-for-byte on failure; `--verify-cmd "pytest -q"` runs your own suite instead;
- `--dry-run` shows what would change.

Import maintenance is part of every fix: `from typing import Optional, Union` becomes `from typing import Union` once the last `Optional` reference is rewritten (and the whole statement disappears when no alias is left), a renamed function renames its alias in place (`lru_cache as cached` → `cache as cached`), new names are appended to an existing `from module import ...` line or a new import is planned, and a local name that would shadow the target makes the fix `MaybeIncorrect` instead of silently wrong.

## Suppressing findings

- Inline, with a reason: `# python-modernize: keep datetime-utcnow — compared against naive DB timestamps`. A keep without a reason is reported as an error.
- Project-wide in `.python-modernize.toml`:

  ```toml
  disable = ["typing-optional"]
  exclude = ["vendor/**"]

  [keep."datetime-utcnow"]
  reason = "the ORM stores naive UTC timestamps until the 2.0 migration"

  [[keep-entry]]            # written by `--write-keep --reason "..."`
  rule = "typing-optional"
  file = "app/models.py"
  fingerprint = "5c0d2f775c0d2f77"
  reason = "initial adoption baseline"
  ```

  `--write-keep --reason "initial adoption baseline"` records the current findings once; `--check` is clean afterwards and a changed idiom (stale fingerprint) resurfaces.

- Ruff: findings whose passport maps a `same-fix` Ruff lint (e.g. `UP007` for `Optional[X]`, `UP033` for `lru_cache(maxsize=None)`) are hidden when that lint is suppressed with `# noqa` or `[tool.ruff.lint] ignore`; `--ruff-messages ruff.json` (from `ruff check --output-format json`) removes sites Ruff already fixed in the same run. `risk` relations never hide a finding — they add a note.

## Exit codes and formats

| Code | Meaning |
| --- | --- |
| `0` | clean (no unsuppressed findings) |
| `1` | findings reported (`--check`) |
| `2` | usage / config / catalog / VCS error |

Formats: `text` (default, `format 1` header), `compact` (`file:line:col: rule [since X.Y, Applicability, fingerprint] old -> new`), `github` (`::warning file=…,line=…::` annotations), and Ruff-shaped `json` lines ending in a `modernize-summary` record.

## Use as an AI agent skill / plugin

The repository is itself a plugin for Claude Code / Codex-style agents:

```sh
claude plugin marketplace add inzgiba/python-modernize
claude plugin install python-modernize@python-modernize
```

The `python-modern-guidelines` skill triggers before writing or refactoring Python code and after editing (verification), keeps context small (compact index → batched `explain` → `--diff`), and documents the `check` / `keep-when` nuances an agent must respect. Maintainer skills (`python-coder`, `python-idiomatic`, `python-structural-quality`, `python-errors`, `python-testing`, `python-debugging`, `python-performance`, `python-dependencies`, `python-security`, `python-verification`, and the `thermo-nuclear-code-quality-review`) live in `.agents/skills/`.

## Repository layout

```
src/python_modernize/
  engine/                the reusable engine (flavor-agnostic, zero dependencies)
    astutil.py scopes.py context.py rule.py sugg.py     source map, scope resolution, rule + suggestion SDK
    scan.py conflicts.py suppress.py fingerprint.py     per-file scanning, conflict resolution, keeps
    discovery.py config.py vcs.py filters.py fix.py     project model, config, --diff, post-scan filters, fixes
    report.py guidelines.py explain.py why.py app.py    reports, guidelines, explain, why, CLI
    manifest_rules.py toml_spans.py text_rules.py       pyproject.toml rules, text rules
    linter_config.py flavor.py catalog.py template.py   Ruff config, flavors, catalog loading, template track
  rules/                 48 executable detectors + pyproject detectors
  catalog/               Open Knowledge Catalog (symlinked as ./catalog)
    entries/*.toml       rule passports (C1 / C3 / C4)
    inventory/*.toml     release inventories rendered by `xtask inventory`
    triage.toml          upstream change → rule ledger
    pyproject-rules.toml, text-rules.toml
    fixtures/<id>.py     paired legacy/modern fixtures with #~ markers
skills/python-modern-guidelines/SKILL.md
plugin.json, .claude-plugin/, .agents/plugins/, .agents/skills/
xtask/                  maintainer tooling: inventory, check-catalog, export-ruff-candidates, stress-ui, bench
tests/                  pytest suite (engine units + CLI integration)
```

## The `*-modernize` family

| Tool | Axis | Engine |
| --- | --- | --- |
| `python-modernize` | Python 3.8 – 3.15 | this repository |
| [`fastapi-modernize`](https://github.com/inzgiba/fastapi-modernize) | FastAPI 0.95 – 0.165 (Pydantic v1 → v2) | `python_modernize.engine` |
| [`django-modernize`](https://github.com/inzgiba/django-modernize) | Django 3.2 – 6.1 (Python + templates + settings) | `python_modernize.engine` (+ template track) |

Each flavor ships its own catalog, detectors, fixtures, skill, and plugin manifests while sharing the scanner, the fix pipeline, the reports, and the CLI.

## Contributing

- New rules start with the primary source (`Doc/whatsnew/3.X.rst`, `Doc/library/*.rst` directives, PEP texts, `Doc/deprecations/pending-removal-in-*.rst`) in `xtask/src/xtask/inventory_data.py`; `uv run xtask inventory` regenerates the inventories and triage ledger. `uv run xtask check-catalog` enforces passport ↔ detector ↔ fixture parity, marker positions, byte-exact fix reproduction, idempotency, and compilation under the fixture's Python version.
- Verification before any change: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pytest -q`, `uv run xtask check-catalog`, `uv run python-modernize --check --format compact` (dogfood), `uv run xtask stress-ui` (every detector over the stdlib and hostile inputs), `uv run xtask bench`.

## License

Dual-licensed under MIT or Apache-2.0, at your option (`LICENSE-MIT`, `LICENSE-APACHE`).
