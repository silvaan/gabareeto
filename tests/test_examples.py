import sqlite3

import pytest

import gabareeto
from gabareeto import GabareetoError, RemovedExample, VersionConflict


def raw(gs, sql, params=()):
    return gs._conn.execute(sql, params).fetchall()


def test_add_starts_at_version_one_and_keeps_text_and_json(gs):
    a = gs.add("What is the deadline?", expected="30 days", metadata={"source": "Policy 10"})
    b = gs.add({"invoice": "INV-1"}, expected={"total": 12.5, "items": [1, 2]})
    assert (a.id, a.version, b.id, b.version) == (1, 1, 2, 1)
    assert a.input == "What is the deadline?"
    assert a.expected == "30 days"
    assert a.metadata == {"source": "Policy 10"}
    assert a.deleted_at is None
    assert b.input == {"invoice": "INV-1"}
    assert b.expected == {"total": 12.5, "items": [1, 2]}
    assert gs.add("42").input == "42"
    assert gs.add(42).input == 42


def test_expected_is_optional(gs):
    assert gs.add("no answer yet").expected is None


@pytest.mark.parametrize("bad", [None, "", "   "])
def test_add_rejects_empty_input(gs, bad):
    with pytest.raises(GabareetoError):
        gs.add(bad)


def test_add_rejects_bad_metadata_and_unserializable_values(gs):
    with pytest.raises(GabareetoError):
        gs.add("q", metadata=["not", "a", "dict"])
    with pytest.raises(GabareetoError):
        gs.add({"x": object()})
    with pytest.raises(GabareetoError):
        gs.add("q", expected=float("nan"))
    assert gs.examples() == []


def test_edit_preserves_previous_version_intact(gs):
    v1 = gs.add("What is the deadline?", expected="30 days", metadata={"source": "Policy 10"})
    row_before = raw(gs, "SELECT * FROM example WHERE id = 1 AND version = 1")

    v2 = gs.edit(v1.id, 1, expected="30 calendar days")

    assert v2.version == 2
    assert v2.expected == "30 calendar days"
    assert v2.input == v1.input and v2.metadata == v1.metadata
    assert gs.get(v1.id, 1) == v1
    assert raw(gs, "SELECT * FROM example WHERE id = 1 AND version = 1") == row_before
    assert [e.version for e in gs.history(v1.id)] == [1, 2]
    assert gs.get(v1.id) == v2


def test_edit_without_change_creates_no_version(gs):
    ex = gs.add("q", expected="a", metadata={"b": 1, "a": 2})
    same = gs.edit(ex.id, 1, input="q", expected="a", metadata={"a": 2, "b": 1})
    assert same == ex
    assert gs.edit(ex.id, 1) == ex
    assert len(gs.history(ex.id)) == 1


def test_edit_can_clear_expected(gs):
    ex = gs.add("q", expected="a")
    assert gs.edit(ex.id, 1, expected=None).expected is None


def test_edit_from_stale_version_is_refused(gs):
    ex = gs.add("q", expected="a")
    gs.edit(ex.id, 1, expected="b")
    with pytest.raises(VersionConflict, match="version 2"):
        gs.edit(ex.id, 1, expected="c")
    assert gs.get(ex.id).expected == "b"
    assert len(gs.history(ex.id)) == 2


def test_remove_marks_latest_version_and_blocks_edits(gs):
    ex = gs.add("q", expected="a")
    gs.edit(ex.id, 1, expected="b")
    removed = gs.remove(ex.id)

    assert removed.version == 2 and removed.deleted_at is not None
    assert gs.get(ex.id, 1).deleted_at is None
    with pytest.raises(RemovedExample):
        gs.edit(ex.id, 2, expected="c")
    with pytest.raises(RemovedExample):
        gs.remove(ex.id)
    assert gs.examples() == []
    assert gs.examples(include_removed=True) == [removed]
    assert len(gs.history(ex.id)) == 2


def test_missing_example(gs):
    with pytest.raises(GabareetoError):
        gs.get(99)
    with pytest.raises(GabareetoError):
        gs.get(gs.add("q").id, 5)
    with pytest.raises(GabareetoError):
        gs.history(99)
    with pytest.raises(GabareetoError):
        gs.edit(99, 1, input="x")
    with pytest.raises(GabareetoError):
        gs.remove(99)


def test_examples_lists_latest_versions_and_searches(gs):
    a = gs.add("What is the deadline?", expected="30 days", metadata={"source": "Policy 10"})
    gs.add("Who approves the budget?", expected="The board")
    gs.add("Ação de 50% do valor", expected="sim")
    gs.edit(a.id, 1, input="What is the payment deadline?")

    assert [(e.id, e.version) for e in gs.examples()] == [(1, 2), (2, 1), (3, 1)]
    assert [e.id for e in gs.examples(search="DEADLINE")] == [1]
    assert [e.id for e in gs.examples(search="board")] == [2]
    assert [e.id for e in gs.examples(search="policy 10")] == [1]
    assert [e.id for e in gs.examples(search="Ação")] == [3]
    assert [e.id for e in gs.examples(search="50%")] == [3]
    assert gs.examples(search="5_%") == []


def test_data_persists_after_reopening(tmp_path):
    path = tmp_path / "evals.db"
    with gabareeto.open(path) as gs:
        ex = gs.add("q", expected="a")
        gs.edit(ex.id, 1, expected="b")
    with gabareeto.open(path) as gs:
        assert [e.expected for e in gs.history(1)] == ["a", "b"]
        assert raw(gs, "PRAGMA journal_mode")[0][0] == "wal"


# --- the database itself refuses to break the rules ---------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE example SET input = '\"changed\"' WHERE id = 1",
        "UPDATE example SET deleted_at = 'x' WHERE id = 1 AND version = 1",
        "DELETE FROM example",
        "INSERT INTO example (id, version, input, created_at) VALUES (1, 5, '\"x\"', 'now')",
        "INSERT INTO example (id, version, input, created_at, deleted_at)"
        " VALUES (2, 1, '\"x\"', 'now', 'now')",
    ],
)
def test_database_refuses_rewrites(gs, sql):
    ex = gs.add("q")
    gs.edit(ex.id, 1, input="q2")
    with pytest.raises(sqlite3.IntegrityError):
        gs._conn.execute(sql)
    assert len(gs.history(ex.id)) == 2


def test_database_refuses_new_version_of_removed_example(gs):
    ex = gs.add("q")
    gs.remove(ex.id)
    with pytest.raises(sqlite3.IntegrityError):
        gs._conn.execute(
            "INSERT INTO example (id, version, input, created_at) VALUES (1, 2, '\"x\"', 'now')"
        )
