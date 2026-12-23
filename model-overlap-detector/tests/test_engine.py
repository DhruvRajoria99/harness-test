import pytest

from overlap_detector.cluster import average_linkage, build_clusters
from overlap_detector.engine import (
    BAND_EXACT, BAND_REVIEW, BAND_STRONG, BAND_SUBSET, BAND_UNRELATED, CLUSTER_BANDS, Engine,
)  # fmt: skip
from overlap_detector.blocking import candidate_pairs, select_pairs
from overlap_detector.measures import IdfSet, match_measures, measure_similarity, prepare, is_ref_backed
from overlap_detector.model import Measure
from overlap_detector.dax import extract
from overlap_detector.weights import Idf

from helpers import domain_model, make_model


def items(*pairs):
    ms = [Measure(n, d) for n, d in pairs]
    idf = IdfSet.build(ms)
    return prepare(ms, idf), idf


# ---- measure level -------------------------------------------------------------------------------
def test_identical_is_one_and_one_literal_change_is_high_but_a_conflict():
    a, idf = items(("Crit", 'CALCULATE([Cnt], F[Flag] = "Yes")'), ("Crit", 'CALCULATE([Cnt], F[Flag] = "No")'))
    assert measure_similarity(a[0], a[0], idf) == 1.0
    assert 0.8 <= measure_similarity(a[0], a[1], idf) < 0.95  # same shape + same refs: near-identical, not equal
    m = match_measures([a[0]], [a[1]], idf)
    assert len(m.matches) == 1 and m.conflicts and m.conflicts[0][0] == "Crit"


def test_type_drift_between_copies_is_reported_even_when_too_different_to_match():
    # "Yes" (text column) vs TRUE() (boolean column): found on the real tenant, invisible to the original tool
    a, idf = items(("Crit", 'CALCULATE([Cnt], F[Flag] = "Yes")'), ("Crit", "CALCULATE([Cnt], F[Flag] = TRUE())"))
    assert match_measures([a[0]], [a[1]], idf).conflicts[0][0] == "Crit"


def test_renamed_table_clone_still_matches_but_is_not_ref_backed():
    x, idf = items(("M", "DIVIDE(SUM(Sales[Amt0]), SUM(Sales[Qty0]), 0)"), ("M", "DIVIDE(SUM(Revenue[Val1]), SUM(Revenue[Cnt1]), 0)"))
    assert measure_similarity(x[0], x[1], idf) >= 0.65
    assert not is_ref_backed(x[0].feats, x[1].feats)


def test_incompatible_aggregator_is_penalised():
    x, idf = items(("A", "SUM(T[x])"), ("B", "AVERAGE(T[x])"), ("C", "SUM(T[x])"))
    assert measure_similarity(x[0], x[1], idf) < 0.5 < measure_similarity(x[0], x[2], idf)


def test_generic_shared_name_is_not_evidence():
    a, b = extract("SUM(Sales[Date])"), extract("COUNT(Orders[Date])")
    assert not is_ref_backed(a, b)


def test_idf_makes_shared_rare_content_outweigh_shared_boilerplate():
    idf = Idf([{"calculate", "x"}, {"calculate", "y"}, {"calculate", "z"}, {"calculate", "rare"}])
    assert idf.w["rare"] > idf.w["calculate"]


def test_idf_is_clone_aware():
    # five identical docs must count once, otherwise their content looks common
    ms = [Measure("m", "SUM(T[x])")] * 5 + [Measure("n", "SUM(T[y])")]
    idf = IdfSet.build(ms)
    assert idf.content.n == 2


def test_optimal_assignment_used_for_contested_measures():
    a, idf = items(("A0", "CALCULATE(SUM(T[x]), T[f] = 1)"), ("A1", "CALCULATE(SUM(T[x]), T[f] = 2)"))
    b, _ = items(("B0", "CALCULATE(SUM(T[x]), T[f] = 1)"), ("B1", "CALCULATE(SUM(T[x]), T[f] = 3)"))
    m = match_measures(a, [b[0], b[1]], idf)
    assert len(m.matches) == 2  # both matched, not stranded


# ---- model level ---------------------------------------------------------------------------------
def test_clones_are_exact_and_found_by_fingerprint():
    a, b, c = domain_model("Sales", "W1", "Sales A"), domain_model("Sales", "W2", "Sales B"), domain_model("HR", "W1")
    e = Engine([a, b, c])
    assert e.exact_groups() == [[0, 1]]
    assert e.pair(0, 1).band == BAND_EXACT and e.pair(0, 1).identical
    assert e.pair(0, 2).band == BAND_UNRELATED


def test_trimmed_copy_is_a_subset_not_a_duplicate():
    big, small = domain_model("Sales", n=12), domain_model("Sales", n=5, name="Sales small")
    p = Engine([big, small]).pair(0, 1)
    assert p.band == BAND_SUBSET


