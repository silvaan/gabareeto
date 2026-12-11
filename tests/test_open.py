"""Opening golden sets by name (GABAREETO_DIR or current folder) or by path."""

from pathlib import Path

import pytest

import gabareeto
from gabareeto import GabareetoError
from gabareeto.cli import main, ui_target


def test_name_uses_gabareeto_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("GABAREETO_DIR", str(tmp_path))
    with gabareeto.open("support-faq") as gs:
        gs.add("q")
    assert gs.path == tmp_path / "support-faq.db"
    with gabareeto.open("support-faq") as gs:
        assert len(gs.examples()) == 1


def test_name_without_gabareeto_dir_uses_current_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GABAREETO_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    gabareeto.open("faq.v2").close()
    assert (tmp_path / "faq.v2.db").is_file()


@pytest.mark.parametrize("target", ["evals.db", "sub/evals.db", "sub/evals", Path("sub/x.sqlite")])
def test_paths_are_used_as_given(tmp_path, monkeypatch, target):
    monkeypatch.setenv("GABAREETO_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sub").mkdir()
    with gabareeto.open(target) as gs:
        assert gs.path == Path(target)
    assert (tmp_path / target).is_file()


@pytest.mark.parametrize("bad", ["", "  ", "my faq", "-faq", "faq?"])
def test_invalid_names_are_refused(bad):
    with pytest.raises(GabareetoError):
        gabareeto.open(bad)


def test_missing_gabareeto_dir_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("GABAREETO_DIR", str(tmp_path / "missing"))
    with pytest.raises(GabareetoError, match="GABAREETO_DIR"):
        gabareeto.open("faq")


def test_cli_import_and_export_by_name(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GABAREETO_DIR", str(tmp_path))
    csv = tmp_path / "in.csv"
    csv.write_text("input,expected\nq1,a1\n", encoding="utf-8")
    assert main(["import", "faq", str(csv)]) == 0
    assert main(["export", "faq", str(tmp_path / "out.csv")]) == 0
    assert "Exported 1 active example(s)" in capsys.readouterr().out
    assert (tmp_path / "faq.db").is_file()


def test_ui_target(tmp_path, monkeypatch):
    monkeypatch.setenv("GABAREETO_DIR", str(tmp_path))
    assert ui_target(None) == (tmp_path, "/")
    assert ui_target(str(tmp_path)) == (tmp_path, "/")
    assert ui_target("faq") == (tmp_path / "faq.db", "/s/faq")
    assert gabareeto.is_golden_set(tmp_path / "faq.db")
    monkeypatch.chdir(tmp_path)
    assert ui_target("other.db") == (Path("other.db"), "/s/other")
    monkeypatch.setenv("GABAREETO_DIR", str(tmp_path / "missing"))
    with pytest.raises(GabareetoError):
        ui_target(None)
