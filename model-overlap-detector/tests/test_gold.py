from datetime import datetime, timedelta, timezone

from overlap_detector.config import Settings
from overlap_detector.engine import BAND_EXACT, BAND_REVIEW, BAND_STRONG, BAND_SUBSET
from overlap_detector.gold import (
    REL_EXACT, REL_EXTENSION, REL_NEAR, REL_PARTIAL, REL_SOURCE, REL_TRIMMED, analyze_gold,
)  # fmt: skip
from overlap_detector.gold_report import gold_to_dict, gold_to_html, gold_to_markdown
from overlap_detector.recommend import ACT_CONFLICT, ACT_CONSOLIDATE, ACT_RETIRE, ACT_VERIFY

from helpers import domain_model, make_model, tmdl_table

NOW = datetime.now(timezone.utc)


def hist(days, status="Completed"):
    """One refresh history entry that ended ``days`` ago."""
    t = NOW - timedelta(days=days)
    return {"status": status, "startTime": (t - timedelta(minutes=5)).isoformat(), "endTime": t.isoformat()}


def histories(**by_uid):
    """{uid: days-ago | None} -> the (history, error) map the analysis expects. None = permission error."""
    return {uid: ([hist(d)], None) if d is not None else (None, "no permission") for uid, d in by_uid.items()}


def run(gold, inc, ages=None, **kw):
    cards = list(gold) + list(inc)
    h = {c.uid: ([hist(d)], None) if d is not None else (None, "no permission") for c, d in zip(cards, ages or [0.5] * len(cards))}
    return analyze_gold(gold, inc, h, kw.pop("settings", Settings()), **kw)


def group_of(res, name):
    return next(g for g in res.groups if res.cards[g.gold].name == name)


def copy_of(res, gold, name):
    g = group_of(res, gold)
    return next(m for m in g.copies + g.partial if res.cards[m.idx].name == name)


# ---- actions with gold as the authority --------------------------------------------------------------
def test_identical_stale_copy_is_a_retire_candidate_and_fresh_one_is_consolidate():
    gold = domain_model("Sales", "Gold", "Sales Gold")
    stale = domain_model("Sales", "Inc A", "My Sales")
    fresh = domain_model("Sales", "Inc B", "My Sales 2")
    res = run([gold], [stale, fresh], ages=[0.5, 40, 1])
    assert copy_of(res, "Sales Gold", "My Sales").action == ACT_RETIRE
    assert copy_of(res, "Sales Gold", "My Sales 2").action == ACT_CONSOLIDATE
    assert copy_of(res, "Sales Gold", "My Sales").relation == REL_EXACT


def test_gold_is_the_keeper_even_when_gold_is_stale_and_the_copy_is_fresh():
    gold, copy = domain_model("Sales", "Gold", "Sales Gold"), domain_model("Sales", "Inc", "Copy")
    res = run([gold], [copy], ages=[90, 0.2])  # gold stale, copy fresh: the all-vs-all flow would keep the copy
    m = copy_of(res, "Sales Gold", "Copy")
    assert m.action == ACT_CONSOLIDATE and m.gold == 0  # no keeper election


def test_unknown_freshness_is_verify():
    res = run([domain_model("Sales", "Gold", "G")], [domain_model("Sales", "Inc", "C")], ages=[1, None])
    assert copy_of(res, "G", "C").action == ACT_VERIFY


def test_edited_copy_is_a_near_copy_and_needs_review_not_retirement():
    gold = domain_model("Sales", "Gold", "G", flag="Yes")
    edited = domain_model("Sales", "Inc", "C", flag="No")
    m = copy_of(run([gold], [edited], ages=[1, 60]), "G", "C")
    assert m.band == BAND_STRONG and m.relation == REL_NEAR and m.action == ACT_CONFLICT
    assert any("different logic" in d for d in m.drift)


def test_trimmed_stale_copy_can_be_retired_but_an_extension_cannot():
    gold = domain_model("Sales", "Gold", "G", n=12)
    trimmed = domain_model("Sales", "Inc", "Trim", n=5)
    res = run([gold], [trimmed], ages=[1, 60])
    m = copy_of(res, "G", "Trim")
    assert m.band == BAND_SUBSET and m.relation == REL_TRIMMED and m.action == ACT_RETIRE

    small_gold = domain_model("Sales", "Gold", "G", n=5)
    bigger = domain_model("Sales", "Inc", "Ext", n=20)
    m = copy_of(run([small_gold], [bigger], ages=[1, 60]), "G", "Ext")
    assert m.band == BAND_SUBSET and m.relation == REL_EXTENSION
    assert m.action == ACT_CONFLICT and any("not in gold" in d for d in m.drift)  # retiring it would lose its own measures


