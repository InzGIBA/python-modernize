---
name: python-structural-quality
description: Deletion test. Use when adding a module, class, protocol, helper, or deciding placement, or consolidating scattered rules.
---

# Structural quality

- Keep a structure only if it makes a responsibility easier to understand, preserve, or change; apply the deletion test before adding a layer.
- Place engine code in `src/python_modernize/engine/`, rule detectors in `src/python_modernize/rules/`, catalog data in `src/python_modernize/catalog/`, tooling in `xtask/`.
- Prefer concrete dataclasses over single-implementation protocols; extract a single-caller helper only when its signature expresses a complete decision.
- Consolidate co-changing pieces under one owner (rule + passport + fixture move together).
- Keep AST access behind `engine/astutil.py`, `engine/scopes.py`, and `engine/context.py`; rules never walk parents or resolve imports themselves.
- Prefer catalog data (passports, inventory) over hard-coded rule branches.
