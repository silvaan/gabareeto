"""SQLite storage: schema, integrity triggers, connection and transaction helpers.

The database enforces the append-only rules itself, so a script that writes with
raw SQL cannot break them either:

- No row is ever deleted.
- No row is ever updated, except marking the latest version of an example as removed.
- A new example version must be the next number and its example must not be removed.
- An output must belong to a (example, version) pair of its run's benchmark.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS example (
    id          INTEGER NOT NULL,
    version     INTEGER NOT NULL CHECK (version >= 1),
    input       TEXT    NOT NULL,
    expected    TEXT,
    metadata    TEXT    NOT NULL DEFAULT '{}',
    created_at  TEXT    NOT NULL,
    deleted_at  TEXT,
    PRIMARY KEY (id, version)
);

CREATE VIEW IF NOT EXISTS current_example AS
    SELECT e.* FROM example e
    WHERE e.version = (SELECT MAX(version) FROM example WHERE id = e.id);

CREATE TABLE IF NOT EXISTS benchmark (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS benchmark_item (
    benchmark_id    INTEGER NOT NULL REFERENCES benchmark (id),
    example_id      INTEGER NOT NULL,
    example_version INTEGER NOT NULL,
    PRIMARY KEY (benchmark_id, example_id),
    FOREIGN KEY (example_id, example_version) REFERENCES example (id, version)
);

CREATE TABLE IF NOT EXISTS run (
    id           INTEGER PRIMARY KEY,
    benchmark_id INTEGER NOT NULL REFERENCES benchmark (id),
    model        TEXT NOT NULL,
    config       TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL,
    UNIQUE (benchmark_id, model)
);

CREATE TABLE IF NOT EXISTS output (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES run (id),
    example_id      INTEGER NOT NULL,
    example_version INTEGER NOT NULL,
    response        TEXT,
    error           TEXT,
    created_at      TEXT NOT NULL,
    CHECK ((response IS NULL) <> (error IS NULL))
);
CREATE INDEX IF NOT EXISTS output_pair ON output (run_id, example_id);

CREATE TABLE IF NOT EXISTS score (
    id          INTEGER PRIMARY KEY,
    output_id   INTEGER NOT NULL REFERENCES output (id),
    scorer      TEXT NOT NULL,
    value       REAL NOT NULL CHECK (value BETWEEN 0 AND 1),
    comment     TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS score_output ON score (output_id, scorer);

CREATE TRIGGER IF NOT EXISTS example_insert_rules BEFORE INSERT ON example
WHEN NEW.deleted_at IS NOT NULL
  OR NEW.version <> COALESCE((SELECT MAX(version) FROM example WHERE id = NEW.id), 0) + 1
  OR EXISTS (SELECT 1 FROM example WHERE id = NEW.id AND deleted_at IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'gabareeto: a new version must be the next one of an active example');
END;

CREATE TRIGGER IF NOT EXISTS example_update_rules BEFORE UPDATE ON example
WHEN OLD.deleted_at IS NOT NULL
  OR NEW.deleted_at IS NULL
  OR NEW.id IS NOT OLD.id
  OR NEW.version IS NOT OLD.version
  OR NEW.input IS NOT OLD.input
  OR NEW.expected IS NOT OLD.expected
  OR NEW.metadata IS NOT OLD.metadata
  OR NEW.created_at IS NOT OLD.created_at
  OR OLD.version < (SELECT MAX(version) FROM example WHERE id = OLD.id)
BEGIN
    SELECT RAISE(ABORT, 'gabareeto: only removing the latest version of an example is allowed');
END;

CREATE TRIGGER IF NOT EXISTS output_in_benchmark BEFORE INSERT ON output
WHEN NOT EXISTS (
    SELECT 1 FROM run r
    JOIN benchmark_item b ON b.benchmark_id = r.benchmark_id
    WHERE r.id = NEW.run_id
      AND b.example_id = NEW.example_id
      AND b.example_version = NEW.example_version
)
BEGIN
    SELECT RAISE(ABORT, 'gabareeto: the example is not in the run''s benchmark');
END;
"""

_TABLES = ("example", "benchmark", "benchmark_item", "run", "output", "score")
_APPEND_ONLY = ("benchmark", "benchmark_item", "run", "output", "score")

for _table in _TABLES:
    SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS {_table}_no_delete BEFORE DELETE ON {_table}
BEGIN
    SELECT RAISE(ABORT, 'gabareeto: rows are never deleted');
END;
"""
for _table in _APPEND_ONLY:
    SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS {_table}_no_update BEFORE UPDATE ON {_table}
BEGIN
    SELECT RAISE(ABORT, 'gabareeto: rows are never updated');
END;
"""


def now() -> str:
    """Current time as ISO 8601 in UTC."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect(path: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) a gabareeto database in WAL mode."""
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        conn.close()
        raise RuntimeError(
            f"{path} uses schema version {version}; this gabareeto supports up to "
            f"{SCHEMA_VERSION}. Upgrade gabareeto."
        )
    if version < SCHEMA_VERSION:
        conn.executescript(
            f"BEGIN IMMEDIATE;\n{SCHEMA}\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
        )
    return conn


def is_golden_set(path: str | Path) -> bool:
    """True if ``path`` is an existing gabareeto database. Never creates or changes it."""
    path = Path(path)
    try:
        with path.open("rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                return False
        conn = sqlite3.connect(str(path), timeout=5)
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'example'"
            ).fetchone()
        finally:
            conn.close()
    except (OSError, sqlite3.DatabaseError):
        return False
    return version >= 1 and table is not None


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a write transaction, taking the write lock up front."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
