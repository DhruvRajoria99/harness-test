"""Candidate-pair generation ("blocking") so scoring does not have to touch all n^2 pairs.

An inverted index maps rare keys (measure names, expression digests, table[column] identities) to the
models that contain them; only pairs sharing enough keys are scored.  Keys held by a large fraction
of the scan carry almost no signal and are skipped (they also cause the quadratic blow-up).
Below ``AUTO_THRESHOLD`` models blocking is off - exact all-pairs scoring is already fast and gives
full recall.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations

from overlap_detector.engine import Engine

AUTO_THRESHOLD = 150


def _keys(engine: Engine, idx: int) -> set[str]:
    p = engine.prepared[idx]
    keys = {f"m:{m.name_key}" for m in p.items if len(m.name_key) >= 4}
    keys |= {f"h:{m.feats.digest}" for m in p.items}
    keys |= {f"c:{c}" for c in p.columns}
    return keys


def candidate_pairs(engine: Engine, *, min_shared: int = 3, max_df_frac: float = 0.4) -> set[tuple[int, int]]:
    """Pairs of model indices that share at least ``min_shared`` non-ubiquitous keys."""
    n = len(engine.cards)
    index: dict[str, list[int]] = defaultdict(list)
    for idx in range(n):
        for key in _keys(engine, idx):
            index[key].append(idx)
    cap = max(10, int(max_df_frac * n))
    shared: Counter[tuple[int, int]] = Counter()
    for members in index.values():
        if 2 <= len(members) <= cap:
            shared.update(combinations(sorted(members), 2))
    out = {pair for pair, count in shared.items() if count >= min_shared}
    for group in engine.exact_groups():  # clones always qualify, whatever their key counts
        out.update(combinations(sorted(group), 2))
    return out


def select_pairs(engine: Engine, mode: str = "auto") -> set[tuple[int, int]] | None:
    """Return candidate pairs, or ``None`` meaning "score every pair"."""
    n = len(engine.cards)
    if mode == "off" or (mode == "auto" and n <= AUTO_THRESHOLD):
        return None
    return candidate_pairs(engine)
