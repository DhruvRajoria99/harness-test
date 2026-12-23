"""IDF-weighted set similarity.

The original tool used plain Jaccard everywhere, so a shared ``Date[Date]`` column counted exactly as
much as a shared ``Contract[RenewalRiskBand]`` column.  Here every element is weighted by how rare
it is across the scan (inverse document frequency), so shared *distinctive* content dominates and
shared boilerplate barely moves the score.

Clone-aware: documents are de-duplicated before counting.  Five identical copies of a model would
otherwise make every one of their shingles look "common" and silently down-weight the very content
that identifies the family.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Hashable, Iterable


class Idf:
    """Rarity weights ``log((N+1)/(df+1)) + 1`` over a corpus of distinct documents."""

    def __init__(self, docs: Iterable[Iterable[Hashable]]) -> None:
        df: Counter[Hashable] = Counter()
        n = 0
        for doc in docs:
            n += 1
            df.update(set(doc))
        self.n = n
        self.w: dict[Hashable, float] = {k: math.log((n + 1) / (c + 1)) + 1.0 for k, c in df.items()}
        self.default = math.log(n + 1) + 1.0  # never-seen element: maximally rare

    def mass(self, items: Iterable[Hashable]) -> float:
        """Total weight of a set."""
        w, d = self.w, self.default
        return sum(w.get(i, d) for i in items)

    def inter_mass(self, a: frozenset, b: frozenset) -> float:
        """Total weight of the intersection of two sets."""
        w, d = self.w, self.default
        return sum(w.get(i, d) for i in a & b)


def weighted_jaccard(inter: float, mass_a: float, mass_b: float) -> float:
    """``sum w(A&B) / sum w(A|B)`` from precomputed masses."""
    union = mass_a + mass_b - inter
    return inter / union if union > 0 else 0.0


def jaccard(a: frozenset | set, b: frozenset | set) -> float:
    """Plain Jaccard (empty vs empty = 0, never a free match)."""
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)
