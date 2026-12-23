from datetime import datetime, timedelta, timezone

from overlap_detector.engine import Engine
from overlap_detector.freshness import FRESH, NOT_APPLICABLE, STALE, UNKNOWN, Freshness, classify, parse_time
from overlap_detector.cluster import build_clusters
from overlap_detector.recommend import ACT_CONFLICT, ACT_CONSOLIDATE, ACT_RETIRE, ACT_VERIFY, recommend

from helpers import domain_model

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)


def ago(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")


def done(days, status="Completed"):
    return {"status": status, "startTime": ago(days + 0.01), "endTime": ago(days)}


def run(modes, history=None, error=None, x=7, retention=None):
    return classify(set(modes), history, error, x, retention, NOW)


def test_recent_success_is_fresh():
    f = run({"import"}, [done(1.5)])
    assert f.state == FRESH and f.days_since_success == 1.5


def test_old_success_is_stale():
    assert run({"import"}, [done(30)]).state == STALE


def test_latest_failure_but_recent_success_still_fresh_and_uses_the_success():
    f = run({"import"}, [done(0.1, "Failed"), done(2)])
    assert f.state == FRESH and f.last_status == "Failed"


def test_only_failures_is_stale_with_reason():
    f = run({"import"}, [done(1, "Failed"), done(2, "Failed")])
    assert f.state == STALE and "Failed" in f.reason


def test_empty_history_import_is_stale_but_direct_lake_is_unknown():
    assert run({"import"}, []).state == STALE
    assert run({"directlake"}, []).state == UNKNOWN


def test_direct_query_and_missing_modes():
    assert run({"directquery"}, []).state == NOT_APPLICABLE
    assert run(set(), []).state == UNKNOWN


def test_errors_and_unfetched_history_are_unknown_never_stale():
    assert run({"import"}, None, "no permission").state == UNKNOWN
    assert run({"import"}, None).state == UNKNOWN


def test_history_shorter_than_window_is_unknown_when_retention_set():
    assert run({"import"}, [], x=30, retention=7).state == UNKNOWN
    assert run({"import"}, [], x=5, retention=7).state == STALE


def test_parse_time_handles_seven_fraction_digits_and_z():
    assert parse_time("2026-10-19T16:11:40.7070000Z").hour == 16
    assert parse_time("bad") is None and parse_time(None) is None


# ---- recommendations -----------------------------------------------------------------------------
def fresh_map(cards, states):
    out = {}
    for card, (state, days) in zip(cards, states):
        last = NOW - timedelta(days=days) if days is not None else None
        out[card.uid] = Freshness(state, f"{state} {days}", last, last, "Completed", days)
    return out


def build(cards, states, x=7):
    e = Engine(cards)
    clusters = build_clusters(e, e.score_pairs())
    return e, recommend(e, clusters, fresh_map(cards, states), x)


def test_keeper_is_freshest_and_stale_clone_is_retire_candidate():
    cards = [domain_model("Sales", "W1", "Old"), domain_model("Sales", "W2", "New")]
    e, recs = build(cards, [(STALE, 40), (FRESH, 0.5)])
    assert e.cards[recs[0].keeper].name == "New"
    assert recs[0].members[0].action == ACT_RETIRE and not recs[0].all_stale


def test_two_fresh_copies_are_consolidate_not_retire():
    cards = [domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B")]
    _, recs = build(cards, [(FRESH, 1), (FRESH, 2)])
    assert recs[0].members[0].action == ACT_CONSOLIDATE


def test_unknown_freshness_routes_to_verify():
    cards = [domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B")]
    _, recs = build(cards, [(FRESH, 1), (UNKNOWN, None)])
    assert recs[0].members[0].action == ACT_VERIFY


def test_drift_blocks_retirement_even_when_stale():
    a = domain_model("Sales", "W1", "A", flag="Yes")
    b = domain_model("Sales", "W2", "B", flag="No")
    _, recs = build([a, b], [(FRESH, 1), (STALE, 60)])
    m = recs[0].members[0]
    assert m.action == ACT_CONFLICT and any("different logic" in d for d in m.drift)


def test_all_stale_cluster_is_flagged():
    cards = [domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B")]
    _, recs = build(cards, [(STALE, 30), (STALE, 20)])
    assert recs[0].all_stale
