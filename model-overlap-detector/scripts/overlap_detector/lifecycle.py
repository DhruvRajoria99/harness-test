"""
A model promoted through ``Sales-dev -> Sales-test -> Sales-prod`` is a healthy pipeline, not a
duplicate to clean up.  Workspace names are classified into ``(family, environment)`` conservatively:
an environment token is stripped only when it is terminal and delimiter-bounded.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from overlap_detector.model import ModelCard, norm_key

ENV_RANK = {"prod": 5, "ppe": 4, "preprod": 4, "staging": 3, "test": 3, "qa": 3, "uat": 3, "sit": 3,
            "acc": 3, "base": 3, "dev": 2, "feat": 1}  # fmt: skip
_ENV_ALIASES = {"prod": "prod", "prd": "prod", "production": "prod", "ppe": "ppe", "preprod": "preprod",
                "pre-prod": "preprod", "staging": "staging", "stg": "staging", "test": "test", "tst": "test",
                "qa": "qa", "uat": "uat", "sit": "sit", "acc": "acc", "dev": "dev", "develop": "dev",
                "development": "dev"}  # fmt: skip
_DELIM = r"[ _.\-]"
_FEAT_RE = re.compile(rf"(?:^|{_DELIM})(?:feat|feature)(?:{_DELIM}|$)")
_TRAILING_ENV_RE = re.compile(
    rf"{_DELIM}(" + "|".join(re.escape(t) for t in sorted(_ENV_ALIASES, key=len, reverse=True)) + r")$"
)


@dataclass(frozen=True)
class EnvInfo:
    """A workspace's inferred promotion family and environment."""

    family: str
    env: str

    @property
    def rank(self) -> int:
        """Higher = closer to production."""
        return ENV_RANK.get(self.env, 3)


def _family(text: str) -> str:
    return re.sub(rf"{_DELIM}+", " ", text.lower()).strip()


def classify_workspace(workspace: str) -> EnvInfo:
    """Classify a workspace name into ``(family, environment)``."""
    low = workspace.lower().strip()
    if (feat := _FEAT_RE.search(low)) is not None:
        return EnvInfo(_family(low[: feat.start()].strip(" _.-") or low), "feat")
    if (trailing := _TRAILING_ENV_RE.search(low)) is not None:
        return EnvInfo(_family(low[: trailing.start()].strip(" _.-") or low), _ENV_ALIASES[trailing.group(1)])
    return EnvInfo(_family(low), "base")


def is_lifecycle_candidate(a: ModelCard, b: ModelCard) -> bool:
    """Same item name in sibling workspaces of one family but different environments."""
    ea, eb = classify_workspace(a.workspace), classify_workspace(b.workspace)
    return ea.family == eb.family and ea.env != eb.env and norm_key(a.name) == norm_key(b.name)


@dataclass
class PromotionChain:
    """Same-item models spanning >= 2 environments of one workspace family."""

    family: str
    item: str
    members: list[ModelCard]

    @property
    def environments(self) -> list[str]:
        """Sorted distinct environments present."""
        return sorted({classify_workspace(c.workspace).env for c in self.members})

    @property
    def representative(self) -> ModelCard:
        """Highest-environment member."""
        return max(self.members, key=lambda c: (classify_workspace(c.workspace).rank, len(c.measures)))


def find_promotion_chains(cards: list[ModelCard]) -> list[PromotionChain]:
    """Group models into promotion chains."""
    groups: dict[tuple[str, str], list[ModelCard]] = defaultdict(list)
    for card in cards:
        groups[(classify_workspace(card.workspace).family, norm_key(card.name))].append(card)
    return [
        PromotionChain(family, item, members)
        for (family, item), members in groups.items()
        if len(members) >= 2 and len({classify_workspace(c.workspace).env for c in members}) >= 2
    ]
