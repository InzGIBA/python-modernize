---
name: python-testing
description: Behavior. Use when writing or reviewing tests, rule fixtures, or deciding what an executed check proves.
---

# Testing behavior

- Assert concrete user-visible outcomes (exit codes, exact report lines, byte-identical rollback) against independent expected values.
- Match the harness to the boundary: unit tests for `engine/*`, paired `catalog/fixtures/<id>.py` / `<id>.fixed.py` with positive `#~ <id>` markers and unmarked negative twins for every detector (verified by `uv run xtask check-catalog`), CLI integration tests over temporary projects in `tests/`.
- Use real `git` for diff-scoping tests; never mock the VCS.
- Cover floors below and at each rule's `since`, stub files, `from __future__ import annotations`, `TYPE_CHECKING` blocks, and shadowed imports.
- Keep output deterministic: no sleeps, no wall-clock assertions, fixed temp paths.
- Reproduce bugs with a failing test first; run `uv run pytest -q` before finishing.
