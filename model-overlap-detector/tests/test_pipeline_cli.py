import csv
import json
from html.parser import HTMLParser

from overlap_detector.cli import main
from overlap_detector.tmdl import load_models_dir

from helpers import write_model


def test_offline_scan_writes_all_reports(tmp_path, capsys):
    root = tmp_path / "models"
    write_model(root, "Sales-dev", "Sales Model", "Sales")  # promotion chain with prod
    write_model(root, "Sales-prod", "Sales Model", "Sales")
    write_model(root, "Team A", "Revenue", "Rev")  # cross-workspace duplicate pair
    write_model(root, "Team B", "Revenue copy", "Rev")
    write_model(root, "Team C", "HR", "HR")
    assert len(load_models_dir(root)) == 5

    out = tmp_path / "out"
    assert main(["scan", "--models-dir", str(root), "--out", str(out)]) == 0
    for name in ("results.json", "worklist.csv", "report.md", "dashboard.html"):
        assert (out / name).exists()

    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert data["summary"]["clusters"] == 1 and data["summary"]["promotion_chains"] == 1
    names = {data["clusters"][0]["keeper"]["name"]} | {m["name"] for m in data["clusters"][0]["members"]}
    assert names == {"Revenue", "Revenue copy"}
    assert data["clusters"][0]["members"][0]["action"] == "VERIFY"  # offline: freshness not fetched

    rows = list(csv.DictReader((out / "worklist.csv").open(encoding="utf-8-sig")))
    assert {r["role"] for r in rows} == {"KEEP", "duplicate"}

    class Checker(HTMLParser):
        tags = 0

        def handle_starttag(self, tag, attrs):
            self.tags += 1

    c = Checker()
    c.feed((out / "dashboard.html").read_text(encoding="utf-8"))
    assert c.tags > 20 and "Revenue copy" in (out / "dashboard.html").read_text(encoding="utf-8")


def test_scan_requires_a_target(capsys):
    assert main(["scan"]) == 2


def test_empty_models_dir_returns_1(tmp_path):
    (tmp_path / "x").mkdir()
    assert main(["scan", "--models-dir", str(tmp_path)]) == 1
