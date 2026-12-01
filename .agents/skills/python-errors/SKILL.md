---
name: python-errors
description: Failure semantics. Use when defining errors, failure mapping, exit codes, degradation, or fallible completion.
---

# Failure semantics

- Separate rejected inputs (`UsageError`), invalid configuration (`ConfigError`), catalog inconsistencies (`CatalogError`), workspace/runtime failures (`WorkspaceError`), and VCS failures (`VcsError`); map every one to exit code `2` only in `engine/app.py`.
- Reserve exit code `1` strictly for `--check` with unsuppressed findings.
- Messages are lowercase, without trailing punctuation, and name the offending file / key / rule.
- Contain per-file and per-rule crashes: a detector bug becomes a `panics caught (please report)` summary entry, never an aborted scan.
- Keep `--fix` transactional: every write goes through temp file + rename, originals are restored byte-for-byte on `--verify` failure, and a dirty Git tree is refused.
- Convert third-party exceptions (`tomllib.TOMLDecodeError`, `SyntaxError`, `OSError`) at the boundary with `from exc`.
