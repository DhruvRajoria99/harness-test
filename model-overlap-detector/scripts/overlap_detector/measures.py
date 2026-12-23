"""Measure-level comparison: IDF-weighted multi-view similarity + optimal assignment.

Per measure pair we blend four views of the same expression:
  content  (40%)  IDF-weighted Jaccard of 3-token shingles  - order-aware, rare phrases dominate
  shape    (20%)  same over the name-abstracted token stream - renamed clones still line up
  refs     (30%)  IDF-weighted Jaccard of ``table[column]`` references
  funcs    (10%)  Jaccard of functions used
Identical canonical DAX is exactly 1.0 (hash equality, no scoring needed).  Identical *shape* on a
non-trivial expression gets a "structural twin" floor so a renamed-table clone is not lost.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from overlap_detector.assignment import max_weight_assignment
from overlap_detector.dax import DaxFeatures, extract
from overlap_detector.model import Measure, norm_key
from overlap_detector.weights import Idf, jaccard, weighted_jaccard

MATCH_FLOOR = 0.60  # a measure pair counts as "matched" at/above this (soft, vs the original's hard 0.80)
CONFLICT_CEIL = 0.95  # same name but similarity below this = the copies disagree on the logic
_VIEW_WEIGHTS = {"content": 0.40, "shape": 0.20, "refs": 0.30, "funcs": 0.10}
_TWIN_MIN_TOKENS, _TWIN_FLOOR, _TWIN_REF_BONUS = 8, 0.65, 0.25
_AGG_PENALTY = 0.6
_NAME_BONUS = 0.02  # tie-breaker only: prefers pairing same-named measures among equally good options

GENERIC_NAMES = frozenset("total count sum amount value measure result kpi average max min".split())
GENERIC_REFS = frozenset(
    "id key code name date value amount total count sum status type description flag number quantity "
    "price region category year month day created modified updated".split()
)  # fmt: skip


@dataclass
class IdfSet:
    """The three rarity tables used for measure comparison."""

    content: Idf
    shape: Idf
    refs: Idf

    @classmethod
    def build(cls, measures: list[Measure]) -> IdfSet:
        """Build from every measure in the scan, one document per *distinct* expression."""
        unique = {f.digest: f for f in (extract(m.dax) for m in measures) if f.n_tokens}
        feats = list(unique.values())
        return cls(
            Idf(f.shingles for f in feats),
            Idf(f.shape for f in feats),
            Idf(f.refs for f in feats),
        )


@dataclass(eq=False)
class MeasureItem:  # pylint: disable=too-many-instance-attributes
    """A measure prepared for fast comparison (features + precomputed IDF masses)."""

    name: str
    name_key: str
    feats: DaxFeatures
    weight: float
    mass_content: float
    mass_shape: float
    mass_refs: float
    dax: str = ""  # the raw expression, kept so the evidence report can show it
    table: str = ""


def _informativeness(name: str, feats: DaxFeatures) -> float:
    """Generic names ("Total") count less; complex logic counts more."""
    words = [w.lower() for w in re.findall(r"[A-Za-z][a-z]+|[A-Z]+(?![a-z])|\d+", name)]
    generic = (sum(w in GENERIC_NAMES for w in words) / len(words)) if words else 0.0
    return (1.0 - 0.6 * generic * generic) * (1.0 + 0.1 * min(len(feats.funcs) + len(feats.refs), 6))


def prepare(measures: list[Measure], idf: IdfSet) -> list[MeasureItem]:
    """Turn raw measures into comparison items (empty-DAX measures are dropped)."""
    items = []
    for m in measures:
        f = extract(m.dax)
        if f.n_tokens == 0:
            continue
        items.append(
            MeasureItem(
                m.name,
                norm_key(m.name),
                f,
                _informativeness(m.name, f),
                idf.content.mass(f.shingles),
                idf.shape.mass(f.shape),
                idf.refs.mass(f.refs),
                m.dax,
                m.table,
            )
        )
    return items


def measure_similarity(a: MeasureItem, b: MeasureItem, idf: IdfSet) -> float:
    """Similarity in [0, 1] between two prepared measures."""
    fa, fb = a.feats, b.feats
    if fa.digest == fb.digest:
        return 1.0
    shared_sh = fa.shingles & fb.shingles
    shared_refs = fa.refs & fb.refs
    same_shape = fa.shape_digest == fb.shape_digest
    if not shared_sh and not shared_refs and not same_shape:
        return 0.0
    w = idf.content.w
    d = idf.content.default
    content = weighted_jaccard(sum(w.get(s, d) for s in shared_sh), a.mass_content, b.mass_content)
    shape = weighted_jaccard(idf.shape.inter_mass(fa.shape, fb.shape), a.mass_shape, b.mass_shape)
    refs = (
        weighted_jaccard(sum(idf.refs.w.get(r, idf.refs.default) for r in shared_refs), a.mass_refs, b.mass_refs)
        if fa.refs and fb.refs
        else None
    )
    funcs = jaccard(fa.funcs, fb.funcs) if (fa.funcs or fb.funcs) else None
    views = {"content": content, "shape": shape, "refs": refs, "funcs": funcs}
    active = {k: v for k, v in views.items() if v is not None}
    score = sum(_VIEW_WEIGHTS[k] * v for k, v in active.items()) / sum(_VIEW_WEIGHTS[k] for k in active)
    if same_shape and min(fa.n_tokens, fb.n_tokens) >= _TWIN_MIN_TOKENS:
        score = max(score, _TWIN_FLOOR + _TWIN_REF_BONUS * (refs or 0.0))
    if fa.aggs and fb.aggs and fa.aggs.isdisjoint(fb.aggs) and shared_refs:
        score *= _AGG_PENALTY  # SUM(x) vs AVERAGE(x): same column, incompatible aggregator
    return round(min(1.0, score), 4)


def is_ref_backed(a: DaxFeatures, b: DaxFeatures) -> bool:
    """True if a matched pair shares genuine reference evidence, not just a similar shape."""
    if a.digest == b.digest:
        return True
    shared = a.refs & b.refs
    if any(not r.startswith("[") for r in shared):  # a table-qualified column/measure is unambiguous
        return True
    return any(r.strip("[]") not in GENERIC_REFS for r in shared)


@dataclass
class MeasureMatch:
    """Result of matching two models' measure sets."""

    similarity: float = 0.0
    containment: float = 0.0
    matches: list[tuple[str, str, float, bool]] = field(default_factory=list)  # (a, b, score, ref_backed)
    conflicts: list[tuple[str, float]] = field(default_factory=list)  # same name, different logic
    unmatched_a: int = 0
    unmatched_b: int = 0
    # Index-level detail (positions in the two prepared item lists) for the evidence report.
    pairs: list[tuple[int, int, float]] = field(default_factory=list)  # matched (i in a, j in b, score)
    conflict_pairs: list[tuple[int, int, float]] = field(default_factory=list)  # same-name pairs that differ (i, j, score)
    only_a: list[int] = field(default_factory=list)  # items of a with no match in b
    only_b: list[int] = field(default_factory=list)

    @property
    def ref_backed(self) -> int:
        """Number of matched pairs with real reference evidence."""
        return sum(1 for m in self.matches if m[3])


