"""Duplicate clusters via average-linkage refinement, with a cohesion score.

The original grouped models by single-linkage connected components: if A~B and B~C then A, C land
together even when A and C barely resemble each other (visible in the CESBI run: one model had a
direct duplicate edge to only 1 of its other 4 cluster members).  Here:

1. exact / strong pairs form candidate components (connected components, as before);
2. each component is *refined* by average-linkage agglomerative clustering - two groups merge only
   if the **mean** headline between them clears ``link_threshold``.  A weak bridge no longer glues
   unrelated models together;
3. "subset" (trimmed copy) models attach directionally to their single best container;
4. every cluster reports its mean and minimum pairwise headline (cohesion), so a reviewer can see how
   tight the group really is.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations

from overlap_detector.engine import BAND_SUBSET, CLUSTER_BANDS, DUPLICATE_BANDS, Engine, PairResult


@dataclass
class Cluster:
    """A group of overlapping models (members are indices into ``engine.cards``)."""

    members: list[int]
    subsets: set[int] = field(default_factory=set)  # members attached as trimmed copies
    cohesion_avg: float = 0.0
    cohesion_min: float = 0.0
    pairs: list[PairResult] = field(default_factory=list)


def average_linkage(indices: list[int], sim: Callable[[int, int], float], threshold: float) -> list[list[int]]:
    """Agglomerative clustering; merge the closest two groups while their mean similarity >= threshold."""
    groups = [[i] for i in indices]
    while len(groups) > 1:
        best, best_pair = threshold, None
        for x, y in combinations(range(len(groups)), 2):
            mean = sum(sim(a, b) for a in groups[x] for b in groups[y]) / (len(groups[x]) * len(groups[y]))
            if mean >= best:
                best, best_pair = mean, (x, y)
        if best_pair is None:
            break
        x, y = best_pair
        groups[x] = groups[x] + groups[y]
        del groups[y]
    return groups


def _components(n: int, edges: list[tuple[int, int]]) -> list[list[int]]:
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        parent[find(a)] = find(b)
    comps: dict[int, list[int]] = {}
    touched = {i for e in edges for i in e}
    for i in sorted(touched):
        comps.setdefault(find(i), []).append(i)
    return list(comps.values())


def build_clusters(engine: Engine, pairs: list[PairResult], link_threshold: float = 0.55) -> list[Cluster]:
    """Cluster non-lifecycle, non-composite, non-system models."""
    cards = engine.cards

    def eligible(p: PairResult) -> bool:
        return not p.lifecycle and not p.composite and not p.a.system_generated and not p.b.system_generated

    def size(i: int) -> tuple[int, int]:
        return len(cards[i].measures), len(cards[i].tables)

    def headline(a: int, b: int) -> float:
        return engine.pair(a, b).headline

    dup_edges = [(p.i, p.j) for p in pairs if p.band in DUPLICATE_BANDS and eligible(p)]
    groups: list[list[int]] = []
    for comp in _components(len(cards), dup_edges):
        groups.extend(g for g in average_linkage(comp, headline, link_threshold) if len(g) >= 2)

    assign = {i: gi for gi, g in enumerate(groups) for i in g}
    subsets: dict[int, set[int]] = {}
    best: dict[int, PairResult] = {}  # child -> best container pair
    for p in pairs:
        if p.band != BAND_SUBSET or not eligible(p):
            continue
        child = p.i if size(p.i) <= size(p.j) else p.j
        prev = best.get(child)
        if prev is None or (p.facets["measure"], p.headline) > (prev.facets["measure"], prev.headline):
            best[child] = p
    for child, p in sorted(best.items(), key=lambda kv: size(kv[0]), reverse=True):  # bigger children first
        container = p.j if child == p.i else p.i
        if child in assign:
            continue
        if container in assign:
            gi = assign[container]
            groups[gi].append(child)
        else:
            groups.append([container, child])
            gi = len(groups) - 1
            assign[container] = gi
        assign[child] = gi
        subsets.setdefault(gi, set()).add(child)

    clusters = []
    for gi, members in enumerate(groups):
        pair_list = [engine.pair(a, b) for a, b in combinations(sorted(members), 2)]
        scores = [p.headline for p in pair_list]
        clusters.append(
            Cluster(
                members=sorted(members),
                subsets=subsets.get(gi, set()),
                cohesion_avg=round(sum(scores) / len(scores), 4),
                cohesion_min=round(min(scores), 4),
                pairs=[p for p in pair_list if p.band in CLUSTER_BANDS],
            )
        )
    clusters.sort(key=lambda c: (-len(c.members), -c.cohesion_avg))
    return clusters
