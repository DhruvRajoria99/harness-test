"""Refresh-recency classification: fresh / stale / unknown / not-applicable.

Absence of data is never read as staleness.  A model is only ``stale`` when we *successfully
retrieved* refresh history and it holds no completed refresh inside the window.  Permission errors,
Direct Lake models that log no refreshes, and windows longer than the service's retained history all
resolve to ``unknown`` with the reason spelled out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

FRESH, STALE, UNKNOWN, NOT_APPLICABLE = "fresh", "stale", "unknown", "not-applicable"
REFRESHABLE_MODES = {"import", "dual", "directlake"}


@dataclass
class Freshness:
    """Refresh status of one model."""

    state: str
    reason: str
    last_success: datetime | None = None
    last_attempt: datetime | None = None
    last_status: str | None = None
    days_since_success: float | None = None


def parse_time(value: str | None) -> datetime | None:
    """Parse Power BI ISO timestamps (up to 7 fractional digits, trailing Z)."""
    if not value:
        return None
    text = re.sub(r"(\.\d{6})\d+", r"\1", value.strip().replace("Z", "+00:00"))
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def classify(  # pylint: disable=too-many-arguments,too-many-return-statements
    modes: set[str],
    history: list[dict] | None,
    error: str | None,
    stale_days: float,
    retention_days: float | None,
    now: datetime,
) -> Freshness:
    """Classify a model from its storage modes and (optional) refresh history."""
    if not modes:
        return Freshness(UNKNOWN, "no partitions found in the definition")
    if not modes & REFRESHABLE_MODES:
        return Freshness(NOT_APPLICABLE, f"{'/'.join(sorted(modes))} model: nothing to refresh")
    if error:
        return Freshness(UNKNOWN, error)
    if history is None:
        return Freshness(UNKNOWN, "refresh history not fetched")

    entries = [(parse_time(h.get("startTime")), parse_time(h.get("endTime")), h.get("status") or "") for h in history]
    entries = [e for e in entries if e[0] or e[1]]
    done = [(end or start, status) for start, end, status in entries if status == "Completed"]
    last_attempt = max((e[0] or e[1] for e in entries), default=None)  # type: ignore[type-var]
    last_status = next((s for _, _, s in sorted(entries, key=lambda e: e[0] or e[1], reverse=True)), None)  # type: ignore[arg-type,return-value]
    if done:
        last_success = max(t for t, _ in done)  # type: ignore[type-var]
        days = (now - last_success).total_seconds() / 86400
        state = FRESH if days <= stale_days else STALE
        reason = (
            f"refreshed {days:.1f}d ago" if state == FRESH else f"last successful refresh {days:.1f}d ago (> {stale_days:g}d)"
        )
        return Freshness(state, reason, last_success, last_attempt, last_status, round(days, 2))
    if entries:
        return Freshness(
            STALE, f"no completed refresh in retrieved history (last status: {last_status or 'n/a'})",
            None, last_attempt, last_status,
        )  # fmt: skip
    if modes == {"directlake"}:
        return Freshness(UNKNOWN, "Direct Lake model: no refresh history returned (framing may not be logged)")
    if retention_days is not None and stale_days > retention_days:
        return Freshness(UNKNOWN, f"no history returned and the service retains only ~{retention_days:g}d, less than {stale_days:g}d")
    return Freshness(STALE, "no refresh recorded in the available history (never refreshed, or history purged)")