def _components(edges: dict[tuple[int, int], float], size_a: int) -> list[tuple[list[int], list[int]]]:
    """Connected components of the bipartite 'above floor' graph (so each Hungarian solve stays tiny)."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in edges:
        parent[find(i)] = find(size_a + j)
    groups: dict[int, tuple[set[int], set[int]]] = defaultdict(lambda: (set(), set()))
    for i, j in edges:
        root = find(i)
        groups[root][0].add(i)
        groups[root][1].add(j)
    return [(sorted(rows), sorted(cols)) for rows, cols in groups.values()]


def _exact_multiset_match(a: list[MeasureItem], b: list[MeasureItem]) -> MeasureMatch:
    """Fast path: both models hold exactly the same set of expressions - pair them by digest."""
    by_digest: dict[str, list[int]] = defaultdict(list)
    for j, item in enumerate(b):
        by_digest[item.feats.digest].append(j)
    matches = []
    pairs = []
    for i, item in enumerate(a):
        pool = by_digest[item.feats.digest]
        pick = next((j for j in pool if b[j].name_key == item.name_key), pool[0])
        pool.remove(pick)
        matches.append((item.name, b[pick].name, 1.0, True))
        pairs.append((i, pick, 1.0))
    return MeasureMatch(1.0, 1.0, matches, pairs=pairs)


def match_measures(a: list[MeasureItem], b: list[MeasureItem], idf: IdfSet, floor: float = MATCH_FLOOR) -> MeasureMatch:
    """Optimal one-to-one match; similarity = matched/larger model, containment = matched/smaller model."""
    if not a or not b:
        return MeasureMatch(unmatched_a=len(a), unmatched_b=len(b), only_a=list(range(len(a))), only_b=list(range(len(b))))
    if Counter(m.feats.digest for m in a) == Counter(m.feats.digest for m in b):
        return _exact_multiset_match(a, b)

    raw: dict[tuple[int, int], float] = {}
    for i, ma in enumerate(a):
        for j, mb in enumerate(b):
            s = measure_similarity(ma, mb, idf)
            if s >= floor:
                raw[(i, j)] = s

    pairs: list[tuple[int, int]] = []
    for rows, cols in _components(raw, len(a)):
        if len(rows) == 1 and len(cols) == 1:
            pairs.append((rows[0], cols[0]))
            continue
        matrix = [
            [raw[(i, j)] + (_NAME_BONUS if a[i].name_key == b[j].name_key else 0.0) if (i, j) in raw else 0.0 for j in cols]
            for i in rows
        ]
        pairs.extend((rows[r], cols[c]) for r, c in max_weight_assignment(matrix) if (rows[r], cols[c]) in raw)

    matches, matched_weight, matched_pairs = [], 0.0, []
    for i, j in sorted(pairs, key=lambda p: -raw[p]):
        matches.append((a[i].name, b[j].name, raw[(i, j)], is_ref_backed(a[i].feats, b[j].feats)))
        matched_pairs.append((i, j, raw[(i, j)]))
        matched_weight += min(a[i].weight, b[j].weight) * raw[(i, j)]
    total_a, total_b = sum(m.weight for m in a), sum(m.weight for m in b)

    conflicts, conflict_pairs = [], []
    b_by_name = {m.name_key: j for j, m in enumerate(b)}
    for i, ma in enumerate(a):
        j = b_by_name.get(ma.name_key)
        if j is None or ma.feats.digest == b[j].feats.digest:
            continue
        s = raw.get((i, j)) or measure_similarity(ma, b[j], idf)
        if s < CONFLICT_CEIL:
            conflicts.append((ma.name, round(s, 4)))
            conflict_pairs.append((i, j, round(s, 4)))
    matched_a, matched_b = {p[0] for p in matched_pairs}, {p[1] for p in matched_pairs}
    return MeasureMatch(
        similarity=round(matched_weight / max(total_a, total_b), 4),
        containment=round(min(1.0, matched_weight / min(total_a, total_b)), 4),
        matches=matches,
        conflicts=conflicts,
        unmatched_a=len(a) - len(matches),
        unmatched_b=len(b) - len(matches),
        pairs=matched_pairs,
        conflict_pairs=conflict_pairs,
        only_a=[i for i in range(len(a)) if i not in matched_a],
        only_b=[j for j in range(len(b)) if j not in matched_b],
    )
