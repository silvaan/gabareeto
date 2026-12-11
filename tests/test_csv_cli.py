import subprocess
import sys

import pytest

import gabareeto
from gabareeto import GabareetoError
from gabareeto.cli import main


def write(path, text, encoding="utf-8"):
    path.write_bytes(text.encode(encoding))
    return path


def test_import_comma_with_metadata(gs, tmp_path):
    csv = write(
        tmp_path / "data.csv",
        "input,expected,source,page\n"
        "What is the deadline?,30 days,Policy 10,3\n"
        '"Multi\nline, with comma",,Policy 11,\n',
    )
    result = gs.import_csv(csv)
    assert (result.added, result.skipped_empty, result.skipped_duplicate) == (2, 0, 0)
    a, b = gs.examples()
    assert (a.input, a.expected, a.metadata) == (
        "What is the deadline?",
        "30 days",
        {"source": "Policy 10", "page": "3"},
    )
    assert (b.input, b.expected, b.metadata) == (
        "Multi\nline, with comma",
        None,
        {"source": "Policy 11"},
    )


def test_import_semicolon_with_bom_and_accents(gs, tmp_path):
    csv = write(
        tmp_path / "data.csv",
        "input;expected;fonte\nQual o prazo?;30 dias, úteis;Norma 10\n",
        "utf-8-sig",
    )
    assert gs.import_csv(csv).added == 1
    ex = gs.examples()[0]
    assert (ex.input, ex.expected, ex.metadata) == (
        "Qual o prazo?",
        "30 dias, úteis",
        {"fonte": "Norma 10"},
    )


def test_import_skips_empty_and_duplicates_and_reports(gs, tmp_path):
    gs.add("already here")
    removed = gs.add("removed one")
    gs.remove(removed.id)
    csv = write(
        tmp_path / "data.csv",
        "input,expected\nnew,1\n\n ,2\nalready here,3\nnew,4\nremoved one,5\n",
    )
    result = gs.import_csv(csv)
    assert (result.added, result.skipped_empty, result.skipped_duplicate) == (2, 2, 2)
    assert [e.input for e in gs.examples()] == ["already here", "new", "removed one"]


def test_import_errors(gs, tmp_path):
    with pytest.raises(GabareetoError, match="'input' column"):
        gs.import_csv(write(tmp_path / "a.csv", "question,answer\nx,y\n"))
    with pytest.raises(GabareetoError, match="UTF-8"):
        gs.import_csv(write(tmp_path / "b.csv", "input\nação\n", "latin-1"))
    with pytest.raises(GabareetoError, match="empty"):
        gs.import_csv(write(tmp_path / "c.csv", ""))


def test_export_round_trip(gs, tmp_path):
    gs.add("q1", expected="a1", metadata={"source": "S1"})
    gs.add({"json": True}, expected=[1, 2], metadata={"page": 4})
    gs.add("q3")
    gs.remove(gs.add("gone").id)
    out = tmp_path / "out.csv"
    assert gs.export_csv(out) == 3
    assert out.read_text(encoding="utf-8").splitlines()[0] == "input,expected,page,source"

    with gabareeto.open(tmp_path / "copy.db") as copy:
        assert copy.import_csv(out).added == 3
        assert [(e.input, e.expected, e.metadata) for e in copy.examples()] == [
            ("q1", "a1", {"source": "S1"}),
            ('{"json": true}', "[1, 2]", {"page": "4"}),  # cells come back as text
            ("q3", None, {}),
        ]


def test_cli_import_export(tmp_path, capsys):
    db = tmp_path / "evals.db"
    src = write(tmp_path / "in.csv", "input;expected\nq1;a1\nq2;a2\nq1;a1\n")
    assert main(["import", str(db), str(src)]) == 0
    assert "Imported 2 example(s); skipped 0 empty and 1 duplicate" in capsys.readouterr().out
    assert main(["export", str(db), str(tmp_path / "out.csv")]) == 0
    assert "Exported 2 active example(s)" in capsys.readouterr().out
    assert main(["import", str(db), str(tmp_path / "missing.csv")]) == 1
    assert "error:" in capsys.readouterr().err


def test_cli_entry_point_runs(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "gabareeto.cli", "--version"], capture_output=True, text=True
    )
    assert result.stdout.strip() == f"gabareeto {gabareeto.__version__}"
