"""CSV import and export.

Format: an ``input`` column, an optional ``expected`` column, and any other column
becomes a metadata key. Comma or semicolon separators and UTF-8 with or without BOM
are accepted. Cells are read as text, with surrounding whitespace removed; an empty
``expected`` means no expected value and empty metadata cells are left out.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .core import Comparison, Example, GabareetoError


def _delimiter(header: str) -> str:
    return ";" if header.count(";") > header.count(",") else ","


def read_examples(path: str | Path) -> list[tuple[str, str | None, dict]]:
    """Return (input, expected, metadata) for each row; blank rows have an empty input."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise GabareetoError("the file is not UTF-8 text") from None
    return parse_examples(text)


def parse_examples(text: str) -> list[tuple[str, str | None, dict]]:
    """Parse CSV text; see the module docstring for the format."""
    text = text.removeprefix("﻿")
    lines = text.splitlines()
    if not lines:
        raise GabareetoError("the CSV file is empty")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(lines[0]))
    header = [h.strip() for h in next(reader)]
    if "input" not in header:
        raise GabareetoError(f"the CSV needs an 'input' column; found {header}")
    if len(set(header)) != len(header):
        raise GabareetoError(f"the CSV has repeated column names: {header}")

    rows = []
    for cells in reader:
        record = {h: (cells[i].strip() if i < len(cells) else "") for i, h in enumerate(header)}
        input = record.pop("input")
        expected = record.pop("expected", "") or None
        metadata = {k: v for k, v in record.items() if k and v}
        rows.append((input, expected, metadata))
    return rows


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def write_examples(path: str | Path, examples: Iterable[Example]) -> None:
    """Write examples as ``input``, ``expected`` and one column per metadata key."""
    examples = list(examples)
    keys = sorted({k for e in examples for k in e.metadata} - {"input", "expected"})
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["input", "expected", *keys])
        for e in examples:
            writer.writerow(
                [_cell(e.input), _cell(e.expected), *(_cell(e.metadata.get(k)) for k in keys)]
            )


def comparison_csv(comparison: Comparison, status: str | None = None) -> str:
    """Return a comparison as CSV text, optionally only the rows with one status."""
    out = io.StringIO()
    writer = csv.writer(out)
    a, b = comparison.run_a.model, comparison.run_b.model
    writer.writerow(
        [
            "example_id",
            "version",
            "input",
            "expected",
            f"output_a ({a})",
            f"output_b ({b})",
            f"score_a ({comparison.scorer})",
            f"score_b ({comparison.scorer})",
            "status",
        ]
    )
    for row in comparison.rows:
        if status and row.status != status:
            continue

        def shown(output):
            if output is None:
                return ""
            return f"ERROR: {output.error}" if output.error else _cell(output.response)

        writer.writerow(
            [
                row.example.id,
                row.example.version,
                _cell(row.example.input),
                _cell(row.example.expected),
                shown(row.output_a),
                shown(row.output_b),
                "" if row.score_a is None else row.score_a,
                "" if row.score_b is None else row.score_b,
                row.status,
            ]
        )
    return out.getvalue()
