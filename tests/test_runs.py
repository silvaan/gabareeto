import sqlite3

import pytest

import gabareeto
from gabareeto import (
    BenchmarkMismatch,
    GabareetoError,
    NotInBenchmark,
    RemovedExample,
    exact_match,
)


@pytest.fixture
def seeded(gs):
    gs.add("2+2", expected="4", metadata={"topic": "sum"})
    gs.add("3*3", expected="9", metadata={"topic": "product"})
    gs.add("10-7", expected="3", metadata={"topic": "difference"})
    return gs


def calculator(text):
    return str(eval(text))  # noqa: S307 - test fixture on trusted input


def always_four(text):
    return "4"


# --- benchmarks ---------------------------------------------------------------


def test_freeze_takes_current_versions_of_active_examples(seeded):
    seeded.edit(1, 1, expected=" 4 ")
    seeded.remove(3)
    bench = seeded.freeze("v1")
    assert (bench.name, bench.size) == ("v1", 2)
    assert [(e.id, e.version) for e in seeded.benchmark_examples("v1")] == [(1, 2), (2, 1)]
    assert seeded.benchmark("v1") == bench
    assert seeded.benchmarks() == [bench]


def test_freeze_with_selection(seeded):
    bench = seeded.freeze("only-two", [2, 2])
    assert [e.id for e in seeded.benchmark_examples(bench)] == [2]


def test_freeze_refusals(seeded):
    seeded.freeze("v1")
    with pytest.raises(GabareetoError, match="already exists"):
        seeded.freeze("v1")
    with pytest.raises(GabareetoError):
        seeded.freeze("  ")
    with pytest.raises(GabareetoError):
        seeded.freeze("missing", [99])
    seeded.remove(3)
    with pytest.raises(RemovedExample):
        seeded.freeze("removed", [3])
    with pytest.raises(GabareetoError, match="at least one"):
        seeded.freeze("empty", [])


def test_editing_or_removing_examples_does_not_change_benchmark(seeded):
    seeded.freeze("v1")
    before = seeded.benchmark_examples("v1")
    seeded.edit(1, 1, input="2 + 2", expected="four")
    seeded.remove(2)
    seeded.add("1+1", expected="2")
    after = seeded.benchmark_examples("v1")
    assert [(e.id, e.version, e.input, e.expected) for e in after] == [
        (e.id, e.version, e.input, e.expected) for e in before
    ]
    assert seeded.benchmark("v1").size == 3


