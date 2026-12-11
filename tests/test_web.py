import re
import sqlite3
from pathlib import PurePosixPath, PureWindowsPath

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from markupsafe import escape  # noqa: E402

import gabareeto  # noqa: E402
from gabareeto.web.app import create_app, set_folder_command  # noqa: E402

S = "/s/evals"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "evals.db"


@pytest.fixture
def client(db):
    gabareeto.open(db).close()
    return TestClient(create_app(db))


def seed(db):
    with gabareeto.open(db) as gs:
        gs.add("2+2", expected="4", metadata={"topic": "sum"})
        gs.add("3*3", expected="9")
        gs.freeze("v1")
        gs.run("v1", model="old-model", fn=lambda x: "4", scorers=[gabareeto.exact_match])

        def new(x):
            if x == "3*3":
                raise TimeoutError("slow")
            return "4"

        gs.run("v1", model="new-model", fn=new, scorers=[gabareeto.exact_match])


# --- several golden sets -----------------------------------------------------------


def test_home_lists_only_golden_sets(client, tmp_path):
    gabareeto.open(tmp_path / "other.db").close()
    sqlite3.connect(tmp_path / "not-ours.db").execute("CREATE TABLE t (x)").connection.close()
    (tmp_path / "notes.db").write_text("not a database")
    page = client.get("/").text
    assert 'href="/s/evals"' in page and 'href="/s/other"' in page
    assert "not-ours" not in page and "notes" not in page
    assert client.get("/s/not-ours").status_code == 404
    assert client.get("/s/..%2Fevals").status_code == 404


def test_home_cards_show_counts(client, db):
    seed(db)
    page = client.get("/").text
    assert re.search(r"<dt>Examples</dt><dd>2</dd>", page)
    assert re.search(r"<dt>Runs</dt><dd>2</dd>", page)
    assert re.search(r"<dt>To review</dt><dd>3</dd>", page)


def test_create_golden_set_empty_and_from_csv(client, tmp_path):
    r = client.post("/sets", data={"name": "support-faq"})
    assert r.url.path == "/s/support-faq" and "created" in r.text
    assert gabareeto.is_golden_set(tmp_path / "support-faq.db")

    csv = "input;expected\nq1;a1\nq2;a2\n".encode("utf-8-sig")
    files = {"file": ("d.csv", csv, "text/csv")}
    r = client.post("/sets", data={"name": "from-csv.db"}, files=files)
    assert "with 2 example(s)" in r.text
    with gabareeto.open(tmp_path / "from-csv.db") as gs:
        assert [e.input for e in gs.examples()] == ["q1", "q2"]

    assert "already a file" in client.post("/sets", data={"name": "evals"}).text
    bad = client.post("/sets", data={"name": "../escape"})
    assert bad.status_code == 400 and "Use letters" in bad.text
    assert not (tmp_path.parent / "escape.db").exists()


def test_set_switcher_and_tabs(client, tmp_path):
    gabareeto.open(tmp_path / "other.db").close()
    page = client.get(f"{S}/examples").text
    assert '<option value="/s/other">other</option>' in page
    for tab in ("Overview", "Examples", "Benchmarks", "Runs", "Review", "Compare"):
        assert f">{tab}" in page


def test_non_gabareeto_file_is_refused(tmp_path):
    other = tmp_path / "app.db"
    sqlite3.connect(other).execute("CREATE TABLE t (x)").connection.close()
    with pytest.raises(gabareeto.GabareetoError, match="not a gabareeto"):
        gabareeto.open(other)


# --- overview ------------------------------------------------------------------------


def next_step(page):
    return re.search(r'class="step next".*?<h2>([^<]+)', page, re.S).group(1).strip()


def test_overview_guides_the_next_step(client, db):
    assert next_step(client.get(S).text) == "Examples"

    with gabareeto.open(db) as gs:
        gs.add("q", expected="a")
    assert next_step(client.get(S).text) == "Freeze a benchmark"

    with gabareeto.open(db) as gs:
        gs.freeze("v1")
        gs.add("new one")
    page = client.get(S).text
    assert "Since then: 1 new" in page
    assert next_step(page) == "Run models"
    assert 'gabareeto.open("evals")' in page  # the code to run is ready to copy
    assert escape(set_folder_command(db.parent.resolve())) in page


def test_overview_shows_comparison_headline(client, db):
    seed(db)
    page = client.get(S).text
    assert "new-model did the same as old-model on exact_match" in page
    assert "3 output(s) waiting for a human score" in page
    assert next_step(page) == "Review"


