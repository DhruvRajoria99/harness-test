import html
import json
import re

import pytest

from overlap_detector import relationships
from overlap_detector.cluster import build_clusters
from overlap_detector.config import Settings
from overlap_detector.engine import Engine
from overlap_detector.evidence import (
    MAX_DAX_CHARS, MAX_ITEMS, SECTION_OF_KIND, change_summary, clip, diff_ops, group_id, pair_id,
)  # fmt: skip
from overlap_detector.evidence_report import diff_html, write_evidence
from overlap_detector.gold import analyze_gold
from overlap_detector.gold_report import gold_to_dict, write_gold_reports
from overlap_detector.pipeline import analyze
from overlap_detector.report import to_dict, write_reports
from overlap_detector.tmdl import parse_relationships, parse_role

from helpers import domain_model, make_model

BOTH = ["crossFilteringBehavior: bothDirections"]


def rels(text):
    return parse_relationships(text)


# ---- diffing --------------------------------------------------------------------------------------
def test_change_summary_names_what_changed_and_ignores_whitespace():
    changes, n = change_summary("CALCULATE([Cnt], F[Flag] = TRUE())", "CALCULATE([Cnt],\n   F[Flag] = \"Yes\")")
    assert changes == ['TRUE() → "Yes"'] and n == 1
    assert change_summary("SUM(T[x])", "SUM(  T[x]  )") == ([], 0)  # formatting only
    assert change_summary("SUM(T[a]) + 1", "SUM(T[a])")[0][0].startswith("removed:")
    assert change_summary("SUM(T[a])", "SUM(T[a]) + 1")[0][0].startswith("added:")


def test_diff_ops_roundtrip_reconstructs_both_texts():
    a, b = "DIVIDE([A], [B], 0)", "DIVIDE([A], [C], 0)"
    ops = diff_ops(a, b)
    assert "".join(x for _t, x, _y in ops) == a and "".join(y for _t, _x, y in ops) == b


def test_diff_html_marks_changes_and_escapes_markup():
    ref, copy = diff_html('IF(x < 1, "<b>", 0)', 'IF(x < 2, "<b>", 0)')
    assert '<mark class="del">1</mark>' in ref and '<mark class="ins">2</mark>' in copy
    assert "<b>" not in ref + copy and "&lt;b&gt;" in ref  # user text can never inject markup


def test_clip_truncates_long_expressions():
    short, cut = clip("x" * 10)
    assert (short, cut) == ("x" * 10, False)
    long, cut = clip("y" * (MAX_DAX_CHARS + 50))
    assert len(long) == MAX_DAX_CHARS and cut


def test_ids_are_stable_and_order_independent():
    assert pair_id("a", "b") == pair_id("b", "a") != pair_id("a", "c")
    assert pair_id("a", "b").startswith("e-") and group_id("k").startswith("g-")


# ---- relationships: exact items --------------------------------------------------------------------
def test_relationship_compare_lists_the_exact_joins_and_behaviour():
    copy = rels("relationship a\n\tfromColumn: 'Fact Sales'.'Date Key'\n\ttoColumn: 'Dim Date'.'Date Key'\n\n"
                "relationship b\n\tfromColumn: 'Fact Sales'.Customer\n\ttoColumn: 'Dim Customer'.Id\n\tcrossFilteringBehavior: bothDirections\n")  # fmt: skip
    ref = rels("relationship a\n\tfromColumn: 'Fact Sales'.'Date Key'\n\ttoColumn: 'Dim Date'.'Date Key'\n\n"
               "relationship c\n\tfromColumn: 'Fact Sales'.Product\n\ttoColumn: 'Dim Product'.Id\n")  # fmt: skip
    c = relationships.compare(copy, ref)
    assert [(x["from"], x["to"], x["filter"]) for x in c["only_a"]] == [("Fact Sales[Customer]", "Dim Customer[Id]", "both directions")]
    assert [x["from"] for x in c["only_b"]] == ["Fact Sales[Product]"] and c["shared"] == 1 and c["changed"] == []


def test_relationship_changed_reports_the_behaviour_difference():
    a = rels("relationship x\n\tfromColumn: F.K\n\ttoColumn: D.K\n")
    b = rels("relationship x\n\tfromColumn: F.K\n\ttoColumn: D.K\n\tisActive: false\n")
    c = relationships.compare(a, b)
    assert c["only_a"] == [] and "inactive" in c["changed"][0]["what"]
    assert relationships.differences(a, b)[0].endswith(c["changed"][0]["what"])  # same wording as the summary


