"""Run settings."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Settings:  # pylint: disable=too-many-instance-attributes
    """Tunable knobs (defaults chosen from the plan: X=7 days)."""

    stale_days: float = 7.0
    # The per-dataset history endpoint returned months-old entries on the validated tenant, so no
    # retention limit is assumed by default. Set a value (days) if your tenant truncates history.
    retention_days: float | None = None
    history_top: int = 20
    link_threshold: float = 0.55  # average-linkage cut for duplicate clusters
    blocking: str = "auto"  # auto | on | off
    workers: int = 6