# --- examples --------------------------------------------------------------------------


def test_empty_pages_show_clear_messages(client):
    assert "No examples yet" in client.get(f"{S}/examples").text
    assert "No benchmarks yet" in client.get(f"{S}/benchmarks").text
    assert "No runs yet" in client.get(f"{S}/runs").text
    assert "Nothing to review yet" in client.get(f"{S}/review").text
    assert "No runs yet" in client.get(f"{S}/compare").text


def test_add_search_edit_remove_flow(client, db):
    data = {
        "input": "What is the deadline?",
        "expected": "30 days",
        "metadata": '{"source": "P10"}',
    }
    r = client.post(f"{S}/examples", data=data)
    assert r.status_code == 200 and "Example 1 added." in r.text
    client.post(f"{S}/examples", data={"input": '{"q": 1}', "input_json": "on", "expected": ""})

    assert "P10" in client.get(f"{S}/examples", params={"q": "deadline"}).text
    partial = client.get(f"{S}/examples", params={"q": "nothing"}, headers={"HX-Request": "true"})
    assert "No example matches" in partial.text and "<html" not in partial.text

    assert 'name="base_version" value="1"' in client.get(f"{S}/examples/1").text
    form = {**data, "expected": "30 calendar days"}
    r = client.post(f"{S}/examples/1/edit", data={"base_version": "1", **form})
    assert "Saved version 2." in r.text
    r = client.post(f"{S}/examples/1/edit", data={"base_version": "2", **form})
    assert "No changes" in r.text

    stale = client.post(f"{S}/examples/1/edit", data={"base_version": "1", "input": "x"})
    assert stale.status_code == 409 and "is at version 2" in stale.text

    r = client.post(f"{S}/examples/1/remove")
    assert "Example 1 removed." in r.text and "cannot be edited" in r.text
    with gabareeto.open(db) as gs:
        assert [e.expected for e in gs.history(1)] == ["30 days", "30 calendar days"]
        assert gs.get(2).input == {"q": 1}
    assert "What is the deadline?" not in client.get(f"{S}/examples").text
    removed = client.get(f"{S}/examples", params={"removed": "true"}).text
    assert "What is the deadline?" in removed


def test_history_marks_changes(client, db):
    with gabareeto.open(db) as gs:
        gs.add("What is the deadline?", expected="30 days")
        gs.edit(1, 1, expected="30 calendar days")
    page = client.get(f"{S}/examples/1").text
    assert "<ins>calendar" in page
    assert "changed: expected" in page


def test_form_errors_keep_input(client):
    r = client.post(f"{S}/examples", data={"input": "keep me", "metadata": "{not json"})
    assert r.status_code == 400 and "Metadata is not valid JSON" in r.text and "keep me" in r.text
    r = client.post(f"{S}/examples", data={"input": "q", "metadata": "[1]"})
    assert "metadata must be a dict" in r.text
    assert client.get(f"{S}/examples/42").status_code == 404


def test_content_is_escaped(client):
    client.post(
        f"{S}/examples", data={"input": "<script>alert(1)</script>", "expected": "<b>x</b>"}
    )
    page = client.get(f"{S}/examples").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_long_text_is_collapsible(client):
    client.post(f"{S}/examples", data={"input": "word " * 200})
    assert '<details class="long">' in client.get(f"{S}/examples").text


def test_import_csv(client):
    csv = "input;expected;source\nq1;a1;S1\n;\nq1;a1;S1\n".encode("utf-8-sig")
    r = client.post(f"{S}/examples/import", files={"file": ("data.csv", csv, "text/csv")})
    assert "Imported 1 example(s). Skipped 1 empty and 1 duplicate row(s)." in r.text
    r = client.post(
        f"{S}/examples/import", files={"file": ("bad.csv", b"question\nx\n", "text/csv")}
    )
    assert "Import failed" in r.text


# --- benchmarks and runs ---------------------------------------------------------------


def test_benchmark_creation_with_selection(client, db):
    with gabareeto.open(db) as gs:
        for q in ("a", "b", "c"):
            gs.add(q)
    assert 'value="v1"' in client.get(f"{S}/benchmarks").text  # suggested name
    r = client.post(f"{S}/benchmarks", data={"name": "v1", "example_id": ["1", "3"]})
    assert "Benchmark &#39;v1&#39; frozen with 2 example(s)." in r.text
    r = client.post(f"{S}/benchmarks", data={"name": "v1", "example_id": ["1"]})
    assert r.status_code == 400 and "already exists" in r.text
    assert "at least one" in client.post(f"{S}/benchmarks", data={"name": "none"}).text
    with gabareeto.open(db) as gs:
        gs.edit(1, 1, input="a2")
    page = client.get(f"{S}/benchmarks/1").text
    assert "now v2" in page and "No runs on this benchmark" in page


