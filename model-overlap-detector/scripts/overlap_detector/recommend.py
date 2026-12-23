"""Keeper selection and per-member actions for duplicate clusters (decision support only).

Keeper = the *freshest* of the duplicates:  refresh state  >  most recent successful refresh  >
more complete (measures, tables)  >  higher environment.  A copy is only a retirement candidate when
it is (a) a duplicate of the keeper, (b) free of logic drift from the keeper and (c) known-stale.
Everything uncertain is routed to a human with the reason attached.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from overlap_detector.cluster import Cluster
from overlap_detector.engine import Engine, PairResult
from overlap_detector.freshness import FRESH, NOT_APPLICABLE, STALE, UNKNOWN, Freshness
from overlap_detector.lifecycle import classify_workspace

ACT_RETIRE = "RETIRE_CANDIDATE"
ACT_CONSOLIDATE = "CONSOLIDATE"
ACT_VERIFY = "VERIFY"
ACT_CONFLICT = "REVIEW_CONFLICT"
ACTION_ORDER = {ACT_RETIRE: 0, ACT_CONSOLIDATE: 1, ACT_CONFLICT: 2, ACT_VERIFY: 3}
_STATE_RANK = {FRESH: 3, UNKNOWN: 2, NOT_APPLICABLE: 2, STALE: 1}


@dataclass
class MemberRec:
    """Recommendation for one non-keeper cluster member."""

    idx: int
    action: str
    reasons: list[str]
    drift: list[str]
    similarity: float
    band: str
    freshness: Freshness
    drift_kinds: list[str] = field(default_factory=list)  # parallel to ``drift``: which evidence section explains each line


@dataclass
class ClusterRec:
    """A cluster with its chosen keeper and member recommendations."""

    cluster: Cluster
    keeper: int
    keeper_basis: str
    members: list[MemberRec] = field(default_factory=list)
    all_stale: bool = False


def _ts(f: Freshness) -> float:
    return f.last_success.timestamp() if f.last_success else 0.0


def pick_keeper(engine: Engine, members: list[int], fresh: dict[str, Freshness]) -> tuple[int, str]:
    """Choose the freshest, most complete member."""

    def key(i: int) -> tuple:
        card, f = engine.cards[i], fresh[engine.cards[i].uid]
        return (_STATE_RANK[f.state], _ts(f), len(card.measures), len(card.tables), classify_workspace(card.workspace).rank)

    keeper = max(members, key=key)
    card, f = engine.cards[keeper], fresh[engine.cards[keeper].uid]
    return keeper, f"{f.reason} · {len(card.measures)} measures · {len(card.tables)} tables"


def drift_details(
    engine: Engine, member: int, keeper: int, pair: PairResult, keeper_word: str = "keeper"
) -> list[tuple[str, str]]:
    """Differences that mean the numbers may not tie out if consumers are redirected to the keeper.

    Each is ``(kind, sentence)``; the kind says which evidence section holds the exact items.
    """
    dims = [("source", s) for s in pair.source_conflicts]  # reads different data: the strongest reason a copy cannot replace the keeper
    if pair.measure.conflicts:
        names = ", ".join(n for n, _ in pair.measure.conflicts[:4])
        more = "…" if len(pair.measure.conflicts) > 4 else ""
        dims.append(("measure-logic", f"{len(pair.measure.conflicts)} same-name measure(s) with different logic: {names}{more}"))
    pm, pk = engine.prepared[member], engine.prepared[keeper]
    if pm.rels - pk.rels:
        dims.append(("rel-extra", f"{len(pm.rels - pk.rels)} relationship(s) the {keeper_word} lacks"))
    dims += [("rel-behaviour", f"relationship behaviour differs: {d}") for d in pair.rel_diffs[:3]]
    if len(pair.rel_diffs) > 3:
        dims.append(("rel-behaviour", f"... and {len(pair.rel_diffs) - 3} more relationship behaviour difference(s)"))
    types_k = {c.key: c.data_type for c in pk.card.columns if c.data_type}
    bad = [c.key for c in pm.card.columns if c.data_type and types_k.get(c.key) not in (None, c.data_type)]
    if bad:
        dims.append(("types", f"data types differ on {len(bad)} column(s): {', '.join(bad[:3])}{'…' if len(bad) > 3 else ''}"))
    if pm.card.has_rls != pk.card.has_rls:
        dims.append(("rls", "RLS present on one side only"))
    if pm.card.has_calc_groups != pk.card.has_calc_groups:
        dims.append(("calc-groups", "calculation groups present on one side only"))
    return dims


def drift_dimensions(engine: Engine, member: int, keeper: int, pair: PairResult, keeper_word: str = "keeper") -> list[str]:
    """The drift sentences only (see :func:`drift_details`)."""
    return [text for _kind, text in drift_details(engine, member, keeper, pair, keeper_word)]


def recommend_member(
    engine: Engine, member: int, keeper: int, fresh: dict[str, Freshness], stale_days: float,
    extra_drift: list[tuple[str, str]] | None = None, keeper_word: str = "keeper",
) -> MemberRec:  # fmt: skip
    """Decide what to do with one duplicate relative to the keeper (``keeper_word`` names it in the reasons)."""
    pair = engine.pair(member, keeper)
    f = fresh[engine.cards[member].uid]
    kf = fresh[engine.cards[keeper].uid]
    details = drift_details(engine, member, keeper, pair, keeper_word) + list(extra_drift or [])
    drift = [text for _kind, text in details]
    reasons = [f"{pair.band} of {keeper_word} (headline {pair.headline:.2f}, measures {pair.facets['measure']:.2f})"]
    if drift:
        action = ACT_CONFLICT
        reasons.append(f"does not tie out to the {keeper_word}; decide the source of truth before retiring")
    elif f.state == STALE:
        action = ACT_RETIRE
        reasons.append(f"stale: {f.reason}")
        reasons.append(f"{keeper_word}: {kf.reason}")
    elif f.state == FRESH:
        action = ACT_CONSOLIDATE
        reasons.append(f"both copies are actively refreshed ({f.reason}); redirect consumers to the {keeper_word} first")
    else:
        action = ACT_VERIFY
        reasons.append(f"freshness {f.state}: {f.reason}")
    return MemberRec(member, action, reasons, drift, pair.headline, pair.band, f, [kind for kind, _text in details])


def recommend(engine: Engine, clusters: list[Cluster], fresh: dict[str, Freshness], stale_days: float) -> list[ClusterRec]:
    """Recommendations for every cluster."""
    out = []
    for cl in clusters:
        keeper, basis = pick_keeper(engine, cl.members, fresh)
        rec = ClusterRec(cl, keeper, basis)
        rec.members = sorted(
            (recommend_member(engine, m, keeper, fresh, stale_days) for m in cl.members if m != keeper),
            key=lambda r: (ACTION_ORDER[r.action], -r.similarity),
        )
        rec.all_stale = all(fresh[engine.cards[m].uid].state == STALE for m in cl.members)
        out.append(rec)
    out.sort(key=lambda r: (min(ACTION_ORDER[m.action] for m in r.members), -len(r.cluster.members)))
    return out
