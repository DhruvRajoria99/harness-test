import base64
import csv
import json
from datetime import datetime, timedelta, timezone

import pytest

from overlap_detector import cli
from overlap_detector.auth import TokenProvider
from overlap_detector.cli import main
from overlap_detector.fabric_api import ApiClient, WorkspaceRef, fetch_dataset_info
from overlap_detector.tmdl import read_model_dir

from helpers import write_model

F = "https://api.fabric.microsoft.com/v1"
P = "https://api.powerbi.com/v1.0/myorg"
NOW = datetime.now(timezone.utc)


class FakeTransport:
    """Routes by (method, url-prefix); the FIRST matching route wins, so list specific routes before general ones."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url))
        for (m, prefix), (status, data) in self.routes.items():
            if m == method and url.startswith(prefix):
                return status, {}, json.dumps(data).encode() if data is not None else b""
        raise AssertionError(f"unrouted {method} {url}")


def make_api(routes):
    t = FakeTransport(routes)
    return ApiClient(TokenProvider(fetcher=lambda res: ("tok", 9e12)), transport=t, sleep=lambda _s: None), t


def b64(text):
    return base64.b64encode(text.encode()).decode()


def definition(root, workspace, name):
    parts = [{"path": p, "payload": b64(t), "payloadType": "InlineBase64"} for p, t in read_model_dir(root / workspace / f"{name}.SemanticModel").items()]
    return {"definition": {"parts": parts}}


def completed(days):
    t = NOW - timedelta(days=days)
    return {"value": [{"status": "Completed", "startTime": (t - timedelta(minutes=3)).isoformat(), "endTime": t.isoformat()}]}


def dataset(i, name, owner):
    return {"id": i, "name": name, "configuredBy": owner, "createdDate": "2026-10-01T00:00:00Z", "webUrl": f"https://app.powerbi.com/groups/x/datasets/{i}"}


@pytest.fixture
def tenant(tmp_path):
    """A tiny fake tenant: Gold WS (1 model), Incubation A (2 models), Incubation B (1 model)."""
    src = tmp_path / "src"
    write_model(src, "Gold WS", "Revenue Model", "Revenue")
    write_model(src, "Incubation A", "Revenue Copy", "Revenue")
    write_model(src, "Incubation A", "HR Stuff", "HR")
    write_model(src, "Incubation B", "Revenue Mine", "Revenue")
    models = {"g1": [("mg1", "Revenue Model", "Gold WS", "gold.owner@contoso.com", 0.5)],
              "i1": [("mi1", "Revenue Copy", "Incubation A", "stale.owner@contoso.com", 40), ("mi2", "HR Stuff", "Incubation A", "hr@contoso.com", 2)],
              "i2": [("mi3", "Revenue Mine", "Incubation B", "fresh.owner@contoso.com", 1)]}  # fmt: skip
    return src, models


def routes_for(src, models, dataset_status=200):
    r = {}
    for ws, items in models.items():
        for mid, name, wsname, owner, age in items:  # most specific routes first
            r[("GET", f"{P}/groups/{ws}/datasets/{mid}/refreshes")] = (200, completed(age))
            r[("POST", f"{F}/workspaces/{ws}/semanticModels/{mid}/getDefinition")] = (200, definition(src, wsname, name))
    for ws, items in models.items():
        r[("GET", f"{P}/groups/{ws}/datasets")] = (dataset_status, {"value": [dataset(m, n, o) for m, n, _w, o, _a in items]} if dataset_status == 200 else None)
        r[("GET", f"{F}/workspaces/{ws}/semanticModels")] = (200, {"value": [{"id": m, "displayName": n} for m, n, _w, _o, _a in items]})
    r[("GET", f"{F}/workspaces")] = (200, {"value": [{"id": "g1", "displayName": "Gold WS"}, {"id": "i1", "displayName": "Incubation A"}, {"id": "i2", "displayName": "Incubation B"}]})
    return r


def run_cli(monkeypatch, tmp_path, routes, *args):
    api, transport = make_api(routes)
    monkeypatch.setattr(cli, "_client", lambda _a: api)
    out = tmp_path / "out"
    code = main(["scan", *args, "--out", str(out), "--auth", "az"])
    return code, out, transport


# ---- online gold flow ------------------------------------------------------------------------------
def test_online_gold_flow_end_to_end_with_owners(monkeypatch, tmp_path, tenant):
    src, models = tenant
    code, out, transport = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--incubation-workspace", "Incubation*")
    assert code == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["mode"] == "gold" and data["summary"]["gold_models"] == 1 and data["summary"]["incubation_models"] == 3
    group = data["gold_models"][0]
    assert group["gold"]["owner"] == "gold.owner@contoso.com"
    by_name = {m["name"]: m for m in group["copies"]}
    assert by_name["Revenue Copy"]["action"] == "RETIRE_CANDIDATE" and by_name["Revenue Copy"]["owner"] == "stale.owner@contoso.com"
    assert by_name["Revenue Mine"]["action"] == "CONSOLIDATE" and by_name["Revenue Mine"]["owner"] == "fresh.owner@contoso.com"
    assert [m["name"] for m in data["incubation_unmatched"]] == ["HR Stuff"]
    assert by_name["Revenue Copy"]["web_url"].startswith("https://app.powerbi.com/")
    # owners come from ONE dataset-list request per workspace, not one per model
    assert len([c for c in transport.calls if c[0] == "GET" and c[1].endswith("/datasets")]) == 3
    rows = list(csv.DictReader((out / "worklist.csv").open(encoding="utf-8-sig")))
    assert {r["owner"] for r in rows} == {"stale.owner@contoso.com", "fresh.owner@contoso.com"}
    assert all(r["gold_model"] == "Revenue Model" and r["gold_owner"] == "gold.owner@contoso.com" for r in rows)
    page = (out / "dashboard.html").read_text(encoding="utf-8")
    assert "stale.owner@contoso.com" in page and "Gold vs incubation" in page


def test_owner_lookup_failure_is_not_fatal(monkeypatch, tmp_path, tenant, capsys):
    src, models = tenant
    code, out, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models, dataset_status=403), "--gold-workspace", "Gold WS", "--incubation-workspace", "Incubation*")
    assert code == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert all(m["owner"] is None for m in data["gold_models"][0]["copies"])
    assert "owner details unavailable" in capsys.readouterr().err
    assert data["owners"][0]["owner"] == "owner unknown"


def test_no_owner_flag_skips_the_lookup(monkeypatch, tmp_path, tenant):
    src, models = tenant
    code, _, transport = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--incubation-workspace", "Incubation*", "--no-owner")
    assert code == 0 and not [c for c in transport.calls if c[1].endswith("/datasets")]


def test_workspace_listed_as_gold_and_incubation_is_treated_as_gold(monkeypatch, tmp_path, tenant, capsys):
    src, models = tenant
    code, out, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--workspace", "Gold WS", "--workspace", "Incubation B")
    assert code == 0 and "both a gold and an incubation workspace" in capsys.readouterr().err
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["summary"]["incubation_models"] == 1  # only Incubation B; Gold WS not compared with itself


def test_only_gold_listed_as_incubation_is_a_usage_error(monkeypatch, tmp_path, tenant):
    src, models = tenant
    code, _, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--workspace", "Gold WS")
    assert code == 2


def test_gold_workspaces_file_and_patterns(monkeypatch, tmp_path, tenant):
    src, models = tenant
    gold_file, inc_file = tmp_path / "gold.txt", tmp_path / "inc.txt"
    gold_file.write_text("# gold\nGold WS\n", encoding="utf-8")
    inc_file.write_text("Incubation A\n\nIncubation B\n", encoding="utf-8")
    code, out, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspaces-file", str(gold_file), "--incubation-workspaces-file", str(inc_file))
    assert code == 0
    assert json.loads((out / "results.json").read_text(encoding="utf-8"))["summary"]["copies_found"] == 2


# ---- the existing flow also reports owners ----------------------------------------------------------
def test_all_vs_all_flow_is_unchanged_and_also_shows_owners(monkeypatch, tmp_path, tenant):
    src, models = tenant
    code, out, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--workspace", "Incubation*")
    assert code == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert "mode" not in data and data["summary"]["clusters"] == 1  # Revenue Copy ~ Revenue Mine
    owners = {m["owner"] for c in data["clusters"] for m in [c["keeper"], *c["members"]]}
    assert owners == {"stale.owner@contoso.com", "fresh.owner@contoso.com"}
    assert "stale.owner@contoso.com" in (out / "report.md").read_text(encoding="utf-8")


# ---- offline gold flow and option errors ------------------------------------------------------------
def test_offline_gold_flow_with_incubation_dir_alias(tmp_path, capsys):
    gold, inc = tmp_path / "gold", tmp_path / "inc"
    write_model(gold, "Gold", "Sales Gold", "Sales")
    write_model(inc, "Team A", "Sales Copy", "Sales")
    write_model(inc, "Team B", "Other", "HR")
    out = tmp_path / "out"
    assert main(["scan", "--gold-dir", str(gold), "--incubation-dir", str(inc), "--out", str(out)]) == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    m = data["gold_models"][0]["copies"][0]
    assert m["name"] == "Sales Copy" and m["action"] == "VERIFY"  # offline: freshness not fetched
    assert "Compared 1 gold models with 2 incubation models" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["--gold-workspace", "G"],  # no incubation side
    ["--gold-dir", "x"],  # offline gold without an incubation folder
    ["--gold-dir", "x", "--workspace", "W"],  # offline + online mixed
    ["--gold-workspace", "G", "--incubation-dir", "x"],  # online gold + offline incubation
])
def test_gold_option_conflicts_are_usage_errors(argv):
    assert main(["scan", *argv]) == 2


def test_empty_side_returns_1(tmp_path):
    gold, inc = tmp_path / "gold", tmp_path / "inc"
    (gold / "g").mkdir(parents=True)
    write_model(inc, "T", "C", "Sales")
    assert main(["scan", "--gold-dir", str(gold), "--incubation-dir", str(inc)]) == 1


# ---- selecting individual gold models --------------------------------------------------------------
@pytest.fixture
def big_gold(tmp_path):
    """Gold WS holds 4 gold models; Incubation A holds a copy of each."""
    src = tmp_path / "src"
    topics = [("Revenue", "Revenue"), ("Margin", "Margin"), ("HR", "People"), ("Ops", "Ops")]
    for name, prefix in topics:
        write_model(src, "Gold WS", f"{name} Model", prefix)
        write_model(src, "Incubation A", f"{name} Copy", prefix)
    models = {"g1": [(f"mg{i}", f"{n} Model", "Gold WS", "gold@contoso.com", 0.5) for i, (n, _p) in enumerate(topics, 1)],
              "i1": [(f"mi{i}", f"{n} Copy", "Incubation A", f"{n.lower()}.owner@contoso.com", 40) for i, (n, _p) in enumerate(topics, 1)]}  # fmt: skip
    return src, models


def downloaded(transport):
    return {c[1].split("/semanticModels/")[1].split("/")[0] for c in transport.calls if c[0] == "POST"}


def test_only_the_selected_gold_models_are_compared_and_downloaded(monkeypatch, tmp_path, big_gold):
    src, models = big_gold
    code, out, transport = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--gold-model", "Revenue Model",
                                   "--gold-model", "Marg*", "--incubation-workspace", "Incubation A")  # fmt: skip
    assert code == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["summary"]["gold_models"] == 2 and data["summary"]["pairs_scored"] == 2 * 4
    assert {g["gold"]["name"] for g in data["gold_models"]} == {"Revenue Model", "Margin Model"}
    assert {m["name"] for g in data["gold_models"] for m in g["copies"]} == {"Revenue Copy", "Margin Copy"}
    assert {m["name"] for m in data["incubation_unmatched"]} == {"HR Copy", "Ops Copy"}  # their gold models were not selected
    assert data["settings"]["gold_selection"] == ["Revenue Model", "Marg*"]
    assert downloaded(transport) == {"mg1", "mg2", "mi1", "mi2", "mi3", "mi4"}  # unselected gold models are never downloaded
    assert "Gold models were selected with: Revenue Model, Marg*" in (out / "report.md").read_text(encoding="utf-8")


def test_without_a_selection_every_gold_workspace_model_is_gold(monkeypatch, tmp_path, big_gold):
    src, models = big_gold
    code, out, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--incubation-workspace", "Incubation A")
    assert code == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["summary"]["gold_models"] == 4 and data["summary"]["copies_found"] == 4 and data["settings"]["gold_selection"] == []


def test_models_can_be_chosen_by_id_workspace_qualified_name_or_file(monkeypatch, tmp_path, big_gold):
    src, models = big_gold
    picks = tmp_path / "picks.txt"
    picks.write_text("# my five\nGold WS/Revenue Model\n\nmg3\n", encoding="utf-8")
    code, out, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--gold-models-file", str(picks),
                           "--gold-model", "Ops*", "--incubation-workspace", "Incubation A")  # fmt: skip
    assert code == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert {g["gold"]["name"] for g in data["gold_models"]} == {"Revenue Model", "HR Model", "Ops Model"}


def test_a_selector_that_matches_nothing_stops_the_run_before_any_download(monkeypatch, tmp_path, big_gold, capsys):
    src, models = big_gold
    code, _, transport = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Gold WS", "--gold-model", "Revenue Model",
                                 "--gold-model", "Typo Model", "--incubation-workspace", "Incubation A")  # fmt: skip
    assert code == 2 and "Typo Model" in capsys.readouterr().err
    assert downloaded(transport) == set()


def test_gold_model_without_a_gold_workspace_is_a_usage_error(capsys):
    assert main(["scan", "--gold-model", "X", "--workspace", "W"]) == 2
    assert "INSIDE the gold workspaces" in capsys.readouterr().err


def test_one_workspace_can_hold_the_gold_models_and_the_copies(monkeypatch, tmp_path, tenant):
    src, models = tenant  # Incubation A: Revenue Copy + HR Stuff, Incubation B: Revenue Mine
    code, out, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Incubation A", "--gold-model", "Revenue Copy",
                           "--incubation-workspace", "Incubation A", "--incubation-workspace", "Incubation B")  # fmt: skip
    assert code == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["summary"]["gold_models"] == 1 and data["summary"]["incubation_models"] == 2  # HR Stuff + Revenue Mine, not gold itself
    assert [m["name"] for m in data["gold_models"][0]["copies"]] == ["Revenue Mine"]
    assert [m["name"] for m in data["incubation_unmatched"]] == ["HR Stuff"]


def test_everything_selected_as_gold_leaves_nothing_to_compare(monkeypatch, tmp_path, tenant):
    src, models = tenant
    code, _, _ = run_cli(monkeypatch, tmp_path, routes_for(src, models), "--gold-workspace", "Incubation B", "--workspace", "Incubation B")
    assert code == 2


def test_offline_gold_models_can_be_selected(tmp_path, capsys):
    gold, inc = tmp_path / "gold", tmp_path / "inc"
    write_model(gold, "Gold", "Sales Gold", "Sales")
    write_model(gold, "Gold", "HR Gold", "People")
    write_model(inc, "Team", "Sales Copy", "Sales")
    out = tmp_path / "out"
    assert main(["scan", "--gold-dir", str(gold), "--incubation-dir", str(inc), "--gold-model", "Sales*", "--out", str(out)]) == 0
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert [g["gold"]["name"] for g in data["gold_models"]] == ["Sales Gold"]
    assert main(["scan", "--gold-dir", str(gold), "--incubation-dir", str(inc), "--gold-model", "Nope", "--out", str(out)]) == 2


# ---- API helper ------------------------------------------------------------------------------------
def test_fetch_dataset_info_maps_owner_and_captures_errors():
    routes = {
        ("GET", f"{P}/groups/w1/datasets"): (200, {"value": [dataset("a", "A", "o@contoso.com"), {"id": "b", "name": "B", "configuredBy": ""}]}),
        ("GET", f"{P}/groups/w2/datasets"): (403, None),
    }
    api, _ = make_api(routes)
    info, errors = fetch_dataset_info(api, [WorkspaceRef("w1", "One"), WorkspaceRef("w2", "Two")])
    assert info["a"].owner == "o@contoso.com" and info["a"].web_url.endswith("/a")
    assert info["b"].owner is None  # empty configuredBy is "unknown", not a blank owner
    assert set(errors) == {"w2"} and "no access" in errors["w2"]
