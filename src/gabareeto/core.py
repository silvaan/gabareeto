"""The GoldenSet class, the records it returns, its errors and the built-in scorer."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import warnings
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import db

# --- errors ------------------------------------------------------------------


class GabareetoError(Exception):
    """Base class for every error gabareeto raises on purpose."""


class VersionConflict(GabareetoError):
    """The edit started from a version that is no longer the latest."""


class RemovedExample(GabareetoError):
    """The example is removed and cannot be changed or frozen."""


class NotInBenchmark(GabareetoError):
    """The (example, version) pair is not part of the run's benchmark."""


class BenchmarkMismatch(GabareetoError):
    """The two runs were made on different benchmarks."""


# --- records -----------------------------------------------------------------


@dataclass(frozen=True)
class Example:
    id: int
    version: int
    input: Any
    expected: Any
    metadata: dict
    created_at: str
    deleted_at: str | None


@dataclass(frozen=True)
class Benchmark:
    id: int
    name: str
    created_at: str
    size: int


@dataclass(frozen=True)
class Run:
    id: int
    benchmark: Benchmark
    model: str
    config: dict
    created_at: str
    done: int
    errors: int
    pending: int


@dataclass(frozen=True)
class Score:
    scorer: str
    value: float
    comment: str | None
    created_at: str


@dataclass(frozen=True)
class Output:
    id: int
    run_id: int
    example: Example
    response: Any
    error: str | None
    created_at: str
    scores: dict[str, Score]


IMPROVED, WORSENED, SAME, INCOMPLETE = "improved", "worsened", "same", "incomplete"


@dataclass(frozen=True)
class CompareRow:
    example: Example
    output_a: Output | None
    output_b: Output | None
    score_a: float | None
    score_b: float | None
    status: str


@dataclass(frozen=True)
class Comparison:
    run_a: Run
    run_b: Run
    scorer: str
    mean_a: float | None
    mean_b: float | None
    paired: int
    improved: int
    worsened: int
    same: int
    incomplete: int
    rows: list[CompareRow] = field(repr=False)


@dataclass(frozen=True)
class ImportResult:
    added: int
    skipped_empty: int
    skipped_duplicate: int


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


UNSET: Any = _Unset()

Scorer = Callable[[Any, Any, Any, dict], float]

# --- locating golden sets ------------------------------------------------------

SET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def default_folder() -> Path:
    """The folder where names are looked up: ``GABAREETO_DIR``, or the current folder."""
    return Path(os.environ.get("GABAREETO_DIR") or ".").expanduser()


def resolve(target: str | os.PathLike) -> Path:
    """Turn a golden set name or path into the path of its file.

    A path object, or text that ends in ``.db`` or contains a folder separator, is a
    path. Anything else is a name: ``"support-faq"`` means ``support-faq.db`` in
    ``default_folder()``.
    """
    if isinstance(target, os.PathLike):
        return Path(target)
    if not isinstance(target, str) or not target.strip():
        raise GabareetoError(
            "give a golden set name, such as 'support-faq', or a path to a .db file"
        )
    if target.endswith(".db") or "/" in target or "\\" in target:
        return Path(target).expanduser()
    if not SET_NAME.match(target):
        raise GabareetoError(
            f"'{target}' is not a golden set name (letters, digits, '-', '_' or '.') "
            "nor a path ending in .db"
        )
    folder = default_folder()
    if not folder.is_dir():
        raise GabareetoError(f"the folder {folder} (from GABAREETO_DIR) does not exist")
    return folder / f"{target}.db"


# --- built-in scorer ---------------------------------------------------------


def exact_match(input: Any, expected: Any, output: Any, metadata: dict) -> float:
    """1.0 if the output equals the expected value, else 0.0.

    Text is compared after stripping surrounding whitespace; JSON values must be equal.
    """
    if expected is None:
        raise GabareetoError("exact_match needs an expected value")
    if isinstance(expected, str) and isinstance(output, str):
        return float(expected.strip() == output.strip())
    return float(expected == output)


# --- helpers -----------------------------------------------------------------


def _dump(value: Any, field: str) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise GabareetoError(f"{field} must be text or JSON-serializable: {exc}") from None


