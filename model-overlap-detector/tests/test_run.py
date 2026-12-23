import json
from pathlib import Path

import run
from helpers import write_model


def test_scan_without_out_goes_to_the_git_ignored_modeldev_folder():
    assert run.with_default_out(["scan", "--workspace", "W"]) == ["scan", "--workspace", "W", "--out", str(Path(".modeldev") / "overlap-detector")]


def test_an_explicit_out_is_left_alone():
    assert run.with_default_out(["scan", "--out", "x"]) == ["scan", "--out", "x"]
    assert run.with_default_out(["scan", "--out=x"]) == ["scan", "--out=x"]


def test_other_commands_are_not_changed():
    assert run.with_default_out(["workspaces"]) == ["workspaces"]
    assert run.with_default_out(["probe", "--workspace", "W"]) == ["probe", "--workspace", "W"]
    assert run.with_default_out([]) == []


def test_run_writes_to_modeldev_by_default(tmp_path, monkeypatch):
    gold, inc = tmp_path / "gold", tmp_path / "inc"
    write_model(gold, "Gold", "Sales Gold", "Sales")
    write_model(inc, "Team", "Sales Copy", "Sales")
    monkeypatch.chdir(tmp_path)
    assert run.main(["scan", "--gold-dir", str(gold), "--incubation-dir", str(inc)]) == 0
    out = tmp_path / ".modeldev" / "overlap-detector"
    assert json.loads((out / "results.json").read_text(encoding="utf-8"))["mode"] == "gold"
    assert not (tmp_path / "out").exists()  # nothing lands in an untracked-by-policy "out" folder