# ---- RLS roles ------------------------------------------------------------------------------------
def test_parse_role_handles_inline_fenced_and_multiline_filters():
    text = ("/// doc\nrole 'Regional Manager'\n\tmodelPermission: read\n\n"
            "\ttablePermission Sales = [Region] = \"EU\"\n"
            "\ttablePermission 'Dim Customer' =\n\t\t\tVAR u = USERPRINCIPALNAME()\n\t\t\tRETURN [Email] = u\n"
            "\ttablePermission Budget = ```\n\t\t\t[Open] = TRUE()\n\t\t\t```\n")  # fmt: skip
    role = parse_role(text)
    assert role.name == "Regional Manager" and role.permission == "read"
    assert role.filters["Sales"] == '[Region] = "EU"'
    assert "USERPRINCIPALNAME" in role.filters["Dim Customer"] and role.filters["Budget"] == "[Open] = TRUE()"
    assert parse_role("table T\n\tcolumn X\n") is None


# ---- full evidence for a pair ---------------------------------------------------------------------
def all_flow(cards):
    e = Engine(cards)
    pairs = e.score_pairs()
    return analyze(cards)


def test_evidence_lists_exact_objects_and_matches_the_summary_sentences(tmp_path):
    keeper = domain_model("Sales", "W1", "Keeper", flag="Yes")
    copy = domain_model("Sales", "W2", "Copy", flag="No", rel_props=BOTH)
    res = analyze([keeper, copy])
    paths = write_reports(res, tmp_path)
    assert paths["evidence.html"].exists() and paths["evidence.json"].exists()
    ev = json.loads(paths["evidence.json"].read_text(encoding="utf-8"))
    rec = next(r for r in ev if r["copy"]["name"] in ("Keeper", "Copy") and r["flow"] == "all")
    assert rec["measures"]["counts"]["changed"] == 12
    first = rec["measures"]["changed"]["items"][0]
    assert first["changes"] and "dax_reference" in first and "dax_copy" in first and first["similarity"] is not None
    kinds = {f["kind"] for f in rec["flags"]}
    assert {"measure-logic", "rel-behaviour"} <= kinds
    assert rec["relationships"]["changed"]["total"] == 1
    # every flag with a section points at a section that exists on the card
    page = paths["evidence.html"].read_text(encoding="utf-8")
    for f in rec["flags"]:
        if f["section"]:
            assert f'id="{rec["id"]}-{f["section"]}"' in page