def test_benchmark_rows_cannot_be_changed(seeded):
    seeded.freeze("v1")
    for sql in (
        "DELETE FROM benchmark_item",
        "UPDATE benchmark_item SET example_version = 2",
        "UPDATE benchmark SET name = 'other'",
        "DELETE FROM benchmark",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            seeded._conn.execute(sql)


# --- runs -----------------------------------------------------------------------


def test_run_stores_outputs_and_scores(seeded):
    seeded.freeze("v1")
    run = seeded.run("v1", model="calc", fn=calculator, scorers=[exact_match], config={"t": 0})
    assert (run.done, run.errors, run.pending) == (3, 0, 0)
    assert run.config == {"t": 0}
    outputs = seeded.outputs(run)
    assert [o.response for o in outputs] == ["4", "9", "3"]
    assert all(o.scores["exact_match"].value == 1.0 for o in outputs)
    assert seeded.runs() == [run] and seeded.runs("v1") == [run]


def test_run_accepts_json_outputs(seeded):
    seeded.freeze("v1")
    run = seeded.run("v1", model="json", fn=lambda x: {"answer": x, "n": [1]})
    assert seeded.outputs(run)[0].response == {"answer": "2+2", "n": [1]}


def test_error_in_one_example_does_not_stop_the_run(seeded):
    seeded.freeze("v1")

    def flaky(text):
        if text == "3*3":
            raise TimeoutError("model timed out")
        return calculator(text)

    run = seeded.run("v1", model="flaky", fn=flaky, scorers=[exact_match])
    assert (run.done, run.errors, run.pending) == (2, 1, 0)
    failed = [o for o in seeded.outputs(run) if o.error]
    assert failed[0].error == "TimeoutError: model timed out"
    assert failed[0].scores == {}


def test_unserializable_output_is_an_error(seeded):
    seeded.freeze("v1")
    run = seeded.run("v1", model="bad", fn=lambda x: object())
    assert run.errors == 3


def test_failed_run_resumes_without_repeating_successes(seeded):
    seeded.freeze("v1")
    calls = []

    def flaky(text):
        calls.append(text)
        if text == "3*3" and calls.count(text) == 1:
            raise ConnectionError("rate limited")
        return calculator(text)

    run = seeded.run("v1", model="flaky", fn=flaky, scorers=[exact_match])
    assert run.errors == 1
    first_ids = {o.example.id: o.id for o in seeded.outputs(run) if not o.error}

    resumed = seeded.resume(run, fn=flaky, scorers=[exact_match])

    assert (resumed.done, resumed.errors, resumed.pending) == (3, 0, 0)
    assert calls == ["2+2", "3*3", "10-7", "3*3"]
    after = {o.example.id: o for o in seeded.outputs(run)}
    assert {i: after[i].id for i in first_ids} == first_ids
    assert after[2].response == "9" and after[2].scores["exact_match"].value == 1.0
    count = seeded._conn.execute("SELECT COUNT(*) FROM output WHERE run_id = ?", (run.id,))
    assert count.fetchone()[0] == 4  # the failed attempt is kept


def test_resume_after_interruption_runs_pending_examples(seeded):
    seeded.freeze("v1")

    def interrupted(text):
        if text == "3*3":
            raise KeyboardInterrupt
        return calculator(text)

    with pytest.raises(KeyboardInterrupt):
        seeded.run("v1", model="calc", fn=interrupted)
    run = seeded.runs()[0]
    assert (run.done, run.errors, run.pending) == (1, 0, 2)
    assert seeded.resume(run.id, fn=calculator).done == 3


def test_resume_adds_missing_scores_only(seeded):
    seeded.freeze("v1")
    run = seeded.run("v1", model="calc", fn=calculator)
    calls = []

    def length(input, expected, output, metadata):
        calls.append(input)
        return 1.0

    seeded.resume(run, fn=lambda x: pytest.fail("fn must not run again"), scorers=[length])
    seeded.resume(run, fn=calculator, scorers=[length, exact_match])
    assert calls == ["2+2", "3*3", "10-7"]
    assert set(seeded.outputs(run)[0].scores) == {"length", "exact_match"}


def test_scorer_failure_warns_and_stores_nothing(seeded):
    seeded.freeze("v1")

    def broken(input, expected, output, metadata):
        return 2.0 if input == "2+2" else 1.0

    with pytest.warns(UserWarning, match="1 score"):
        run = seeded.run("v1", model="calc", fn=calculator, scorers=[broken])
    assert [("broken" in o.scores) for o in seeded.outputs(run)] == [False, True, True]


def test_run_refusals(seeded):
    seeded.freeze("v1")
    seeded.run("v1", model="calc", fn=calculator)
    with pytest.raises(GabareetoError, match="resume"):
        seeded.run("v1", model="calc", fn=calculator)
    with pytest.raises(GabareetoError, match="named"):
        seeded.run("v1", model="x", fn=calculator, scorers=[lambda *a: 1.0])
    with pytest.raises(GabareetoError, match="reserved"):

        def human(*a):
            return 1.0

        seeded.run("v1", model="x", fn=calculator, scorers=[human])
    with pytest.raises(GabareetoError):
        seeded.run("nope", model="x", fn=calculator)
    with pytest.raises(GabareetoError):
        seeded.run("v1", model="x", fn="not callable")
    assert len(seeded.runs()) == 1


def test_output_outside_benchmark_is_refused(seeded):
    seeded.freeze("v1", [1])
    run = seeded.run("v1", model="calc", fn=calculator)
    with pytest.raises(NotInBenchmark):
        seeded._add_output(run.id, 2, 1, '"9"', None)
    seeded.edit(1, 1, expected="four")
    with pytest.raises(NotInBenchmark):
        seeded._add_output(run.id, 1, 2, '"4"', None)  # newer version is not frozen
    with pytest.raises(sqlite3.IntegrityError):
        seeded._conn.execute(
            "INSERT INTO output (run_id, example_id, example_version, response, created_at)"
            " VALUES (?, 2, 1, '\"9\"', 'now')",
            (run.id,),
        )


# --- scores -----------------------------------------------------------------------


def test_human_scores_and_rescoring(seeded):
    seeded.freeze("v1")
    run = seeded.run("v1", model="calc", fn=always_four)
    out = seeded.outputs(run)[1]
    seeded.score(out.id, 0, comment="wrong")
    seeded.score(out.id, 0.5, comment="close enough?")
    latest = seeded.outputs(run)[1].scores["human"]
    assert (latest.value, latest.comment) == (0.5, "close enough?")
    with pytest.raises(GabareetoError):
        seeded.score(out.id, 0.7)
    with pytest.raises(GabareetoError):
        seeded.score(out.id, 1.5, scorer="judge")
    with pytest.raises(GabareetoError):
        seeded.score(999, 1)
    assert seeded.score(out.id, 0.7, scorer="judge").value == 0.7


def test_error_output_cannot_be_scored(seeded):
    seeded.freeze("v1")
    run = seeded.run("v1", model="boom", fn=lambda x: 1 / 0)
    with pytest.raises(GabareetoError, match="error"):
        seeded.score(seeded.outputs(run)[0].id, 1)


def test_exact_match():
    assert exact_match("q", "30 days", " 30 days\n", {}) == 1.0
    assert exact_match("q", "30 days", "30 Days", {}) == 0.0
    assert exact_match("q", {"a": 1}, {"a": 1}, {}) == 1.0
    with pytest.raises(GabareetoError):
        exact_match("q", None, "x", {})


# --- compare ------------------------------------------------------------------------


def test_compare_counts_means_and_rows(seeded):
    seeded.add("1+1", expected="2")
    seeded.freeze("v1")
    a = seeded.run("v1", model="old", fn=always_four, scorers=[exact_match])

    def new(text):
        if text == "1+1":
            raise RuntimeError("down")
        return "4" if text == "10-7" else calculator(text)

    b = seeded.run("v1", model="new", fn=new, scorers=[exact_match])
    cmp = seeded.compare(a, b, scorer="exact_match")

    # ex1 same (1,1), ex2 improved (0->1), ex3 same (0,0), ex4 incomplete (error in B)
    assert [r.status for r in cmp.rows] == ["same", "improved", "same", "incomplete"]
    assert (cmp.improved, cmp.worsened, cmp.same, cmp.incomplete, cmp.paired) == (1, 0, 2, 1, 3)
    assert cmp.mean_a == pytest.approx(1 / 3)
    assert cmp.mean_b == pytest.approx(2 / 3)
    assert cmp.rows[3].output_b.error == "RuntimeError: down"
    assert seeded.compare(b.id, a.id, "exact_match").worsened == 1
    assert "rows" not in repr(cmp)


def test_compare_uses_latest_human_score_and_missing_scores_are_incomplete(seeded):
    seeded.freeze("v1")
    a = seeded.run("v1", model="a", fn=calculator)
    b = seeded.run("v1", model="b", fn=always_four)
    outs_a, outs_b = seeded.outputs(a), seeded.outputs(b)
    seeded.score(outs_a[0].id, 1)
    seeded.score(outs_b[0].id, 1)
    seeded.score(outs_b[0].id, 0.5)
    seeded.score(outs_a[1].id, 1)
    cmp = seeded.compare(a, b, "human")
    assert [r.status for r in cmp.rows] == ["worsened", "incomplete", "incomplete"]
    assert (cmp.mean_a, cmp.mean_b, cmp.paired) == (1.0, 0.5, 1)


def test_compare_refuses_runs_of_different_benchmarks(seeded):
    seeded.freeze("v1")
    seeded.freeze("v2", [1, 2])
    a = seeded.run("v1", model="calc", fn=calculator, scorers=[exact_match])
    b = seeded.run("v2", model="calc", fn=calculator, scorers=[exact_match])
    with pytest.raises(BenchmarkMismatch):
        seeded.compare(a, b, "exact_match")


def test_compare_refuses_unknown_scorer(seeded):
    seeded.freeze("v1")
    a = seeded.run("v1", model="a", fn=calculator, scorers=[exact_match])
    with pytest.raises(GabareetoError, match="no 'typo' scores"):
        seeded.compare(a, a, "typo")


def test_usage_from_the_spec(tmp_path):
    gs = gabareeto.open(tmp_path / "evals.db")
    gs.add("What is the deadline?", expected="30 days", metadata={"source": "Policy 10"})
    bench = gs.freeze("v1")
    run_a = gs.run(bench, model="old", fn=lambda q: "15 days", scorers=[gabareeto.exact_match])
    run_b = gs.run(bench, model="new", fn=lambda q: "30 days", scorers=[gabareeto.exact_match])
    cmp = gs.compare(run_a, run_b, scorer="exact_match")
    assert (cmp.mean_a, cmp.mean_b, cmp.improved) == (0.0, 1.0, 1)
    gs.close()