def _dump_input(value: Any) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise GabareetoError("input must not be empty")
    return _dump(value, "input")


def _dump_expected(value: Any) -> str | None:
    return None if value is None else _dump(value, "expected")


def _dump_dict(value: Any, field: str) -> str:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise GabareetoError(f"{field} must be a dict")
    return _dump(value, field)


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def _example(row: sqlite3.Row) -> Example:
    return Example(
        id=row["id"],
        version=row["version"],
        input=_load(row["input"]),
        expected=_load(row["expected"]),
        metadata=_load(row["metadata"]),
        created_at=row["created_at"],
        deleted_at=row["deleted_at"],
    )


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _name(text: str, what: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise GabareetoError(f"{what} must be a non-empty string")
    return text.strip()


def _score_value(value: Any, scorer: str) -> float:
    if isinstance(value, bool):
        value = float(value)
    if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise GabareetoError(f"scorer '{scorer}' must return a number from 0 to 1, got {value!r}")
    value = float(value)
    if scorer == "human" and value not in (0.0, 0.5, 1.0):
        raise GabareetoError("human scores must be 1 (correct), 0.5 (partial) or 0 (incorrect)")
    return value


def _named_scorers(scorers: Iterable[Scorer]) -> list[tuple[str, Scorer]]:
    named: list[tuple[str, Scorer]] = []
    for scorer in scorers:
        name = getattr(scorer, "__name__", None)
        if not callable(scorer) or not name or name == "<lambda>":
            raise GabareetoError(f"scorers must be named functions (def ...), got {scorer!r}")
        if name == "human":
            raise GabareetoError("'human' is reserved for manual scores")
        if name in {n for n, _ in named}:
            raise GabareetoError(f"two scorers are named '{name}'")
        named.append((name, scorer))
    return named


# --- GoldenSet ---------------------------------------------------------------


class GoldenSet:
    """A golden set stored in one SQLite file. Create it with ``gabareeto.open(path)``."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if self.path.is_file() and self.path.stat().st_size and not db.is_golden_set(self.path):
            raise GabareetoError(f"{self.path} exists and is not a gabareeto golden set")
        self._conn = db.connect(self.path)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> GoldenSet:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"GoldenSet({str(self.path)!r})"

    # --- examples ------------------------------------------------------------

    def add(self, input: Any, expected: Any = None, metadata: dict | None = None) -> Example:
        """Add a new example at version 1."""
        with db.transaction(self._conn):
            return self._insert_new(input, expected, metadata)

    def edit(
        self,
        example_id: int,
        base_version: int,
        *,
        input: Any = UNSET,
        expected: Any = UNSET,
        metadata: Any = UNSET,
    ) -> Example:
        """Save a new version of an example, starting from ``base_version``.

        Fields left out keep their current value. If nothing changes, no version is
        created and the current one is returned. Raises ``VersionConflict`` if
        ``base_version`` is no longer the latest and ``RemovedExample`` if the
        example was removed.
        """
        with db.transaction(self._conn) as c:
            current = self._latest_row(example_id)
            if current["deleted_at"] is not None:
                raise RemovedExample(f"example {example_id} is removed and cannot be edited")
            if current["version"] != base_version:
                raise VersionConflict(
                    f"example {example_id} is at version {current['version']}, "
                    f"not {base_version}; reload it and edit again"
                )
            values = (
                current["input"] if input is UNSET else _dump_input(input),
                current["expected"] if expected is UNSET else _dump_expected(expected),
                current["metadata"] if metadata is UNSET else _dump_dict(metadata, "metadata"),
            )
            if values == (current["input"], current["expected"], current["metadata"]):
                return _example(current)
            c.execute(
                "INSERT INTO example (id, version, input, expected, metadata, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (example_id, current["version"] + 1, *values, db.now()),
            )
            return _example(self._latest_row(example_id))

    def remove(self, example_id: int) -> Example:
        """Mark the latest version of an example as removed."""
        with db.transaction(self._conn) as c:
            current = self._latest_row(example_id)
            if current["deleted_at"] is not None:
                raise RemovedExample(f"example {example_id} is already removed")
            c.execute(
                "UPDATE example SET deleted_at = ? WHERE id = ? AND version = ?",
                (db.now(), example_id, current["version"]),
            )
            return _example(self._latest_row(example_id))

    def get(self, example_id: int, version: int | None = None) -> Example:
        """Return one version of an example; the latest when ``version`` is None."""
        if version is None:
            return _example(self._latest_row(example_id))
        row = self._conn.execute(
            "SELECT * FROM example WHERE id = ? AND version = ?", (example_id, version)
        ).fetchone()
        if row is None:
            raise GabareetoError(f"example {example_id} has no version {version}")
        return _example(row)

    def history(self, example_id: int) -> list[Example]:
        """Return every version of an example, oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM example WHERE id = ? ORDER BY version", (example_id,)
        ).fetchall()
        if not rows:
            raise GabareetoError(f"example {example_id} does not exist")
        return [_example(r) for r in rows]

    def examples(self, search: str | None = None, include_removed: bool = False) -> list[Example]:
        """Return the latest version of each example, by id.

        ``search`` matches text in input, expected or metadata (case-insensitive for
        ASCII letters). Removed examples are left out unless ``include_removed``.
        """
        sql = "SELECT * FROM current_example WHERE 1 = 1"
        params: list[Any] = []
        if not include_removed:
            sql += " AND deleted_at IS NULL"
        if search:
            pattern = _like(search)
            sql += (
                " AND (input LIKE ? ESCAPE '\\' OR expected LIKE ? ESCAPE '\\'"
                " OR metadata LIKE ? ESCAPE '\\')"
            )
            params += [pattern, pattern, pattern]
        sql += " ORDER BY id"
        return [_example(r) for r in self._conn.execute(sql, params)]

    # --- benchmarks ----------------------------------------------------------

    def freeze(self, name: str, example_ids: Iterable[int] | None = None) -> Benchmark:
        """Create an immutable benchmark from the current version of active examples.

        With ``example_ids`` only those examples are frozen; otherwise all active ones.
        """
        name = _name(name, "benchmark name")
        with db.transaction(self._conn) as c:
            if c.execute("SELECT 1 FROM benchmark WHERE name = ?", (name,)).fetchone():
                raise GabareetoError(f"benchmark '{name}' already exists")
            if example_ids is None:
                pairs = c.execute(
                    "SELECT id, version FROM current_example WHERE deleted_at IS NULL"
                ).fetchall()
            else:
                pairs = []
                for example_id in dict.fromkeys(example_ids):
                    row = self._latest_row(example_id)
                    if row["deleted_at"] is not None:
                        raise RemovedExample(f"example {example_id} is removed")
                    pairs.append((row["id"], row["version"]))
            if not pairs:
                raise GabareetoError("a benchmark needs at least one active example")
            bench_id = c.execute(
                "INSERT INTO benchmark (name, created_at) VALUES (?, ?)", (name, db.now())
            ).lastrowid
            c.executemany(
                "INSERT INTO benchmark_item (benchmark_id, example_id, example_version)"
                " VALUES (?, ?, ?)",
                [(bench_id, p[0], p[1]) for p in pairs],
            )
        return self._benchmark_by_id(bench_id)

    def benchmark(self, name: str) -> Benchmark:
        """Return the benchmark with this name."""
        row = self._conn.execute("SELECT id FROM benchmark WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise GabareetoError(f"benchmark '{name}' does not exist")
        return self._benchmark_by_id(row["id"])

    def benchmarks(self) -> list[Benchmark]:
        """Return every benchmark, oldest first."""
        rows = self._conn.execute(self._BENCHMARK_SQL + " ORDER BY b.id").fetchall()
        return [Benchmark(r["id"], r["name"], r["created_at"], r["size"]) for r in rows]

    def benchmark_examples(self, bench: Benchmark | str) -> list[Example]:
        """Return the frozen example versions of a benchmark, by example id."""
        bench = self._bench(bench)
        rows = self._conn.execute(
            "SELECT e.* FROM benchmark_item b"
            " JOIN example e ON e.id = b.example_id AND e.version = b.example_version"
            " WHERE b.benchmark_id = ? ORDER BY e.id",
            (bench.id,),
        ).fetchall()
        return [_example(r) for r in rows]

    # --- runs and scores -----------------------------------------------------

    def run(
        self,
        bench: Benchmark | str,
        model: str,
        fn: Callable[[Any], Any],
        scorers: Iterable[Scorer] = (),
        config: dict | None = None,
    ) -> Run:
        """Run ``fn`` on every example of the benchmark and score each output.

        ``fn(input)`` returns the output. An exception in ``fn`` is stored as the
        example's error and the run moves on; ``resume`` retries only the failures.
        Each scorer is called as ``scorer(input, expected, output, metadata)``.
        """
        bench = self._bench(bench)
        model = _name(model, "model")
        named = _named_scorers(scorers)
        if not callable(fn):
            raise GabareetoError("fn must be callable")
        with db.transaction(self._conn) as c:
            if c.execute(
                "SELECT 1 FROM run WHERE benchmark_id = ? AND model = ?", (bench.id, model)
            ).fetchone():
                raise GabareetoError(
                    f"run '{model}' already exists on benchmark '{bench.name}'; "
                    "use gs.resume(...) to continue it or choose another model name"
                )
            run_id = c.execute(
                "INSERT INTO run (benchmark_id, model, config, created_at) VALUES (?, ?, ?, ?)",
                (bench.id, model, _dump_dict(config, "config"), db.now()),
            ).lastrowid
        return self._execute(run_id, fn, named)

    def resume(
        self, run: Run | int, fn: Callable[[Any], Any], scorers: Iterable[Scorer] = ()
    ) -> Run:
        """Continue a run: call ``fn`` only where there is no successful output yet,
        and compute only the scores that are missing."""
        named = _named_scorers(scorers)
        if not callable(fn):
            raise GabareetoError("fn must be callable")
        return self._execute(self._run(run).id, fn, named)

    def get_run(self, run_id: int) -> Run:
        """Return a run with its current progress."""
        row = self._conn.execute("SELECT * FROM run WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise GabareetoError(f"run {run_id} does not exist")
        return self._run_record(row)

    def runs(self, bench: Benchmark | str | None = None) -> list[Run]:
        """Return every run, or those of one benchmark, oldest first."""
        if bench is None:
            rows = self._conn.execute("SELECT * FROM run ORDER BY id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM run WHERE benchmark_id = ? ORDER BY id", (self._bench(bench).id,)
            ).fetchall()
        return [self._run_record(r) for r in rows]

    def outputs(self, run: Run | int) -> list[Output]:
        """Return the latest output of each example in the run, with the latest score
        of each scorer."""
        return self._outputs(
            "o.id IN (SELECT MAX(id) FROM output WHERE run_id = ? GROUP BY example_id)",
            (self._run(run).id,),
        )

    def score(
        self, output_id: int, value: float, scorer: str = "human", comment: str | None = None
    ) -> Score:
        """Score an output. Scoring again adds a new score; the latest one counts.

        Human scores use the scorer ``human``: 1 correct, 0.5 partial, 0 incorrect.
        """
        scorer = _name(scorer, "scorer")
        value = _score_value(value, scorer)
        found = self._outputs("o.id = ?", (output_id,))
        if not found:
            raise GabareetoError(f"output {output_id} does not exist")
        if found[0].error is not None:
            raise GabareetoError(f"output {output_id} is an error and cannot be scored")
        with db.transaction(self._conn):
            return self._insert_score(output_id, scorer, value, comment)

    def compare(self, run_a: Run | int, run_b: Run | int, scorer: str) -> Comparison:
        """Compare two runs of the same benchmark on one scorer.

        Means use only examples that have a scored output in both runs; the others
        are counted as incomplete.
        """
        a, b = self._run(run_a), self._run(run_b)
        if a.benchmark.id != b.benchmark.id:
            raise BenchmarkMismatch(
                f"run {a.id} is on benchmark '{a.benchmark.name}' and run {b.id} on "
                f"'{b.benchmark.name}'; only runs of the same benchmark can be compared"
            )
        outs_a = {o.example.id: o for o in self.outputs(a)}
        outs_b = {o.example.id: o for o in self.outputs(b)}
        if not any(scorer in o.scores for o in [*outs_a.values(), *outs_b.values()]):
            raise GabareetoError(f"no '{scorer}' scores in run {a.id} or run {b.id}")

        rows: list[CompareRow] = []
        for example in self.benchmark_examples(a.benchmark):
            out_a, out_b = outs_a.get(example.id), outs_b.get(example.id)
            sa = out_a.scores[scorer].value if out_a and scorer in out_a.scores else None
            sb = out_b.scores[scorer].value if out_b and scorer in out_b.scores else None
            if sa is None or sb is None:
                status = INCOMPLETE
            else:
                status = IMPROVED if sb > sa else WORSENED if sb < sa else SAME
            rows.append(CompareRow(example, out_a, out_b, sa, sb, status))

        paired = [r for r in rows if r.status != INCOMPLETE]
        count = {s: sum(r.status == s for r in rows) for s in (IMPROVED, WORSENED, SAME)}
        return Comparison(
            run_a=a,
            run_b=b,
            scorer=scorer,
            mean_a=sum(r.score_a for r in paired) / len(paired) if paired else None,
            mean_b=sum(r.score_b for r in paired) / len(paired) if paired else None,
            paired=len(paired),
            improved=count[IMPROVED],
            worsened=count[WORSENED],
            same=count[SAME],
            incomplete=len(rows) - len(paired),
            rows=rows,
        )

    # --- CSV -----------------------------------------------------------------

    def import_csv(self, path: str | Path) -> ImportResult:
        """Add one example per CSV row; see ``gabareeto.csvio`` for the format.

        Empty inputs and inputs equal to an active example (or to an earlier row) are
        skipped and counted.
        """
        from . import csvio

        rows = csvio.read_examples(path)
        added = empty = duplicate = 0
        with db.transaction(self._conn) as c:
            seen = {
                r[0]
                for r in c.execute("SELECT input FROM current_example WHERE deleted_at IS NULL")
            }
            for input, expected, metadata in rows:
                if not input:
                    empty += 1
                    continue
                key = _dump_input(input)
                if key in seen:
                    duplicate += 1
                    continue
                seen.add(key)
                self._insert_new(input, expected, metadata)
                added += 1
        return ImportResult(added, empty, duplicate)

    def export_csv(self, path: str | Path) -> int:
        """Write the active examples to a CSV file and return how many were written."""
        from . import csvio

        examples = self.examples()
        csvio.write_examples(path, examples)
        return len(examples)

    # --- internals -----------------------------------------------------------

    _BENCHMARK_SQL = (
        "SELECT b.*, (SELECT COUNT(*) FROM benchmark_item WHERE benchmark_id = b.id) AS size"
        " FROM benchmark b"
    )

    def _insert_new(self, input: Any, expected: Any, metadata: Any) -> Example:
        """Insert version 1 of a new example. Must run inside a transaction."""
        values = (_dump_input(input), _dump_expected(expected), _dump_dict(metadata, "metadata"))
        new_id = self._conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM example").fetchone()[0]
        self._conn.execute(
            "INSERT INTO example (id, version, input, expected, metadata, created_at)"
            " VALUES (?, 1, ?, ?, ?, ?)",
            (new_id, *values, db.now()),
        )
        return _example(self._latest_row(new_id))

    def _latest_row(self, example_id: int) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM current_example WHERE id = ?", (example_id,)
        ).fetchone()
        if row is None:
            raise GabareetoError(f"example {example_id} does not exist")
        return row

    def _benchmark_by_id(self, bench_id: int) -> Benchmark:
        row = self._conn.execute(self._BENCHMARK_SQL + " WHERE b.id = ?", (bench_id,)).fetchone()
        if row is None:
            raise GabareetoError(f"benchmark {bench_id} does not exist")
        return Benchmark(row["id"], row["name"], row["created_at"], row["size"])

    def _bench(self, bench: Benchmark | str) -> Benchmark:
        if isinstance(bench, Benchmark):
            return self._benchmark_by_id(bench.id)
        return self.benchmark(bench)

    def _run(self, run: Run | int) -> Run:
        return self.get_run(run.id if isinstance(run, Run) else run)

    def _run_record(self, row: sqlite3.Row) -> Run:
        bench = self._benchmark_by_id(row["benchmark_id"])
        latest = self._conn.execute(
            "SELECT error IS NULL AS ok FROM output WHERE id IN"
            " (SELECT MAX(id) FROM output WHERE run_id = ? GROUP BY example_id)",
            (row["id"],),
        ).fetchall()
        done = sum(r["ok"] for r in latest)
        errors = len(latest) - done
        return Run(
            id=row["id"],
            benchmark=bench,
            model=row["model"],
            config=_load(row["config"]),
            created_at=row["created_at"],
            done=done,
            errors=errors,
            pending=bench.size - done - errors,
        )

    def _outputs(self, where: str, params: tuple) -> list[Output]:
        rows = self._conn.execute(
            "SELECT o.*, e.input, e.expected, e.metadata,"
            " e.created_at AS example_created_at, e.deleted_at"
            " FROM output o"
            " JOIN example e ON e.id = o.example_id AND e.version = o.example_version"
            f" WHERE {where} ORDER BY o.example_id, o.id",
            params,
        ).fetchall()
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        scores: dict[int, dict[str, Score]] = {i: {} for i in ids}
        marks = ",".join("?" * len(ids))
        for s in self._conn.execute(
            f"SELECT * FROM score WHERE output_id IN ({marks}) ORDER BY id", ids
        ):
            scores[s["output_id"]][s["scorer"]] = Score(
                s["scorer"], s["value"], s["comment"], s["created_at"]
            )
        return [
            Output(
                id=r["id"],
                run_id=r["run_id"],
                example=Example(
                    id=r["example_id"],
                    version=r["example_version"],
                    input=_load(r["input"]),
                    expected=_load(r["expected"]),
                    metadata=_load(r["metadata"]),
                    created_at=r["example_created_at"],
                    deleted_at=r["deleted_at"],
                ),
                response=_load(r["response"]),
                error=r["error"],
                created_at=r["created_at"],
                scores=scores[r["id"]],
            )
            for r in rows
        ]

    def _add_output(
        self,
        run_id: int,
        example_id: int,
        example_version: int,
        response: str | None,
        error: str | None,
    ) -> Output:
        """Store an output (``response`` already as JSON text, or an ``error``)."""
        with db.transaction(self._conn) as c:
            if not c.execute(
                "SELECT 1 FROM run r JOIN benchmark_item b ON b.benchmark_id = r.benchmark_id"
                " WHERE r.id = ? AND b.example_id = ? AND b.example_version = ?",
                (run_id, example_id, example_version),
            ).fetchone():
                raise NotInBenchmark(
                    f"example {example_id} v{example_version} is not in the benchmark of run "
                    f"{run_id}"
                )
            output_id = c.execute(
                "INSERT INTO output (run_id, example_id, example_version, response, error,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, example_id, example_version, response, error, db.now()),
            ).lastrowid
        return self._outputs("o.id = ?", (output_id,))[0]

    def _insert_score(
        self, output_id: int, scorer: str, value: float, comment: str | None
    ) -> Score:
        created = db.now()
        self._conn.execute(
            "INSERT INTO score (output_id, scorer, value, comment, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (output_id, scorer, value, comment, created),
        )
        return Score(scorer, value, comment, created)

    def _execute(self, run_id: int, fn: Callable[[Any], Any], named: list) -> Run:
        run = self.get_run(run_id)
        latest = {o.example.id: o for o in self.outputs(run)}
        failures: list[str] = []
        for example in self.benchmark_examples(run.benchmark):
            out = latest.get(example.id)
            if out is None or out.error is not None:
                try:
                    response, error = _dump(fn(example.input), "output"), None
                except Exception as exc:
                    response, error = None, f"{type(exc).__name__}: {exc}"
                out = self._add_output(run.id, example.id, example.version, response, error)
            if out.error is not None:
                continue
            for name, scorer in named:
                if name in out.scores:
                    continue
                try:
                    value = _score_value(
                        scorer(example.input, example.expected, out.response, example.metadata),
                        name,
                    )
                except Exception as exc:
                    failures.append(f"example {example.id}, {name}: {type(exc).__name__}: {exc}")
                    continue
                with db.transaction(self._conn):
                    self._insert_score(out.id, name, value, None)
        if failures:
            warnings.warn(
                f"{len(failures)} score(s) could not be computed and were not stored; "
                f"gs.resume(...) retries them. First: {failures[0]}",
                stacklevel=3,
            )
        return self.get_run(run.id)
