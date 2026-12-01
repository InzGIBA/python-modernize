---
name: thermo-nuclear-code-quality-review
description: Run a read-only structural simplification and maintainability audit of one fixed diff, module, or directory, reporting concrete smaller replacements.
metadata:
  invocation: user
  kind: workflow
disable-model-invocation: true
---

# Thermo-nuclear code quality review (read-only)

1. **Scope & read-only**: resolve the requested diff or area, read its sources, direct callers, and canonical owners; do not edit any file.
2. **Per-responsibility record**: for every affected responsibility and added structure record anchor (`path:line`), owner, deletion/collapse attempt, surviving observables, next-change cost, available proof, disposition.
3. **Behavior preservation bar**: keep only findings backed by a concrete smaller replacement that preserves error identity, exit codes, `None`/empty meaning, mutation authority, cleanup and side-effect order, and dependency direction.
4. **Search signals vs recommendations**: file length, branch count, duplication, co-change, and single-use branches are search signals only; recommend extraction or abstraction solely when evidence shows lower present ownership or reader cost.
5. **Output**: order findings by impact, group one shared cause with every anchor its repair closes and a compact replacement (or state explicitly when clean); end with the verdict, reviewed scope, and the check that would prove each finding.
