# Development Guidelines (`AGENTS.md`)

`python-modernize` is a standalone Python project modernization knowledge catalog, AI agent skill, and fast read-only AST scanner, and the **engine** reused by `fastapi-modernize` and `django-modernize`.

## Repository Structure

- `src/python_modernize/engine/` — the reusable engine (zero runtime dependencies, stdlib only): lossless source mapping (`astutil.py`), lexical scope / import resolution (`scopes.py`), per-file rule context (`context.py`), rule API + suggestion SDK (`rule.py`, `sugg.py`), passport / inventory / triage loading (`catalog.py`), project discovery (`discovery.py`), per-file scanning with gating and conflict resolution (`scan.py`, `conflicts.py`), the template track (`template.py`: `{% tag %}` / `{{ var|filter }}` lexer, `TemplateRule`, `scan_template_file`), suppression (`suppress.py`), fingerprints (`fingerprint.py`), hierarchical config (`config.py`), VCS diff scoping (`vcs.py`), post-scan filters (`filters.py`), transactional fixes (`fix.py`), reports (`report.py`), `guidelines` / `explain` / `why` (`guidelines.py`, `explain.py`, `why.py`), structural `pyproject.toml` rules (`manifest_rules.py`, `toml_spans.py`), text rules (`text_rules.py`), Ruff config (`linter_config.py`), flavors (`flavor.py`), and the flavor-agnostic CLI (`app.py`). Never mutates the working tree unless `--fix` / `--write-keep` is passed.
- `src/python_modernize/rules/` — executable detectors bound 1:1 to `track = "ast"` passports by `id` (`typing_rules.py`, `stdlib_rules.py`, `syntax_rules.py`, `removed_rules.py`) plus `pyproject.py` (manifest detectors) and `_util.py` (shared matchers).
- `src/python_modernize/catalog/` (symlinked as `catalog/` at the repository root) — the Open Knowledge Catalog: `entries/*.toml` passports (C1/C3 executable, C4 guideline-only), `inventory/3.8.toml`…`3.15.toml` + `ecosystem.toml` release inventories, `triage.toml` ledger, `pyproject-rules.toml`, `text-rules.toml`, and paired `fixtures/<id>.py` / `<id>.fixed.py`.
- `xtask/` — maintainer tooling (`uv run xtask [--flavor python|fastapi|django] <command>`): `inventory` (render inventories + triage from the flavor's `inventory_data.py`), `check-catalog` (passport ↔ detector ↔ fixture parity, including template fixtures and the `//@ as:` directive), `export-ruff-candidates` (Markdown export of C4 guidelines), `stress-ui` (run every detector over the running interpreter's stdlib and pathological inputs), `bench` (scanner throughput over the stdlib and the context efficiency of the progressive-disclosure outputs; also `uv run python -m xtask.bench`).
- `skills/python-modern-guidelines/SKILL.md` — the user-facing agent skill (symlinked into `.agents/skills/` and packaged by `.claude-plugin/`, `.agents/plugins/`, and `plugin.json`).
- `tests/` — pytest suite (engine units + CLI integration over temporary projects).

## Toolchain & Dependency Constraints

- **Runtime**: Python `>=3.11` (`requires-python`), **zero runtime dependencies** — stdlib `ast`, `tokenize`, `tomllib`, `re`, `hashlib`, `subprocess` only. The scanner parses with the *running* interpreter: run on the newest available Python (CI uses 3.14) to parse the newest syntax; files that fail to parse are reported, never crash the run.
- **Development**: `uv` workspace (`pyproject.toml` + `xtask/`), `pytest`, `ruff`. Never add runtime dependencies; never add a TOML writer, AST formatter, or diff library.
- **Framework engines**: `fastapi-modernize` and `django-modernize` import `python_modernize.engine` and must never require engine changes that break this catalog; engine PRs run all three catalogs' `check-catalog`.
- **Language & License**: All code, diagnostics, documentation, comments, and rule explanations are written in English. Dual-licensed under `MIT OR Apache-2.0`.

## Required Verification Commands

Run all checks before completing any change:

```sh
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run xtask check-catalog
uv run python-modernize --check --format compact   # dogfood: the tool must be clean on its own sources
```

## Catalog Authoring Principles

- Derive rules strictly from primary upstream sources: `Doc/whatsnew/3.X.rst`, `Doc/library/*.rst` `versionadded` / `deprecated` directives, `Doc/deprecations/pending-removal-in-*.rst`, PEP texts, and runtime verification across CPython 3.9–3.15. Never guess a version; mark uncertain claims in `keep-when` / `check`.
- Every catalog entry must carry explicit `class` (`c1` / `c3` / `c4`), `impact`, `track`, `since`, `requires`, `confidence`, `status`, `default`, `behavior`, `semver`, and `keep-when` metadata. `since` equals the maximum `since` of the entry's Python-axis `requires` keys (only floor rules may omit `requires`).
- Every executable `ast` rule needs a 1:1 detector in `src/python_modernize/rules/`, a `catalog/fixtures/<id>.py` with at least one `#~ <id>` marker (one marker per expected finding on that line) and unmarked negative twins, and a `<id>.fixed.py` whenever it emits replacements. `uv run xtask check-catalog` enforces all of this, including idempotency.
- Prefer C1 (exact, behavior preserving) over C3; a detector must call `ctx.reject(node, reason)` on every early return so `why` can explain it. Never weaken the `MachineApplicable` preconditions to make a fixture pass.
- Do not commit untracked local scratch directories or ignored paths (`specs/`, `.venv/`, `dist/`).
