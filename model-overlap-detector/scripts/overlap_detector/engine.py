"""Pair scoring engine: five facets -> headline -> evidence-gated band.

Pipeline per scan:  prepare once (tokenise, IDF, fingerprints)  ->  score candidate pairs  ->  bands.
Band *labels* are gated by evidence, not by the blended headline (kept from the original design):
schema- or source-overlap alone can never produce a duplicate.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from overlap_detector import relationships, sources
from overlap_detector.lifecycle import is_lifecycle_candidate
from overlap_detector.measures import IdfSet, MeasureItem, MeasureMatch, match_measures, prepare
from overlap_detector.model import ModelCard, norm_key
from overlap_detector.weights import Idf, jaccard, weighted_jaccard

FACET_WEIGHTS = {"measure": 0.40, "schema": 0.20, "source_logical": 0.22, "source_physical": 0.08, "rel": 0.10}

BAND_EXACT, BAND_STRONG, BAND_SUBSET = "exact-clone", "strong-duplicate", "subset"
BAND_RELATED, BAND_REVIEW, BAND_UNRELATED = "related-source", "needs-review", "unrelated"
DUPLICATE_BANDS = {BAND_EXACT, BAND_STRONG}
CLUSTER_BANDS = DUPLICATE_BANDS | {BAND_SUBSET}

_EXACT_MEASURE = _EXACT_SCHEMA = 0.95
_STRONG_MEASURE, _STRONG_SUPPORT = 0.55, 0.50
_SUBSET_CONTAIN, _SUBSET_SCHEMA = 0.80, 0.40
_RELATED_SOURCE, _RELATED_MEASURE = 0.60, 0.30
_REVIEW_HEADLINE, _REVIEW_MEASURE = 0.45, 0.85
_REVIEW_MIN_MATCHED, _REVIEW_CONTAIN = 5, 0.40  # partial overlap that is real evidence, not just a score
_LIFECYCLE_MEASURE = 0.60
MIN_DUP_MEASURES = 3  # ref-backed matches required before a strong/subset claim


@dataclass(eq=False)
class Prepared:  # pylint: disable=too-many-instance-attributes
    """A model with everything precomputed for comparison."""

    card: ModelCard
    items: list[MeasureItem]
    tables: frozenset[str]
    columns: frozenset[str]
    rels: frozenset[frozenset[str]]
    mass_tables: float = 0.0
    mass_columns: float = 0.0
    fingerprint: str = ""
    measure_fingerprint: str = ""
    schema_fingerprint: str = ""


@dataclass(eq=False)
class PairResult:  # pylint: disable=too-many-instance-attributes
    """Scored result for one model pair."""

    i: int
    j: int
    a: ModelCard
    b: ModelCard
    facets: dict[str, float]
    headline: float
    band: str
    lifecycle: bool
    composite: bool
    identical: bool
    measure: MeasureMatch
    warnings: list[str] = field(default_factory=list)
    rel_diffs: list[str] = field(default_factory=list)  # same join, different filter direction / active / cardinality
    source_conflicts: list[str] = field(default_factory=list)  # reads different data (connection / table / view)


def _digest(*parts: object) -> str:
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:16]


def classify_band(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    measure_sim: float, contain: float, schema: float, src_logical: float, headline: float,
    ref_backed: int, physical_mismatch: bool,
) -> str:  # fmt: skip
    """Evidence-gated decision cascade."""
    support = max(schema, src_logical)
    has_evidence = ref_backed >= MIN_DUP_MEASURES
    if not physical_mismatch:  # merging across a real physical boundary can lose data - never actionable
        if measure_sim >= _EXACT_MEASURE and schema >= _EXACT_SCHEMA:
            return BAND_EXACT
        if has_evidence and measure_sim >= _STRONG_MEASURE and support >= _STRONG_SUPPORT:
            return BAND_STRONG
        if has_evidence and contain >= _SUBSET_CONTAIN and schema >= _SUBSET_SCHEMA and measure_sim < _STRONG_MEASURE:
            return BAND_SUBSET
    if src_logical >= _RELATED_SOURCE and measure_sim < _RELATED_MEASURE:
        return BAND_RELATED
    if measure_sim >= _REVIEW_MEASURE or headline >= _REVIEW_HEADLINE:
        return BAND_REVIEW
    if ref_backed >= _REVIEW_MIN_MATCHED and contain >= _REVIEW_CONTAIN:
        return BAND_REVIEW
    return BAND_UNRELATED


class Engine:
    """Holds the prepared corpus and scores pairs on demand (memoised)."""

    def __init__(self, cards: list[ModelCard]) -> None:
        self.cards = cards
        self.idf = IdfSet.build([m for c in cards for m in c.measures])
        shells = [self._shell(c) for c in cards]
        # clone-aware schema IDF: one document per distinct schema
        distinct = {s.schema_fingerprint: s for s in shells}.values()
        self.idf_tables = Idf(s.tables for s in distinct)
        self.idf_columns = Idf(s.columns for s in distinct)
        for s in shells:
            s.mass_tables = self.idf_tables.mass(s.tables)
            s.mass_columns = self.idf_columns.mass(s.columns)
        self.prepared = shells
        self._name_counts = Counter(c.name.strip().lower() for c in cards)
        self._cache: dict[tuple[int, int], PairResult] = {}

    def _shell(self, card: ModelCard) -> Prepared:
        items = prepare(card.measures, self.idf)
        tables = frozenset(norm_key(t) for t in card.tables)
        columns = frozenset(c.key for c in card.columns)
        rels = frozenset(r.key for r in card.relationships)
        digests = sorted(m.feats.digest for m in items)
        schema_fp = _digest(sorted(tables), sorted(columns))
        return Prepared(
            card, items, tables, columns, rels,
            fingerprint=_digest(schema_fp, digests, sorted(repr(r.behavior) for r in card.relationships)),
            measure_fingerprint=_digest(digests),
            schema_fingerprint=schema_fp,
        )  # fmt: skip

    def exact_groups(self) -> list[list[int]]:
        """Models with byte-identical (normalised) schema + measures + relationships, found in O(n)."""
        groups: dict[str, list[int]] = {}
        for idx, p in enumerate(self.prepared):
            groups.setdefault(p.fingerprint, []).append(idx)
        return [g for g in groups.values() if len(g) > 1]

    def _composite(self, a: ModelCard, b: ModelCard) -> bool:
        def built_on(x: ModelCard, y: ModelCard) -> bool:
            return y.name.strip().lower() in x.derived_from and self._name_counts[y.name.strip().lower()] == 1

        return built_on(a, b) or built_on(b, a)

    def pair(self, i: int, j: int) -> PairResult:
        """Score (memoised) the pair ``(i, j)``."""
        if i > j:
            i, j = j, i
        key = (i, j)
        if key not in self._cache:
            self._cache[key] = self._score(i, j)
        return self._cache[key]

    def _score(self, i: int, j: int) -> PairResult:  # pylint: disable=too-many-locals
        pa, pb = self.prepared[i], self.prepared[j]
        a, b = pa.card, pb.card
        identical = pa.fingerprint == pb.fingerprint
        measure = match_measures(pa.items, pb.items, self.idf)
        schema = round(
            (
                weighted_jaccard(self.idf_tables.inter_mass(pa.tables, pb.tables), pa.mass_tables, pb.mass_tables)
                + weighted_jaccard(self.idf_columns.inter_mass(pa.columns, pb.columns), pa.mass_columns, pb.mass_columns)
            )
            / 2,
            4,
        )
        facets = {
            "measure": measure.similarity,
            "schema": schema,
            "source_logical": round(jaccard(a.source_logical, b.source_logical), 4),
            "source_physical": round(jaccard(a.source_physical, b.source_physical), 4),
            "rel": round(relationships.similarity(a.relationships, b.relationships), 4),
        }
        has = {
            "measure": bool(pa.items) and bool(pb.items),
            "schema": bool(a.tables) and bool(b.tables),
            "source_logical": bool(a.source_logical) and bool(b.source_logical),
            "source_physical": bool(a.source_physical) and bool(b.source_physical),
            "rel": bool(a.relationships) and bool(b.relationships),
        }
        active = [(n, w) for n, w in FACET_WEIGHTS.items() if has[n]]
        headline = round(sum(w * facets[n] for n, w in active) / sum(w for _, w in active), 4) if active else 0.0
        source_conflicts = sources.conflicts(a, b)
        physical_mismatch = bool(source_conflicts)  # reads different data: never a consolidation candidate
        band = classify_band(
            facets["measure"], measure.containment, schema, facets["source_logical"], headline,
            measure.ref_backed, physical_mismatch,
        )  # fmt: skip
        rel_diffs = relationships.differences(a.relationships, b.relationships)
        if (rel_diffs or measure.conflicts) and band == BAND_EXACT and measure.ref_backed >= MIN_DUP_MEASURES:
            band = BAND_STRONG  # "exact" means nothing differs: a changed measure or a different filter makes it a near-copy
        if identical and not physical_mismatch:
            band = BAND_EXACT
        return PairResult(
            i, j, a, b, facets, headline, band,
            lifecycle=is_lifecycle_candidate(a, b) and facets["measure"] >= _LIFECYCLE_MEASURE,
            composite=self._composite(a, b),
            identical=identical,
            measure=measure,
            warnings=_warnings(a, b, source_conflicts, len(rel_diffs)),
            rel_diffs=rel_diffs,
            source_conflicts=source_conflicts,
        )  # fmt: skip

    def score_pairs(
        self, candidates: Iterable[tuple[int, int]] | None = None, progress: Callable[[int, int], None] | None = None
    ) -> list[PairResult]:
        """Score candidate pairs (all pairs when ``None``), best headline first."""
        n = len(self.cards)
        todo = list(candidates) if candidates is not None else [(i, j) for i in range(n) for j in range(i + 1, n)]
        results = []
        for k, (i, j) in enumerate(todo, 1):
            results.append(self.pair(i, j))
            if progress and k % 50 == 0:
                progress(k, len(todo))
        results.sort(key=lambda r: r.headline, reverse=True)
        return results


def _warnings(a: ModelCard, b: ModelCard, source_conflicts: list[str], rel_diff_count: int = 0) -> list[str]:
    notes = list(source_conflicts)
    if rel_diff_count:
        notes.append(f"{rel_diff_count} relationship(s) join the same columns but filter differently (direction / active / cardinality)")
    if a.has_rls != b.has_rls:
        notes.append("different RLS (one model has row-level security, the other does not)")
    if a.has_calc_groups != b.has_calc_groups:
        notes.append("different calculation groups")
    if a.partition_modes and b.partition_modes and a.partition_modes != b.partition_modes:
        notes.append(f"different storage mode ({'/'.join(sorted(a.partition_modes))} vs {'/'.join(sorted(b.partition_modes))})")
    return notes
