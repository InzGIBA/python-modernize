---
name: python-verification
description: Evidence boundary. Use for verification-only work or deciding whether existing evidence supports a claim at its stated scope.
---

# Verification evidence

- Bound every claim to the exact observable a check would catch: `check-catalog` proves passport ↔ detector ↔ fixture parity, not real-world recall.
- Required commands before finishing: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pytest -q`, `uv run xtask check-catalog`, `uv run python-modernize --check --format compact` (dogfood: must be clean).
- Count only executed, non-skipped checks; state the Python version used (the scanner parses with the running interpreter).
- Keep the tree untouched during verification-only work; report unverified claims with the missing proof.