def test_a_users_own_extra_measure_blocks_retirement():
    base = [(f"M{i}", f"SUM(T[x{i}])") for i in range(5)]
    cols = [(f"x{i}", "double") for i in range(5)]
    gold = make_model("G", "Gold", {"T": (cols, base)})
    mine = make_model("C", "Inc", {"T": (cols, base + [("My Own KPI", "COUNTROWS(T)")])})
    m = copy_of(run([gold], [mine], ages=[1, 60]), "G", "C")
    assert m.action == ACT_CONFLICT and any("My Own KPI" in d for d in m.drift)


# ---- what is compared --------------------------------------------------------------------------------
def test_only_gold_x_incubation_pairs_are_scored():
    gold = [domain_model("Sales", "Gold", "G1"), domain_model("Sales", "Gold", "G2")]  # identical golds: never compared
    inc = [domain_model("Sales", "Inc", f"C{i}") for i in range(3)]  # identical copies: never compared with each other
    res = run(gold, inc)
    assert res.pairs_scored == 2 * 3
    assert sum(len(g.copies) for g in res.groups) == 3  # each copy is filed under exactly one gold model


def test_lifecycle_naming_is_ignored_in_the_gold_flow():
    gold = domain_model("Sales", "Sales-prod", "Sales Model")
    copy = domain_model("Sales", "Sales-dev", "Sales Model")  # all-vs-all would call this a promotion chain
    res = run([gold], [copy], ages=[1, 60])
    assert copy_of(res, "Sales Model", "Sales Model").action == ACT_RETIRE


def test_unrelated_incubation_models_are_listed_as_unmatched_not_as_copies():
    res = run([domain_model("Sales", "Gold", "G")], [domain_model("Sales", "Inc", "C"), domain_model("HR", "Inc", "Hr Stuff")])
    assert [res.cards[i].name for i in res.unmatched] == ["Hr Stuff"]
    assert group_of(res, "G").found == 1


def test_gold_with_no_copies_is_still_listed():
    res = run([domain_model("Sales", "Gold", "G"), domain_model("HR", "Gold", "Hr Gold")], [domain_model("Sales", "Inc", "C")])
    assert group_of(res, "Hr Gold").found == 0 and group_of(res, "G").found == 1
    assert [res.cards[g.gold].name for g in res.groups][0] == "G"  # groups with copies come first


def test_system_models_are_excluded_on_both_sides():
    res = run([domain_model("Sales", "Gold", "G")], [domain_model("Sales", "Inc", "Report Usage Metrics Model")])
    assert res.system_excluded == 1 and res.unmatched == [] and group_of(res, "G").found == 0


def test_model_built_on_gold_is_a_consumer_not_a_copy():
    gold = domain_model("Sales", "Gold", "Sales Core")
    consumer = domain_model("Sales", "Inc", "Cockpit")
    consumer.derived_from = {"sales core"}
    res = run([gold], [consumer])
    assert [(res.cards[g].name, res.cards[i].name) for g, i in res.built_on_gold] == [("Sales Core", "Cockpit")]
    assert group_of(res, "Sales Core").found == 0 and res.unmatched == []


# ---- partial overlaps, different sources, several gold models -----------------------------------------
def test_same_design_over_a_different_source_is_listed_for_review_without_an_action():
    gold = domain_model("Sales", "Gold", "G", source='Sql.Database("srv", "lakehouseA")')
    other = domain_model("Sales", "Inc", "C", source='Sql.Database("srv", "lakehouseB")')
    m = copy_of(run([gold], [other], ages=[1, 60]), "G", "C")
    assert m.action is None and m.band == BAND_REVIEW and m.relation == REL_SOURCE
    assert any("physical source" in n for n in m.notes)


def test_partial_overlap_is_reported_without_an_action():
    shared = [(f"Shared{i}", f"SUM(T[s{i}])") for i in range(6)]
    g = make_model("G", "Gold", {"T": ([(f"s{i}", "double") for i in range(6)] + [(f"g{i}", "double") for i in range(8)],
                                       shared + [(f"GoldOnly{i}", f"AVERAGE(T[g{i}])") for i in range(8)])})  # fmt: skip
    c = make_model("C", "Inc", {"T": ([(f"s{i}", "double") for i in range(6)] + [(f"c{i}", "double") for i in range(8)],
                                      shared + [(f"Mine{i}", f"MAX(T[c{i}])") for i in range(8)])})  # fmt: skip
    m = copy_of(run([g], [c], ages=[1, 3]), "G", "C")
    assert m.action is None and m.relation == REL_PARTIAL


