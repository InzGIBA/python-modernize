---
name: python-coder
description: Use when writing or changing Python code within the task's API, ownership, and technical constraints.
---

# Writing Python code

**Execution.** Establish the observable result first (return value, exception, side effect). Read the owner of the data you touch and its callers before adding a helper.

**Boundary completion.** Every branch returns or raises explicitly; never rely on `None` falling through. Prefer `X | None` with an explicit `None` check over sentinel objects (or use `sentinel()` on 3.15+).

**Existing guarantees.** Lean on invariants already enforced by the owning class or module instead of re-checking them by hand.

**Control flow.** Keep functions flat: early returns, `match` for closed sets (3.10+), `let`-free comprehensions only when they read better than the loop they replace.

**Data flow.** Return newly computed values; mutate in place only when the method name says so (`sort`, `update`). Stream with generators when a list would be large.

**Simpler alternatives.** Compare against `itertools`, `collections.abc`, `functools`, `contextlib`, and `dataclasses` before writing a custom helper; consult `python-modernize guidelines list` for idioms your floor already allows.

**Verification.** Pair changes with behavioral tests that fail first on the bug they guard.
