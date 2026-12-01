---
name: python-security
description: Attacker paths. Use when scanned project input, file writes, subprocess invocation, or path handling affect security.
---

# Security boundaries

- Treat every scanned file, `pyproject.toml`, lockfile, and Ruff JSON message file as untrusted input: never `exec`, `import`, or `eval` project code; parse only.
- Default to read-only; write only under `--fix` / `--write-keep`, inside the resolved project root after symlink resolution; refuse paths that escape it.
- Invoke `git`/`jj`/the verify command with argument vectors (never shell strings), `GIT_OPTIONAL_LOCKS=0`, and never read stdin twice.
- Bound file size (2 MiB), AST depth, regex cost, worker count, and child output length.
- Pickle nothing; the process pool only passes dataclasses built by the engine.