def test_a_copy_resembling_two_gold_models_is_filed_under_the_best_and_lists_the_other():
    g_exact = domain_model("Sales", "Gold", "Sales Gold", n=12)
    g_small = domain_model("Sales", "Gold", "Sales Lite", n=5)
    copy = domain_model("Sales", "Inc", "Mine", n=12)
    res = run([g_exact, g_small], [copy])
    m = copy_of(res, "Sales Gold", "Mine")
    assert m.band == BAND_EXACT
    assert [res.cards[a.gold].name for a in m.also] == ["Sales Lite"]
    assert group_of(res, "Sales Lite").found == 0  # filed once only


def test_blocking_gives_the_same_matches_as_full_scoring():
    gold = [domain_model(f"Dom{k}", "Gold", f"Gold{k}") for k in range(4)]
    inc = [domain_model(f"Dom{k}", f"Inc{j}", f"Copy{k}_{j}") for k in range(4) for j in range(2)]

    def matches(blocking):
        res = run(gold, inc, settings=Settings(blocking=blocking))
        return sorted((res.cards[g.gold].name, res.cards[m.idx].name) for g in res.groups for m in g.copies), res

    full, r_full = matches("off")
    blocked, r_blocked = matches("on")
    assert full == blocked and len(full) == 8
    assert r_blocked.blocking_used and r_blocked.pairs_scored < r_full.pairs_scored


# ---- owners and reports ------------------------------------------------------------------------------
def test_models_that_only_read_the_same_source_tables_are_not_copies():
    from overlap_detector.tmdl import parse_model

    def dl(name, ws, measures):
        text = ("table Sales\n\tcolumn Id\n\t\tdataType: int64\n" + "".join(f"\tmeasure {n} = {d}\n" for n, d in measures)
                + "\tpartition Sales = entity\n\t\tmode: directLake\n\t\tsource\n\t\t\tentityName: sales\n\t\t\tschemaName: dbo\n")  # fmt: skip
        return parse_model(name, ws, {"definition/tables/Sales.tmdl": text})

    gold = dl("G", "Gold", [("A1", "SUM(Sales[Id])"), ("A2", "AVERAGE(Sales[Id])"), ("A3", "MAX(Sales[Id])")])
    other = dl("C", "Inc", [("B1", "COUNTROWS(Sales)"), ("B2", "MIN(Sales[Id])"), ("B3", "DISTINCTCOUNT(Sales[Id])")])
    res = run([gold], [other])
    assert res.engine.pair(0, 1).band == "related-source"  # the premise: same source tables, different logic
    assert group_of(res, "G").found == 0 and [res.cards[i].name for i in res.unmatched] == ["C"]


def test_also_resembles_lists_only_strong_matches():
    g_exact = domain_model("Sales", "Gold", "Sales Gold", n=12)
    g_weak = domain_model("HR", "Gold", "Hr Gold")
    res = run([g_exact, g_weak], [domain_model("Sales", "Inc", "Mine", n=12)])
    assert copy_of(res, "Sales Gold", "Mine").also == []  # Hr Gold is unrelated, so it is not mentioned


def test_owner_is_carried_into_every_report():
    gold = domain_model("Sales", "Gold", "G")
    gold.owner = "gold.owner@contoso.com"
    copy = domain_model("Sales", "Inc", "Mine")
    copy.owner, copy.web_url = "alex@contoso.com", "https://app.powerbi.com/groups/w/datasets/d"
    other = domain_model("Sales", "Inc", "Orphan")  # no owner known
    res = run([gold], [copy, other], ages=[1, 60, 60])
    data = gold_to_dict(res)
    owners = {o["owner"]: o for o in data["owners"]}
    assert set(owners) == {"alex@contoso.com", "owner unknown"} and owners["alex@contoso.com"][ACT_RETIRE] == 1
    md, page = gold_to_markdown(data), gold_to_html(data)
    assert "alex@contoso.com" in md and "gold.owner@contoso.com" in md and "owner unknown" in md
    assert '<a href="https://app.powerbi.com/groups/w/datasets/d"' in page and "alex@contoso.com" in page


def test_non_http_links_are_never_rendered_as_hyperlinks():
    gold, copy = domain_model("Sales", "Gold", "G"), domain_model("Sales", "Inc", "C")
    copy.web_url = "javascript:alert(1)"
    page = gold_to_html(gold_to_dict(run([gold], [copy])))
    assert "javascript:" not in page


def test_unscored_models_carry_their_role():
    from overlap_detector.pipeline import Unscored

    res = run([domain_model("Sales", "Gold", "G")], [domain_model("Sales", "Inc", "C")], unscored=[Unscored("Gold", "Broken", "no access", "gold")])
    md = gold_to_markdown(gold_to_dict(res))
    assert "[gold] `Gold/Broken` - no access" in md
