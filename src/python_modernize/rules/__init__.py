"""Executable rule detectors for the Python language and standard library.

Importing this package registers every rule (in import order, which is deterministic).  The
engine binds detectors to passports by ``id``; ``check-catalog`` verifies the mapping is 1:1.
"""

from __future__ import annotations

from python_modernize.engine.rule import Rule, registered_rules
from python_modernize.rules import (  # noqa: F401  (importing registers the rules)
    removed_rules,
    stdlib_rules,
    syntax_rules,
    typing_rules,
)

__all__ = ["Rule", "all_rules", "registered_rules"]


def all_rules() -> list[Rule]:
    return registered_rules()
