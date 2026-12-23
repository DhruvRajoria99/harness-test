"""End-to-end analysis: engine -> pairs -> clusters -> chains -> recommendations."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from overlap_detector.blocking import select_pairs
from overlap_detector.cluster import Cluster, build_clusters
from overlap_detector.config import Settings
from overlap_detector.engine import BAND_RELATED, BAND_REVIEW, Engine, PairResult
from overlap_detector.freshness import Freshness, classify
from overlap_detector.lifecycle import PromotionChain, find_promotion_chains
from overlap_detector.model import ModelCard
from overlap_detector.recommend import ClusterRec, recommend


@dataclass
class Unscored:
    """A model that was seen but could not be analysed."""

    workspace: str
    model: str
    reason: str
    role: str = ""  # "gold" / "incubation" in the gold flow, empty in the all-vs-all flow


@dataclass
class ChainInfo:
    """A promotion chain with how far its copies have drifted apart."""

    chain: PromotionChain
    min_measure_similarity: float


@dataclass
class Result:  # pylint: disable=too-many-instance-attributes
    """Everything a run produces."""

    settings: Settings
    engine: Engine
    freshness: dict[str, Freshness]
    pairs: list[PairResult]
    clusters: list[Cluster]
    recs: list[ClusterRec]
    chains: list[ChainInfo]
    exact_groups: list[list[int]]
    review_pairs: list[PairResult]
    unscored: list[Unscored] = field(default_factory=list)
    generated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    blocking_used: bool = False

    @property
    def cards(self) -> list[ModelCard]:
        """The analysed models."""
        return self.engine.cards


def dedupe_labels(cards: list[ModelCard]) -> list[ModelCard]:
    """Keep ``workspace/name`` unique for models that carry no Fabric id (offline folders)."""
    seen: Counter[str] = Counter()
    out = []
    for card in cards:
        if card.model_id is None:
            seen[card.label] += 1
            if seen[card.label] > 1:
                card = replace(card, workspace=f"{card.workspace} ({seen[card.label]})")
        out.append(card)
    return out


def compute_freshness(
    cards: list[ModelCard],
    histories: dict[str, tuple[list[dict] | None, str | None]] | None,
    settings: Settings,
    now: datetime | None = None,
) -> dict[str, Freshness]:
    """Classify every model. ``histories`` is keyed by model uid (``None`` = not fetched)."""
    now = now or datetime.now(timezone.utc)
    out = {}
    for card in cards:
        hist, err = (histories or {}).get(card.uid, (None, None))
        out[card.uid] = classify(card.partition_modes, hist, err, settings.stale_days, settings.retention_days, now)
    return out


def analyze(
    cards: list[ModelCard],
    freshness: dict[str, Freshness] | None = None,
    settings: Settings | None = None,
    unscored: list[Unscored] | None = None,
    progress: Callable[[str], None] | None = None,
) -> Result:
    """Run the full duplicate analysis on already-parsed models."""
    settings = settings or Settings()
    say = progress or (lambda _msg: None)
    cards = dedupe_labels(cards)
    freshness = freshness if freshness is not None else compute_freshness(cards, None, settings)
    engine = Engine(cards)
    candidates = select_pairs(engine, settings.blocking)
    say(f"scoring {'all' if candidates is None else len(candidates)} pairs of {len(cards)} models"
        f"{'' if candidates is None else ' (blocking on)'}")  # fmt: skip
    pairs = engine.score_pairs(candidates)
    clusters = build_clusters(engine, pairs, settings.link_threshold)
    recs = recommend(engine, clusters, freshness, settings.stale_days)
    chains = []
    for chain in find_promotion_chains(cards):
        idx = [cards.index(m) for m in chain.members]
        sims = [engine.pair(a, b).facets["measure"] for k, a in enumerate(idx) for b in idx[k + 1 :]]
        chains.append(ChainInfo(chain, min(sims) if sims else 1.0))
    review = [
        p for p in pairs
        if p.band in (BAND_REVIEW, BAND_RELATED) and not p.lifecycle and not p.composite
        and not p.a.system_generated and not p.b.system_generated
    ]  # fmt: skip
    return Result(
        settings, engine, freshness, pairs, clusters, recs, chains, engine.exact_groups(), review,
        unscored or [], blocking_used=candidates is not None,
    )  # fmt: skip
