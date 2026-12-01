---
name: python-modern-guidelines
description: Consults the version-accurate Python modernization catalog (`python-modernize guidelines` + `explain`) before writing or refactoring Python code and verifies changed lines with `python-modernize --diff` after editing.
---

# Python Modern Guidelines (`python-modernize`)

Use this three-step progressive-disclosure workflow whenever writing new Python code, refactoring existing modules, or raising a project's minimum Python version (`requires-python`). It keeps context small while covering **100% of modernization knowledge** — including both AST-detectable idioms (`C1`, `C3`) and type-dependent idioms (`C4`) that syntax-only scanners cannot auto-detect.

Requires the `python-modernize` CLI (`python-modernize --version`). If it is not installed yet, install it with `uv tool install python-modernize` (or `pipx install python-modernize`); it has zero runtime dependencies and runs on Python 3.11+ while analyzing projects targeting any Python version.

## Step 1 — Load the Compact Index (Before Writing Code)

Run `python-modernize guidelines list` inside the target project so `python-modernize` auto-detects the supported Python floor from `pyproject.toml` / `setup.cfg` / classifiers. Start with `--impact high --format compact` (or `--since <X.Y>`) to stay compact and avoid extra tool turns; omit `--impact high` only for full project-wide modernization audits:

```sh
python-modernize guidelines list --impact high --format compact
```

- When migrating from an older floor or auditing recent releases, filter by release window (e.g. `--since 3.11` or `--since 3.13`) instead of loading all 3.8–3.15 entries.
- For high-leverage type-wall idioms (`ParamSpec`, `Self`, `TypeIs`, `TypedDict`, PEP 695 generics, `TypeAlias`, structural pattern matching, `TaskGroup`, deferred annotations, t-strings), inspect `--class c4 --impact high --format compact`.
- Machine-readable output is available via `--format json`.

## Step 2 — Pull Full Details in One Batched Call

Select the 3–8 guideline IDs relevant to the code you are about to write or review, then fetch **all** of their before/after examples, behavioral edge cases, runtime availability, SemVer notes, and upstream docs links in **a single batched call** (avoid calling `explain` one ID at a time):

```sh
python-modernize explain typing-optional typing-generic-builtin asyncio-taskgroup zoneinfo t-strings
```

Apply the modern forms directly while respecting each rule's `When to keep old form` and `Behavioral differences` notes.

## Step 3 — Verify Changed Lines Once After Editing

After making edits, run the fast read-only AST scanner on your diff (never touches the working tree or `.git/index`) — batch it in the same verification shell command as `pytest` / `ruff check` to minimize round-trips:

```sh
python-modernize --diff --format compact
```

- When reviewing or modernizing a PR branch against a base branch, scope strictly to the branch diff with `python-modernize --diff <base> --format compact` (e.g. `--diff main`).
- Apply machine-applicable fixes transactionally with `python-modernize --fix --verify` (syntax check by default; `--verify-cmd "pytest -q"` runs your tests) and roll back automatically on failure.
- If a site is intentionally kept in the older form, add a reasoned inline keep (`# python-modernize: keep <rule-id> — <reason>`) or record it in `.python-modernize.toml` via `--write-keep --reason "..."`.
- If a rule did not fire where expected, inspect the exact rejection gate with `python-modernize why <rule-id> <file>:<line>`.
- For CI enforcement, run `python-modernize --diff origin/main --check` (exits `0` clean, `1` findings, `2` error).
