import pytest

from overlap_detector.cli import UsageError, _read_selectors, main

from helpers import write_model

TEXT = "# gold workspaces\r\nGold\r\n\r\n   Gold Extra   \r\nSales*\r\n"
EXPECTED = ["Gold", "Gold Extra", "Sales*"]


def save(tmp_path, data: bytes, name="names.txt") -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_file_is_read_in_the_encodings_windows_tools_write(tmp_path, encoding):
    # utf-8: VS Code / modern Notepad; utf-8-sig: older Notepad; utf-16: PowerShell 5.1 (> and Out-File)
    assert _read_selectors(None, save(tmp_path, TEXT.encode(encoding))) == EXPECTED


def test_utf16_big_endian_with_bom(tmp_path):
    assert _read_selectors(None, save(tmp_path, b"\xfe\xff" + TEXT.encode("utf-16-be"))) == EXPECTED


def test_comments_blank_lines_and_spaces_are_ignored_and_wildcards_kept(tmp_path):
    assert _read_selectors(None, save(tmp_path, b"# only a comment\n\n   \n  Fin*  \n")) == ["Fin*"]


def test_file_is_combined_with_flags_in_order(tmp_path):
    assert _read_selectors(["From flag"], save(tmp_path, TEXT.encode())) == ["From flag", *EXPECTED]


def test_non_ascii_names_survive(tmp_path):
    assert _read_selectors(None, save(tmp_path, "Ventes \u00e9t\u00e9\n".encode("utf-8-sig"))) == ["Ventes \u00e9t\u00e9"]


def test_missing_file_is_a_clear_usage_error_not_a_traceback(tmp_path):
    with pytest.raises(UsageError, match="cannot read selector file"):
        _read_selectors(None, str(tmp_path / "nope.txt"))


def test_undecodable_file_is_a_clear_usage_error(tmp_path):
    with pytest.raises(UsageError, match="not UTF-8 or UTF-16"):
        _read_selectors(None, save(tmp_path, "Caf\u00e9".encode("cp1252")))


def test_cli_exits_2_with_a_message_for_a_bad_file(tmp_path, capsys):
    assert main(["scan", "--workspaces-file", str(tmp_path / "missing.txt")]) == 2
    assert "cannot read selector file" in capsys.readouterr().err
    assert main(["scan", "--gold-workspaces-file", str(tmp_path / "missing.txt"), "--workspace", "W"]) == 2


def test_gold_models_file_saved_as_utf16_selects_the_gold_models(tmp_path, capsys):
    gold, inc = tmp_path / "gold", tmp_path / "inc"
    write_model(gold, "Gold", "Sales Gold", "Sales")
    write_model(gold, "Gold", "HR Gold", "People")
    write_model(inc, "Team", "Sales Copy", "Sales")
    picks = save(tmp_path, "# only this one\r\nSales Gold\r\n".encode("utf-16"), "picks.txt")
    out = tmp_path / "out"
    assert main(["scan", "--gold-dir", str(gold), "--incubation-dir", str(inc), "--gold-models-file", picks, "--out", str(out)]) == 0
    assert "Compared 1 gold models" in capsys.readouterr().out
