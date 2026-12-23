import itertools
import random

import pytest

from overlap_detector.assignment import max_weight_assignment


def total(w, pairs):
    return sum(w[i][j] for i, j in pairs)


def brute(w):
    n, m = len(w), len(w[0])
    best = 0.0
    k = min(n, m)
    for rows in itertools.combinations(range(n), k):
        for cols in itertools.permutations(range(m), k):
            best = max(best, sum(w[r][c] for r, c in zip(rows, cols)))
    return best


def test_beats_greedy_on_the_documented_counter_example():
    # A0~B0=.90, A0~B1=.85, A1~B0=.88: greedy takes A0-B0 (0.90) and strands A1; optimum is 1.73
    w = [[0.90, 0.85], [0.88, 0.0]]
    pairs = max_weight_assignment(w)
    assert sorted(pairs) == [(0, 1), (1, 0)]
    assert total(w, pairs) == pytest.approx(1.73)


@pytest.mark.parametrize("shape", [(3, 3), (2, 5), (5, 2), (4, 4), (1, 3), (3, 1)])
def test_matches_brute_force_on_random_matrices(shape):
    rng = random.Random(7)
    for _ in range(30):
        w = [[round(rng.random(), 3) for _ in range(shape[1])] for _ in range(shape[0])]
        assert total(w, max_weight_assignment(w)) == pytest.approx(brute(w))


def test_matches_scipy_when_available():
    scipy_opt = pytest.importorskip("scipy.optimize")
    rng = random.Random(11)
    for _ in range(20):
        n, m = rng.randint(2, 12), rng.randint(2, 12)
        w = [[rng.random() for _ in range(m)] for _ in range(n)]
        rows, cols = scipy_opt.linear_sum_assignment([[-x for x in r] for r in w])
        assert total(w, max_weight_assignment(w)) == pytest.approx(sum(w[r][c] for r, c in zip(rows, cols)))


def test_empty():
    assert max_weight_assignment([]) == []
