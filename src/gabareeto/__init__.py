"""gabareeto: a versioned golden set for comparing models on exactly the same examples."""

from __future__ import annotations

from pathlib import Path

from .core import (
    Benchmark,
    BenchmarkMismatch,
    CompareRow,
    Comparison,
    Example,
    GabareetoError,
    GoldenSet,
    ImportResult,
    NotInBenchmark,
    Output,
    RemovedExample,
    Run,
    Score,
    VersionConflict,
    exact_match,
    resolve,
)
from .db import is_golden_set

__version__ = "0.1.0"

__all__ = [
    "Benchmark",
    "BenchmarkMismatch",
    "CompareRow",
    "Comparison",
    "Example",
    "GabareetoError",
    "GoldenSet",
    "ImportResult",
    "NotInBenchmark",
    "Output",
    "RemovedExample",
    "Run",
    "Score",
    "VersionConflict",
    "__version__",
    "exact_match",
    "is_golden_set",
    "open",
]


def open(target: str | Path) -> GoldenSet:
    """Open a golden set by name or by path, creating its file if it does not exist.

    ``gabareeto.open("support-faq")`` opens ``support-faq.db`` in the folder named by
    the ``GABAREETO_DIR`` environment variable, or in the current folder.
    ``gabareeto.open("evals/support-faq.db")`` opens that file.
    """
    return GoldenSet(resolve(target))
