"""Gold-vs-incubation flow.

One or more *gold* workspaces hold the authoritative models; *incubation* workspaces hold users' own
copies. Each gold model is compared with each incubation model (and only those pairs: gold x gold and
incubation x incubation are never compared). Gold is always the keeper, so no keeper election happens;
each incubation copy gets the usual action relative to gold:

    RETIRE_CANDIDATE  identical to gold, no drift, stale
    CONSOLIDATE       identical to gold, no drift, still refreshed -> move its users to gold first
    REVIEW_CONFLICT   differs from gold (logic, data source, relationships, extra measures/tables, ...)
    VERIFY            freshness unknown

Pairs that resemble gold only partially (``needs-review``) are listed for review without an action. Models
that merely read the same source tables with different logic (``related-source``) are not copies and are not
listed under a gold model. An incubation model resembling several gold models is filed under its best match
and lists the other strong matches.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from overlap_detector.blocking import AUTO_THRESHOLD, candidate_pairs
from overlap_detector.config import Settings
from overlap_detector.engine import (
    BAND_EXACT, BAND_REVIEW, BAND_STRONG, BAND_SUBSET, CLUSTER_BANDS, Engine, PairResult,
)  # fmt: skip
from overlap_detector.freshness import Freshness
from overlap_detector.model import ModelCard
from overlap_detector.pipeline import Unscored, compute_freshness, dedupe_labels
from overlap_detector.recommend import ACTION_ORDER, recommend_member

_RANK = {BAND_EXACT: 5, BAND_STRONG: 4, BAND_SUBSET: 3, BAND_REVIEW: 2}
# "related-source" (models that merely read the same lakehouse tables with different logic) is NOT a copy relationship,
# so it never files an incubation model under a gold model. Weak matches are not listed as "also resembles" either.
_ALSO_MIN_RANK = 2

REL_EXACT = "exact copy"
REL_NEAR = "near copy"
REL_TRIMMED = "trimmed copy of gold"
REL_EXTENSION = "extension of gold (has more than gold)"
REL_SOURCE = "same design, different data source"
REL_PARTIAL = "partial overlap"

_SOURCE_DESIGN_MEASURE, _SOURCE_DESIGN_SCHEMA = 0.85, 0.60


@dataclass
class AlsoMatch:
    """Another gold model that an incubation model also resembles."""

    gold: int
    band: str
    headline: float


@dataclass
class GoldMatch:  # pylint: disable=too-many-instance-attributes
    """One incubation model related to its best-matching gold model."""

    idx: int  # incubation model, index into ``engine.cards``
    gold: int  # gold model, index into ``engine.cards``
    band: str
    relation: str
    headline: float
    measure_similarity: float
    matched_measures: int
    action: str | None  # None = partial overlap, informational only
    reasons: list[str]
    drift: list[str]
    notes: list[str]
    freshness: Freshness
    also: list[AlsoMatch] = field(default_factory=list)
    drift_kinds: list[str] = field(default_factory=list)  # parallel to ``drift``: which evidence section explains each line


@dataclass
class GoldGroup:
    """A gold model with the incubation models related to it."""

    gold: int
    copies: list[GoldMatch] = field(default_factory=list)  # duplicates, with an action
    partial: list[GoldMatch] = field(default_factory=list)  # partial overlaps, for review

    @property
    def found(self) -> int:
        """How many related incubation models this gold model has."""
        return len(self.copies) + len(self.partial)


@dataclass
class GoldResult:  # pylint: disable=too-many-instance-attributes
    """Everything the gold flow produces."""

    settings: Settings
    engine: Engine
    freshness: dict[str, Freshness]
    n_gold: int
    groups: list[GoldGroup]
    built_on_gold: list[tuple[int, int]]  # (gold, incubation) linked by composite lineage: a consumer, not a copy
    unmatched: list[int]  # incubation models with no resemblance to any gold model
    system_excluded: int
    pairs_scored: int
    blocking_used: bool
    unscored: list[Unscored] = field(default_factory=list)
    gold_selection: list[str] = field(default_factory=list)  # --gold-model selectors; empty = every gold-workspace model
    generated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def cards(self) -> list[ModelCard]:
        """All analysed models: gold first, then incubation."""
        return self.engine.cards

    @property
    def n_incubation(self) -> int:
        """Number of incubation models analysed."""
        return len(self.engine.cards) - self.n_gold

    def action_counts(self) -> dict[str, int]:
        """How many copies got each action."""
        out: dict[str, int] = defaultdict(int)
        for g in self.groups:
            for m in g.copies:
                out[m.action or ""] += 1
        return dict(out)


def _cross_candidates(engine: Engine, n_gold: int, mode: str) -> tuple[list[tuple[int, int]], bool]:
    """Gold x incubation pairs, pruned by blocking only on large estates. Returns (pairs, blocking_used)."""
    n = len(engine.cards)
    if mode == "off" or (mode == "auto" and n <= AUTO_THRESHOLD):
        return [(g, i) for g in range(n_gold) for i in range(n_gold, n)], False
    return sorted(p for p in candidate_pairs(engine) if p[0] < n_gold <= p[1]), True


def _relation(engine: Engine, p: PairResult) -> str:
    gold, inc = engine.prepared[p.i], engine.prepared[p.j]
    if p.band == BAND_EXACT:
        return REL_EXACT
    if p.band == BAND_STRONG:
        return REL_NEAR
    if p.band == BAND_SUBSET:
        return REL_TRIMMED if len(inc.items) <= len(gold.items) else REL_EXTENSION
    if p.band == BAND_REVIEW:
        same_design = p.facets["measure"] >= _SOURCE_DESIGN_MEASURE and p.facets["schema"] >= _SOURCE_DESIGN_SCHEMA
        return REL_SOURCE if p.source_conflicts and same_design else REL_PARTIAL
    return REL_PARTIAL


def _extra_drift(engine: Engine, p: PairResult) -> list[tuple[str, str]]:
    """Things the incubation copy has that gold does not: retiring it would lose them."""
    gold, inc = engine.prepared[p.i], engine.prepared[p.j]  # p.a is gold, p.b is the incubation model (gold index is lower)
    changed = {j for _i, j, _s in p.measure.conflict_pairs}  # same name as a gold measure: reported as "different logic" instead
    extras = [inc.items[j].name for j in p.measure.only_b if j not in changed]
    dims = []
    if extras:
        dims.append(("extra-measures", f"{len(extras)} measure(s) not in gold (lost if retired): {', '.join(extras[:4])}{'…' if len(extras) > 4 else ''}"))
    new_tables = sorted(inc.tables - gold.tables)
    if new_tables:
        dims.append(("extra-tables", f"{len(new_tables)} table(s) not in gold: {', '.join(new_tables[:4])}{'…' if len(new_tables) > 4 else ''}"))
    return dims


def _make_match(engine: Engine, p: PairResult, fresh: dict[str, Freshness], settings: Settings, also: list[AlsoMatch]) -> GoldMatch:
    gold, inc = p.i, p.j
    relation = _relation(engine, p)
    common = (inc, gold, p.band, relation, p.headline, p.facets["measure"], len(p.measure.matches))
    f = fresh[engine.cards[inc].uid]
    if p.band in CLUSTER_BANDS:
        rec = recommend_member(engine, inc, gold, fresh, settings.stale_days, extra_drift=_extra_drift(engine, p), keeper_word="gold")
        return GoldMatch(*common, rec.action, rec.reasons, rec.drift, list(p.warnings), f, also, rec.drift_kinds)
    reasons = [
        f"{relation}: measures {p.facets['measure']:.2f}, schema {p.facets['schema']:.2f}, "
        f"{len(p.measure.matches)} matched measure(s), {len(p.measure.conflicts)} with different logic"
    ]
    return GoldMatch(*common, None, reasons, [], list(p.warnings), f, also)  # warnings already include source conflicts


def analyze_gold(  # pylint: disable=too-many-locals,too-many-arguments,too-many-positional-arguments
    gold: list[ModelCard],
    incubation: list[ModelCard],
    histories: dict[str, tuple[list[dict] | None, str | None]] | None = None,
    settings: Settings | None = None,
    unscored: list[Unscored] | None = None,
    progress: Callable[[str], None] | None = None,
    freshness: dict[str, Freshness] | None = None,
    gold_selection: list[str] | None = None,
) -> GoldResult:
    """Compare every gold model with every incubation model."""
    settings = settings or Settings()
    say = progress or (lambda _msg: None)
    cards = dedupe_labels(list(gold) + list(incubation))
    n_gold = len(gold)
    fresh = freshness if freshness is not None else compute_freshness(cards, histories, settings)
    engine = Engine(cards)
    candidates, blocked = _cross_candidates(engine, n_gold, settings.blocking)
    say(f"scoring {len(candidates)} gold x incubation pairs ({n_gold} gold, {len(cards) - n_gold} incubation)"
        f"{' (blocking on)' if blocked else ''}")  # fmt: skip
    pairs = engine.score_pairs(candidates)

    by_inc: dict[int, list[PairResult]] = defaultdict(list)
    built: list[tuple[int, int]] = []
    for p in pairs:
        if p.a.system_generated or p.b.system_generated:
            continue
        if p.composite:
            built.append((p.i, p.j))
        elif p.band in _RANK:
            by_inc[p.j].append(p)

    groups = {g: GoldGroup(g) for g in range(n_gold) if not cards[g].system_generated}
    for plist in by_inc.values():
        plist.sort(key=lambda p: (-_RANK[p.band], -p.headline, p.i))
        best, rest = plist[0], plist[1:]
        match = _make_match(engine, best, fresh, settings,
                            [AlsoMatch(p.i, p.band, p.headline) for p in rest if _RANK[p.band] >= _ALSO_MIN_RANK])  # fmt: skip
        (groups[best.i].copies if match.action else groups[best.i].partial).append(match)
    for grp in groups.values():
        grp.copies.sort(key=lambda m: (ACTION_ORDER[m.action], -m.headline))  # type: ignore[index]
        grp.partial.sort(key=lambda m: (-_RANK[m.band], -m.headline))

    linked = set(by_inc) | {i for _, i in built}
    incubation_idx = [i for i in range(n_gold, len(cards)) if not cards[i].system_generated]
    return GoldResult(
        settings, engine, fresh, n_gold,
        sorted(groups.values(), key=lambda g: (-g.found, cards[g.gold].label.lower())),
        built, [i for i in incubation_idx if i not in linked],
        system_excluded=sum(c.system_generated for c in cards), pairs_scored=len(pairs), blocking_used=blocked,
        unscored=unscored or [], gold_selection=list(gold_selection or []),
    )  # fmt: skip
