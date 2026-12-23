from datetime import datetime, timezone

from overlap_detector import relationships as rel
from overlap_detector.cluster import build_clusters
from overlap_detector.engine import BAND_EXACT, BAND_STRONG, Engine
from overlap_detector.freshness import FRESH, STALE, Freshness
from overlap_detector.recommend import ACT_CONFLICT, recommend
from overlap_detector.tmdl import parse_relationships

BOTH = ["crossFilteringBehavior: bothDirections"]


def parse(text):
    return parse_relationships(text)


def r(frm, to, *props):
    return parse("relationship x\n\tfromColumn: {}\n\ttoColumn: {}\n{}".format(frm, to, "".join(f"\t{p}\n" for p in props)))


def test_defaults_are_many_to_one_one_direction_active():
    x = r("Fact.Key", "Dim.Key")[0]
    assert (x.from_card, x.to_card, x.flow, x.active) == ("many", "one", "one", True)


def test_one_direction_filters_travel_from_the_to_side_to_the_from_side():
    x = r("Fact.Key", "Dim.Key")[0]
    assert x.behavior[0][0].startswith("dim") and x.behavior[1][0].startswith("fact")


def test_same_join_stated_in_reverse_is_a_different_filter_direction():
    # A: Fact(many) -> Dim(one): dim filters fact.  B: from/to swapped with default cardinalities:
    # now fact filters dim.  Same columns, opposite behaviour -> must NOT look equal.
    a = r("Fact.Key", "Dim.Key")
    b = r("Dim.Key", "Fact.Key")
    assert a[0].key == b[0].key and a[0].behavior != b[0].behavior
    assert "filter direction" in rel.differences(a, b)[0]


def test_swapping_from_and_to_flips_a_one_direction_filter_even_with_swapped_cardinality():
    # Microsoft: with OneDirection, rows selected on the 'To' end filter the 'From' end. So stating the join
    # in reverse (and swapping cardinality to match) still reverses who filters whom.
    a = r("Fact.Key", "Dim.Key")
    b = r("Dim.Key", "Fact.Key", "fromCardinality: one", "toCardinality: many")
    assert a[0].behavior != b[0].behavior and "filter direction" in rel.differences(a, b)[0]


def test_bidirectional_is_symmetric_but_differs_from_one_direction():
    a, b = r("Fact.Key", "Dim.Key", *BOTH), r("Dim.Key", "Fact.Key", "fromCardinality: one", "toCardinality: many", *BOTH)
    assert a[0].behavior == b[0].behavior
    assert "both directions" in rel.differences(r("Fact.Key", "Dim.Key"), a)[0]


def test_inactive_and_cardinality_differences_are_described():
    assert "inactive" in rel.differences(r("F.K", "D.K"), r("F.K", "D.K", "isActive: false"))[0]
    assert "cardinality" in rel.differences(r("F.K", "D.K"), r("F.K", "D.K", "fromCardinality: one"))[0]


def test_behaviour_difference_earns_partial_credit_not_full():
    same = rel.similarity(r("F.K", "D.K"), r("F.K", "D.K"))
    diff = rel.similarity(r("F.K", "D.K"), r("F.K", "D.K", *BOTH))
    none = rel.similarity(r("F.K", "D.K"), r("X.K", "Y.K"))
    assert same == 1.0 and diff == rel.PARTIAL_CREDIT and none == 0.0


def test_missing_relationships_never_count_as_a_match():
    assert rel.similarity([], []) == 0.0


# ---- effect on the duplicate decision ------------------------------------------------------------
from helpers import domain_model  # noqa: E402


def test_clone_with_different_filter_direction_is_not_an_exact_clone():
    a = domain_model("Sales", "W1", "A")
    b = domain_model("Sales", "W2", "B", rel_props=BOTH)
    e = Engine([a, b])
    p = e.pair(0, 1)
    assert not p.identical and p.band == BAND_STRONG and p.band != BAND_EXACT
    assert p.rel_diffs and any("filter" in w for w in p.warnings)
    assert p.facets["rel"] == rel.PARTIAL_CREDIT
    assert e.exact_groups() == []


def test_identical_models_still_exact():
    e = Engine([domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B")])
    assert e.pair(0, 1).band == BAND_EXACT and e.exact_groups() == [[0, 1]]


def test_filter_direction_drift_blocks_retirement_even_for_a_stale_copy():
    keeper = domain_model("Sales", "W1", "A")
    stale = domain_model("Sales", "W2", "B", rel_props=BOTH)
    e = Engine([keeper, stale])
    now = datetime.now(timezone.utc)
    fresh = {
        keeper.uid: Freshness(FRESH, "refreshed 1d ago", now, now, "Completed", 1.0),
        stale.uid: Freshness(STALE, "stale", None, None, None, None),
    }
    recs = recommend(e, build_clusters(e, e.score_pairs()), fresh, 7)
    m = recs[0].members[0]
    assert m.action == ACT_CONFLICT
    assert any("relationship behaviour differs" in d and "filter direction" in d for d in m.drift)
