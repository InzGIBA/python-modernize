"""python-modernize: version-accurate Python modernization knowledge catalog, scanner, and fixer.

The package is split into three layers that mirror the ``cargo-modernize`` workspace layout:

* ``python_modernize.engine`` — the reusable engine (project discovery, AST scanning,
  suppression, fingerprints, VCS diff scoping, transactional ``--fix``, reports,
  ``guidelines`` / ``explain`` / ``why``).  It is flavor-agnostic so that
  ``fastapi-modernize`` and ``django-modernize`` can reuse it with their own catalogs.
* ``python_modernize.catalog`` — the open knowledge catalog (rule passports, release
  inventories, triage ledger, ``pyproject.toml`` rules, text rules, fixtures).
* ``python_modernize.rules`` — the executable ``C1``/``C3`` rule detectors for the
  Python language and standard library.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