def test_summary_links_resolve_to_evidence_anchors_and_back(tmp_path):
    cards = [domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B", flag="No"), domain_model("Sales", "W3", "C", n=5)]
    res = analyze(cards)
    paths = write_reports(res, tmp_path)
    data = json.loads(paths["results.json"].read_text(encoding="utf-8"))
    evidence_ids = set(re.findall(r'id="([^"]+)"', paths["evidence.html"].read_text(encoding="utf-8")))
    dash = paths["dashboard.html"].read_text(encoding="utf-8")
    dash_ids = set(re.findall(r'id="([^"]+)"', dash))
    members = [m for c in data["clusters"] for m in c["members"]]
    assert members
    for m in members:
        assert m["evidence_url"] and m["evidence_url"].split("#")[1] in evidence_ids
        assert all(u and u.split("#")[1] in evidence_ids for u in m["drift_urls"]) and len(m["drift_urls"]) == len(m["drift"])
        assert f"row-{m['evidence_id']}" in dash_ids  # the evidence page links back to this row
    assert f'href="{members[0]["evidence_url"]}"' in dash
    assert "evidence.html#" in paths["report.md"].read_text(encoding="utf-8")
    assert "evidence_link" in paths["worklist.csv"].read_text(encoding="utf-8-sig").splitlines()[0]


def test_no_evidence_option_writes_no_evidence_and_no_links(tmp_path):
    res = analyze([domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B")])
    paths = write_reports(res, tmp_path, evidence=False)
    assert "evidence.html" not in paths and not (tmp_path / "evidence.html").exists() and not (tmp_path / "evidence.json").exists()
    data = json.loads(paths["results.json"].read_text(encoding="utf-8"))
    assert all(m["evidence_url"] is None for c in data["clusters"] for m in c["members"])
    assert "evidence" not in paths["dashboard.html"].read_text(encoding="utf-8").lower().replace("evidence_", "")
    assert to_dict(res)["clusters"][0]["members"][0]["evidence_url"] is None  # to_dict without an index is safe too


def test_evidence_ids_are_stable_between_runs(tmp_path):
    def ids(sub):
        res = analyze([domain_model("Sales", "W1", "A"), domain_model("Sales", "W2", "B", flag="No")])
        write_reports(res, tmp_path / sub)
        return [r["id"] for r in json.loads((tmp_path / sub / "evidence.json").read_text(encoding="utf-8"))]

    assert ids("one") == ids("two")


def test_dax_and_names_are_escaped_in_the_evidence_page(tmp_path):
    evil = '<script>alert("x")</script>'
    keeper = make_model("Keeper", "W1", {"T": ([("x", "double")], [(f"M{i}", f"SUM(T[x]) + {i}") for i in range(4)] + [("Evil", 'IF(1, "ok")')])})
    copy = make_model("Copy " + evil, "W2", {"T": ([("x", "double")], [(f"M{i}", f"SUM(T[x]) + {i}") for i in range(4)] + [("Evil", f'IF(1, "{evil}")')])})
    copy.owner = '"><img src=x onerror=alert(1)>'
    res = analyze([keeper, copy])
    paths = write_reports(res, tmp_path)
    for name in ("evidence.html", "dashboard.html"):
        page = paths[name].read_text(encoding="utf-8")
        assert "<script>alert" not in page and "<img src=x" not in page
    assert html.escape(evil, quote=True) in paths["evidence.html"].read_text(encoding="utf-8")


def test_long_dax_is_truncated_with_a_note_but_json_flags_it(tmp_path):
    big = "SUM(T[x])" + "".join(f" + {i}" for i in range(2000))
    a = make_model("A", "W1", {"T": ([("x", "double")], [(f"M{i}", f"SUM(T[x]) + {i}") for i in range(4)] + [("Big", big)])})
    b = make_model("B", "W2", {"T": ([("x", "double")], [(f"M{i}", f"SUM(T[x]) + {i}") for i in range(4)] + [("Big", big + " + 7")])})
    paths = write_reports(analyze([a, b]), tmp_path)
    ev = json.loads(paths["evidence.json"].read_text(encoding="utf-8"))
    entry = ev[0]["measures"]["near_identical"]["items"][0]  # one term in 2000 differs: near-identical, same name
    assert entry["name"] == "Big" and entry["truncated"] and len(entry["dax_reference"]) == MAX_DAX_CHARS
    assert "truncated for display" in paths["evidence.html"].read_text(encoding="utf-8")


def test_long_lists_are_capped_but_keep_the_true_total(tmp_path):
    n = MAX_ITEMS + 40
    a = make_model("A", "W1", {"T": ([("x", "double")], [(f"Common{i}", f"SUM(T[x]) + {i}") for i in range(6)])})
    b = make_model("B", "W2", {"T": ([("x", "double")] + [(f"c{i}", "double") for i in range(n)], [(f"Common{i}", f"SUM(T[x]) + {i}") for i in range(6)])})
    ev = json.loads(write_reports(analyze([a, b]), tmp_path)["evidence.json"].read_text(encoding="utf-8"))[0]
    assert ev["columns"]["only_copy"]["total"] == n and len(ev["columns"]["only_copy"]["items"]) == MAX_ITEMS
    assert "and 40 more" in (tmp_path / "evidence.html").read_text(encoding="utf-8")


# ---- sections beyond measures -------------------------------------------------------------------
def test_columns_tables_sources_security_sections(tmp_path):
    meas = [(f"M{i}", f"SUM(T[x{i}])") for i in range(5)]
    cols_ref = [(f"x{i}", "double") for i in range(5)] + [("flag", "boolean")]
    cols_copy = [(f"x{i}", "double") for i in range(5)] + [("flag", "string"), ("extra", "int64")]
    ref = make_model("Ref", "W1", {"T": (cols_ref, meas), "Dim": ([("k", "int64")], [])}, source='Sql.Database("srv", "dbA")')
    copy = make_model("Copy", "W2", {"T": (cols_copy, meas), "Extra": ([("k", "int64")], [])}, source='Sql.Database("srv", "dbB")')
    ref.roles = [parse_role("role Reader\n\ttablePermission T = [x0] > 1\n")]
    copy.roles = [parse_role("role Reader\n\ttablePermission T = [x0] > 5\n"), parse_role("role Admin\n\ttablePermission T = TRUE()\n")]
    ref.has_rls = copy.has_rls = True
    ev = json.loads(write_reports(analyze([ref, copy]), tmp_path)["evidence.json"].read_text(encoding="utf-8"))
    rec = next(r for r in ev if r["flow"] == "all")
    assert rec["columns"]["type_differences"]["items"] == [{"column": "T[flag]", "reference": "boolean", "copy": "string"}]
    assert rec["columns"]["only_copy"]["items"] == ["Extra[k]", "T[extra]"] and rec["tables"]["only_copy"]["items"] == ["Extra"]
    assert rec["tables"]["only_reference"]["items"] == ["Dim"]
    assert any("physical source" in c for c in rec["sources"]["conflicts"])
    assert rec["sources"]["connection"]["only_reference"]["items"] == ["srv / dba"] and rec["sources"]["connection"]["only_copy"]["items"] == ["srv / dbb"]
    sec = rec["security"]
    assert sec["roles_only_copy"] == ["Admin"] and sec["roles_changed"][0]["name"] == "Reader"
    assert sec["roles_changed"][0]["filters"][0]["changes"] == ["1 → 5"]


# ---- gold flow --------------------------------------------------------------------------------------
def test_gold_flow_writes_evidence_with_gold_as_reference(tmp_path):
    gold = domain_model("Sales", "Gold", "Sales Gold", n=12)
    copy = domain_model("Sales", "Inc", "Mine", n=20)  # an extension: has 8 measures gold lacks
    partial = domain_model("Sales", "Inc", "Other", n=5, source='Sql.Database("x", "y")')
    res = analyze_gold([gold], [copy, partial])
    paths = write_gold_reports(res, tmp_path)
    ev = json.loads(paths["evidence.json"].read_text(encoding="utf-8"))
    by_name = {r["copy"]["name"]: r for r in ev}
    mine = by_name["Mine"]
    assert mine["flow"] == "gold" and mine["reference_role"] == "gold" and mine["reference"]["name"] == "Sales Gold"
    assert mine["measures"]["counts"]["only_copy"] == 8 and mine["action"] == "REVIEW_CONFLICT"
    data = json.loads(paths["results.json"].read_text(encoding="utf-8"))
    flagged = {m["name"]: m for g in data["gold_models"] for m in g["copies"] + g["partial_overlaps"]}
    page = paths["evidence.html"].read_text(encoding="utf-8")
    for m in flagged.values():
        assert m["evidence_url"].split("#")[1] in page
    extra = next(u for k, u in zip(flagged["Mine"]["drift_kinds"], flagged["Mine"]["drift_urls"]) if k == "extra-measures")
    assert extra.endswith("-measures") and flagged["Mine"]["drift"][flagged["Mine"]["drift_kinds"].index("extra-measures")].startswith("8 measure(s) not in gold")


def test_extra_measure_count_in_the_sentence_equals_the_evidence_list(tmp_path):
    gold = domain_model("Sales", "Gold", "G", n=12)
    res = analyze_gold([gold], [domain_model("Sales", "Inc", "C", n=15, flag="No")])
    ev = json.loads(write_gold_reports(res, tmp_path)["evidence.json"].read_text(encoding="utf-8"))[0]
    m = res.groups[0].copies[0]
    n = int(re.match(r"(\d+) measure", next(d for k, d in zip(m.drift_kinds, m.drift) if k == "extra-measures")).group(1))
    assert n == ev["measures"]["counts"]["only_copy"] == 3  # the changed same-name measures are NOT double counted


# ---- big runs split into one file per group ---------------------------------------------------------
def test_large_evidence_is_split_per_group_with_a_working_index(tmp_path, monkeypatch):
    from overlap_detector import evidence_report

    monkeypatch.setattr(evidence_report, "SPLIT_BYTES", 2000)
    cards = [domain_model(p, f"W{j}", f"{p} v{j}", flag=("Yes" if j == 0 else "No")) for p in ("Sales", "HR", "Ops") for j in range(2)]
    res = analyze(cards)
    paths = write_reports(res, tmp_path)
    files = sorted((tmp_path / "evidence").glob("g-*.html"))
    assert len(files) == 3
    data = json.loads(paths["results.json"].read_text(encoding="utf-8"))
    for m in (m for c in data["clusters"] for m in c["members"]):
        rel, anchor = m["evidence_url"].split("#")
        assert rel.startswith("evidence/g-") and anchor in (tmp_path / rel).read_text(encoding="utf-8")
        assert 'href="../dashboard.html#row-' in (tmp_path / rel).read_text(encoding="utf-8")  # back link from the subfolder
    index = paths["evidence.html"].read_text(encoding="utf-8")
    assert "split into one file per group" in index and all(f.name in index for f in files)
    # a later small run must not leave stale group files behind
    monkeypatch.setattr(evidence_report, "SPLIT_BYTES", 5_000_000)
    write_evidence(json.loads(paths["evidence.json"].read_text(encoding="utf-8")), tmp_path)
    assert not list((tmp_path / "evidence").glob("g-*.html"))


def test_every_kind_maps_to_a_real_section():
    from overlap_detector.evidence import SECTIONS

    assert set(SECTION_OF_KIND.values()) <= set(SECTIONS)
