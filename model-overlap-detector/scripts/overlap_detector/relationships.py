"""Behaviour-aware relationship comparison.

Two models can join the same columns yet behave differently: a bidirectional filter, an inactive
relationship (needs USERELATIONSHIP) or a different cardinality changes what the *same* DAX returns.
So relationships are compared on two levels:

* structure - which columns are joined (drives the similarity facet);
* behaviour - direction, active flag, cardinality (drives drift, which blocks retirement).
"""

from __future__ import annotations

from collections import defaultdict

from overlap_detector.model import Relationship

PARTIAL_CREDIT = 0.5  # same join, different behaviour: half a match


def group(rels: list[Relationship]) -> dict[frozenset[str], list[Relationship]]:
    """Relationships by structural key (a model may hold e.g. an active and an inactive join on one pair)."""
    out: dict[frozenset[str], list[Relationship]] = defaultdict(list)
    for r in rels:
        out[r.key].append(r)
    return out


def _same_behavior(a: list[Relationship], b: list[Relationship]) -> bool:
    return {r.behavior for r in a} == {r.behavior for r in b}


def similarity(a: list[Relationship], b: list[Relationship]) -> float:
    """Jaccard over joins, where a join with different behaviour earns only partial credit."""
    ga, gb = group(a), group(b)
    union = len(ga.keys() | gb.keys())
    if not union:
        return 0.0
    shared = sum(1.0 if _same_behavior(ga[k], gb[k]) else PARTIAL_CREDIT for k in ga.keys() & gb.keys())
    return shared / union


def _table(col: str) -> str:
    return col.split("[", 1)[0]


def _describe_flow(r: Relationship) -> str:
    if r.flow == "both":
        return "both directions"
    src, tgt = r.behavior[0][0], r.behavior[1][0]
    arrow = f"{_table(src)} -> {_table(tgt)}"
    return arrow if r.flow == "one" else f"{arrow} (automatic)"


def _changes(a: list[Relationship], b: list[Relationship]) -> list[tuple[frozenset[str], list[Relationship], list[Relationship], str]]:
    """Joins both models have whose behaviour differs: ``(key, a's relationships, b's relationships, what differs)``."""
    ga, gb = group(a), group(b)
    out = []
    for key in sorted(ga.keys() & gb.keys(), key=sorted):
        ra, rb = ga[key], gb[key]
        if _same_behavior(ra, rb):
            continue
        x, y = ra[0], rb[0]
        parts = []
        if _describe_flow(x) != _describe_flow(y):
            parts.append(f"filter direction {_describe_flow(x)} vs {_describe_flow(y)}")
        elif (x.behavior[0][1], x.behavior[1][1]) != (y.behavior[0][1], y.behavior[1][1]):
            parts.append(f"cardinality {x.behavior[0][1]}:{x.behavior[1][1]} vs {y.behavior[0][1]}:{y.behavior[1][1]}")
        if {r.active for r in ra} != {r.active for r in rb}:
            parts.append(f"{'active' if x.active else 'inactive'} vs {'active' if y.active else 'inactive'}")
        out.append((key, ra, rb, "; ".join(parts) or "behaviour differs"))
    return out


def differences(a: list[Relationship], b: list[Relationship]) -> list[str]:
    """Human-readable behaviour differences on joins both models have."""
    return [f"{' ~ '.join(sorted(key))}: {what}" for key, _ra, _rb, what in _changes(a, b)]


def describe(r: Relationship) -> dict:
    """One relationship as display data (original casing, how it filters)."""
    flow = {"both": "both directions", "auto": "automatic"}.get(r.flow, "one direction")
    return {
        "from": r.from_label or r.from_col, "to": r.to_label or r.to_col,
        "cardinality": f"{r.from_card}:{r.to_card}", "filter": flow, "active": r.active,
    }  # fmt: skip


def compare(a: list[Relationship], b: list[Relationship]) -> dict:
    """Exact relationship differences: joins only in ``a``, only in ``b``, and joins in both that behave differently."""
    ga, gb = group(a), group(b)
    return {
        "only_a": [describe(r) for k in sorted(ga.keys() - gb.keys(), key=sorted) for r in ga[k]],
        "only_b": [describe(r) for k in sorted(gb.keys() - ga.keys(), key=sorted) for r in gb[k]],
        "changed": [
            {"a": [describe(r) for r in ra], "b": [describe(r) for r in rb], "what": what} for _k, ra, rb, what in _changes(a, b)
        ],
        "shared": len(ga.keys() & gb.keys()),
    }  # fmt: skip
