"""Intra-file conflict resolution (``conflicts.rs`` of the family).

Two rules can match the same tokens (``typing.Optional[list[int]]`` is both an
*optional* and a *generic-builtin* site; a nested ``X | None`` inside ``Union[...]`` is
both a union and an optional).  Survivors are chosen deterministically:

1. transitive ``supersedes`` (the superseding rule wins),
2. higher ``specificity``, 3. ``exact`` over ``check``, 4. newer ``since``, 5. rule id.

Equal spans keep only the winner; strict containment lets the *outer* finding absorb the
inner one unless the inner one explicitly supersedes it (or sits inside a preserved hole);
partial overlaps are decided by the same priority.  This runs before ``--since`` slicing so
a superseded rule can never resurface through a version filter.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, TypeVar


class ConflictCandidate(Protocol):
    @property
    def rule_id(self) -> str: ...
    @property
    def aliases(self) -> tuple[str, ...]: ...
    @property
    def start(self) -> int: ...
    @property
    def end(self) -> int: ...
    @property
    def specificity(self) -> int: ...
    @property
    def confidence_rank(self) -> int: ...
    @property
    def since_key(self) -> tuple[int, ...]: ...
    @property
    def preserved_holes(self) -> tuple[tuple[int, int], ...]: ...


def _supersedes(
    supersedes: dict[str, frozenset[str]],
    winner_id: str,
    loser_id: str,
    loser_aliases: tuple[str, ...],
) -> bool:
    closure = supersedes.get(winner_id, frozenset())
    return loser_id in closure or any(alias in closure for alias in loser_aliases)


def compare_priority(
    a: ConflictCandidate, b: ConflictCandidate, supersedes: dict[str, frozenset[str]]
) -> int:
    """Negative when ``a`` should win over ``b``, positive when ``b`` should win."""
    a_beats = _supersedes(supersedes, a.rule_id, b.rule_id, b.aliases)
    b_beats = _supersedes(supersedes, b.rule_id, a.rule_id, a.aliases)
    if a_beats != b_beats:
        return -1 if a_beats else 1
    if a.specificity != b.specificity:
        return -1 if a.specificity > b.specificity else 1
    if a.confidence_rank != b.confidence_rank:
        return -1 if a.confidence_rank > b.confidence_rank else 1
    if a.since_key != b.since_key:
        return -1 if a.since_key > b.since_key else 1
    if a.rule_id != b.rule_id:
        return -1 if a.rule_id < b.rule_id else 1
    if a.start != b.start:
        return -1 if a.start < b.start else 1
    return -1 if a.end > b.end else 1


T = TypeVar("T", bound=ConflictCandidate)


def resolve_file_conflicts(
    findings: Sequence[T], supersedes: dict[str, frozenset[str]]
) -> tuple[list[T], dict[int, T]]:
    """Return ``(survivors sorted by span, {id(loser): winner})``; the map feeds ``why``."""
    if len(findings) < 2:
        return list(findings), {}
    order = sorted(
        range(len(findings)),
        key=lambda i: (
            -(findings[i].end - findings[i].start),
            -findings[i].specificity,
            -findings[i].confidence_rank,
            tuple(-x for x in findings[i].since_key),
            findings[i].rule_id,
            findings[i].start,
            -findings[i].end,
            i,
        ),
    )
    suppressed: dict[int, T] = {}
    for pos, i in enumerate(order):
        a = findings[i]
        if id(a) in suppressed:
            continue
        for j in order[pos + 1 :]:
            b = findings[j]
            if id(b) in suppressed:
                continue
            verdict = _classify(a, b, supersedes)
            if verdict == 0:
                continue
            loser, winner = (a, b) if verdict < 0 else (b, a)
            suppressed[id(loser)] = winner
            if loser is a:
                break
    survivors = [f for f in findings if id(f) not in suppressed]
    survivors.sort(key=lambda f: (f.start, -f.end, f.rule_id))
    return survivors, suppressed


def _classify(
    a: ConflictCandidate, b: ConflictCandidate, supersedes: dict[str, frozenset[str]]
) -> int:
    """0 = compatible, -1 = ``a`` loses, 1 = ``b`` loses."""
    if a.end <= b.start or b.end <= a.start:
        return 0
    a_inside = b.start <= a.start and a.end <= b.end
    b_inside = a.start <= b.start and b.end <= a.end
    if a_inside and b_inside:
        loser = (
            a if compare_priority(a, b, supersedes) < 0 else b
        )  # co-extensive spans: higher priority wins
    elif a_inside or b_inside:
        inner, outer = (a, b) if a_inside else (b, a)
        if any(hs <= inner.start and inner.end <= he for hs, he in outer.preserved_holes):
            return 0  # the inner edit lives in a hole the outer replacement preserves verbatim
        inner_wins = _supersedes(supersedes, inner.rule_id, outer.rule_id, outer.aliases)
        loser = outer if inner_wins else inner  # default: the inner edit crosses the outer skeleton
    else:
        loser = a if compare_priority(a, b, supersedes) < 0 else b  # partial overlap
    return 1 if loser is b else -1