def test_physical_source_mismatch_blocks_duplicate_label():
    a = domain_model("Sales", "W1", "S EU", source='Sql.Database("eu-srv", "sales")')
    b = domain_model("Sales", "W2", "S US", source='Sql.Database("us-srv", "sales")')
    p = Engine([a, b]).pair(0, 1)
    assert p.band not in CLUSTER_BANDS and any("physical" in w for w in p.warnings)


def test_schema_overlap_alone_never_makes_a_duplicate():
    a = domain_model("Sales")
    shell = make_model("Sales shell", "WS", {t: (cols, []) for t, (cols, _) in
                       {"Fact Sales": ([("Key", "int64")] + [(f"Amt{i}", "double") for i in range(12)], None),
                        "Dim Sales": ([("Key", "int64"), ("SalesFlag", "string")], None)}.items()})  # fmt: skip
    assert Engine([a, shell]).pair(0, 1).band not in CLUSTER_BANDS


def test_changed_literal_is_reported_as_conflict_not_hidden():
    a, b = domain_model("Sales", n=12, flag="Yes"), domain_model("Sales", n=12, flag="No", name="Sales B")
    p = Engine([a, b]).pair(0, 1)
    assert p.measure.conflicts  # same names, different logic
    assert p.band in (BAND_STRONG, BAND_REVIEW)


def test_one_changed_measure_downgrades_exact_clone_to_strong():
    def model(name, literal):
        ms = [(f"M{i}", f"SUM(T[x{i}])") for i in range(5)] + [("Regional", f'CALCULATE(SUM(T[x0]), T[r] = "{literal}")')]
        return make_model(name, "W", {"T": ([(f"x{i}", "double") for i in range(5)] + [("r", "string")], ms)})

    same = Engine([model("A", "EU"), model("B", "EU")]).pair(0, 1)
    changed = Engine([model("A", "EU"), model("B", "US")]).pair(0, 1)
    assert same.band == BAND_EXACT
    assert changed.band == BAND_STRONG and changed.measure.conflicts == [("Regional", changed.measure.conflicts[0][1])]


def test_lifecycle_copies_are_chains_not_clusters():
    dev = domain_model("Sales", "Sales-dev", "Sales Model")
    prod = domain_model("Sales", "Sales-prod", "Sales Model")
    e = Engine([dev, prod])
    p = e.pair(0, 1)
    assert p.lifecycle
    assert build_clusters(e, e.score_pairs()) == []


def test_composite_model_built_on_another_is_not_a_duplicate():
    base = domain_model("Sales", "W", "Sales Core")
    comp = domain_model("Sales", "W", "Sales Cockpit")
    comp.derived_from = {"sales core"}
    e = Engine([base, comp])
    assert e.pair(0, 1).composite
    assert build_clusters(e, e.score_pairs()) == []


# ---- clustering / blocking -----------------------------------------------------------------------
def test_average_linkage_refuses_weak_bridge():
    sim = {(0, 1): 0.95, (1, 2): 0.90, (0, 2): 0.05}
    groups = average_linkage([0, 1, 2], lambda a, b: sim[tuple(sorted((a, b)))], 0.55)
    # {0,1} merge (0.95); merging 2 would average (0.90 + 0.05)/2 = 0.475 < 0.55 -> stays out
    assert sorted(map(sorted, groups)) == [[0, 1], [2]]


def test_average_linkage_merges_tight_group():
    groups = average_linkage([0, 1, 2], lambda a, b: 0.9, 0.55)
    assert sorted(groups[0]) == [0, 1, 2]


def test_clusters_report_cohesion_and_attach_subsets():
    cards = [domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B"), domain_model("Sales", "W3", "C small", n=5),
             domain_model("HR", "W1")]  # fmt: skip
    e = Engine(cards)
    clusters = build_clusters(e, e.score_pairs())
    assert len(clusters) == 1
    cl = clusters[0]
    assert sorted(cl.members) == [0, 1, 2] and cl.subsets == {2}
    assert cl.cohesion_min <= cl.cohesion_avg <= 1.0


def test_blocking_keeps_every_family_pair_and_prunes_cross_family():
    cards = []
    for k in range(6):
        fam = f"Domain{k}"
        cards += [domain_model(fam, f"W{j}", f"{fam} v{j}") for j in range(3)]
    e = Engine(cards)
    cand = candidate_pairs(e)
    within = {(i, j) for i in range(len(cards)) for j in range(i + 1, len(cards)) if i // 3 == j // 3}
    assert within <= cand
    assert len(cand) < len(cards) * (len(cards) - 1) // 2
    assert select_pairs(e, "auto") is None and select_pairs(e, "on") == cand


def test_blocking_gives_same_clusters_as_full_scoring():
    cards = []
    for k in range(5):
        fam = f"Domain{k}"
        cards += [domain_model(fam, f"W{j}", f"{fam} v{j}") for j in range(2)]
    e_full, e_block = Engine(cards), Engine(cards)
    full = build_clusters(e_full, e_full.score_pairs())
    blocked = build_clusters(e_block, e_block.score_pairs(candidate_pairs(e_block)))
    assert sorted(sorted(c.members) for c in full) == sorted(sorted(c.members) for c in blocked)