def test_runs_pages_and_progress(client, db):
    seed(db)
    page = client.get(f"{S}/runs").text
    assert "old-model" in page and "new-model" in page and "3 to score" in page
    assert "<html" not in client.get(f"{S}/runs", headers={"HX-Request": "1"}).text
    run = client.get(f"{S}/runs/2").text
    assert "TimeoutError: slow" in run and "exact_match" in run
    assert "No errors in this run." in client.get(f"{S}/runs/1", params={"show": "errors"}).text


# --- review ------------------------------------------------------------------------------


def test_blind_review_hides_model_and_saves_scores(client, db):
    seed(db)
    first = client.get(f"{S}/review")  # one benchmark waiting: goes straight to it
    assert first.url.path == f"{S}/review/1"
    assert "0 of 3 reviewed" in first.text and "<kbd>1</kbd>" in first.text
    for _ in range(3):
        page = client.get(f"{S}/review/1").text
        assert "old-model" not in page and "new-model" not in page
        output_id = re.search(r'name="output_id" value="(\d+)"', page).group(1)
        r = client.post(f"{S}/review/1", data={"output_id": output_id, "value": "0.5"})
        assert "Score saved." in r.text
    assert "All done" in client.get(f"{S}/review/1").text
    assert "badge improved" in client.get(f"{S}/review").text
    assert "Choose correct" in client.post(f"{S}/review/1", data={"output_id": "1"}).text


# --- compare -------------------------------------------------------------------------------


def test_compare_page_filters_and_csv(client, db):
    seed(db)
    page = client.get(f"{S}/compare").text
    assert "new-model did the same as old-model" in page and "Incomplete (1)" in page
    assert "TimeoutError" in page
    params = {"bench": 1, "a": 1, "b": 2, "scorer": "exact_match", "status": "same"}
    filtered = client.get(f"{S}/compare", params=params).text
    assert "2+2" in filtered and "3*3" not in filtered.split("<tbody>")[1]
    csv = client.get(f"{S}/compare.csv", params={"a": 1, "b": 2, "scorer": "exact_match"})
    assert csv.headers["content-type"].startswith("text/csv")
    lines = csv.text.strip().splitlines()
    assert lines[0].startswith("example_id,version,input,expected,output_a (old-model)")
    assert lines[2].endswith("incomplete") and "ERROR: TimeoutError: slow" in lines[2]


def test_compare_picks_runs_of_one_benchmark(client, db):
    seed(db)
    with gabareeto.open(db) as gs:
        gs.freeze("v2", [1])
        gs.run("v2", model="other", fn=lambda x: "4", scorers=[gabareeto.exact_match])
    assert "This benchmark has 1 run" in client.get(f"{S}/compare", params={"bench": 2}).text
    page = client.get(f"{S}/compare", params={"a": 1, "b": 3}).text  # b is not on a's benchmark
    assert "old-model" in page and "new-model" in page and ">other<" not in page


def test_compare_without_scores(client, db):
    with gabareeto.open(db) as gs:
        gs.add("q")
        gs.freeze("v1")
        gs.run("v1", model="a", fn=lambda x: "x")
        gs.run("v1", model="b", fn=lambda x: "y")
    assert "These runs have no scores yet" in client.get(f"{S}/compare").text


def test_file_pickers_use_the_styled_drop_area(client):
    for url in ("/", f"{S}/examples"):
        page = client.get(url).text
        assert 'class="dropzone"' in page and "Choose a CSV file" in page
    assert client.get("/static/gabareeto.js").status_code == 200


def test_folder_command_suits_the_shell():
    posix = set_folder_command(PurePosixPath("/data/my evals"), windows=False)
    assert posix == "export GABAREETO_DIR='/data/my evals'"
    plain = set_folder_command(PurePosixPath("/data/evals"), windows=False)
    assert plain == "export GABAREETO_DIR=/data/evals"
    windows = set_folder_command(PureWindowsPath(r"C:\Users\o'neil\evals"), windows=True)
    assert windows == r"$env:GABAREETO_DIR = 'C:\Users\o''neil\evals'"
