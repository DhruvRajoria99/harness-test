"""Optimal one-to-one assignment (Hungarian / Kuhn-Munkres), pure Python.

Why this instead of the original's Kuhn augmenting-path matcher?  That one maximises the *number*
of matched measures, not the *total similarity*.  Example (A0~B0=.90, A0~B1=.85, A1~B0=.88):
a cardinality matcher is happy with either {A0-B0} (one match) or {A0-B1, A1-B0} (two matches) and
cannot tell a 0.90 match from an 0.85 one; picking by total similarity gives {A0-B1, A1-B0} = 1.73
and, when counts tie, always prefers the better pairs.  The Hungarian algorithm solves exactly
"maximise total weight" in O(n^2 m).
"""

from __future__ import annotations


def _hungarian_min(cost: list[list[float]]) -> list[tuple[int, int]]:
    """Minimum-cost assignment for an n x m matrix with n <= m (e-maxx potentials formulation)."""
    n, m = len(cost), len(cost[0])
    inf = float("inf")
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    p, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
    return [(p[j] - 1, j - 1) for j in range(1, m + 1) if p[j] != 0]


def max_weight_assignment(weights: list[list[float]]) -> list[tuple[int, int]]:
    """Return ``(row, col)`` pairs maximising the total weight; handles rectangular matrices."""
    if not weights or not weights[0]:
        return []
    n, m = len(weights), len(weights[0])
    if n <= m:
        return sorted(_hungarian_min([[-w for w in row] for row in weights]))
    transposed = [[-weights[i][j] for i in range(n)] for j in range(m)]
    return sorted((i, j) for j, i in _hungarian_min(transposed))
