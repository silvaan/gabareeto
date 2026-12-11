import subprocess
import sys
from pathlib import Path

EXAMPLES = Path(__file__).parent.parent / "examples"


def run_example(name: str, db: Path) -> str:
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / name), str(db)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_ticket_routing_example(tmp_path):
    out = run_example("ticket_routing.py", tmp_path / "t.db")
    assert "keywords-v1: 0.83   keywords-v2: 0.92" in out
    assert "improved 2, worsened 1, same 9" in out
    assert "benchmark v1 still uses v1" in out


def test_invoice_extraction_example(tmp_path):
    out = run_example("invoice_extraction.py", tmp_path / "i.db")
    assert "regex-v1: 4 done, 2 errors" in out
    assert "resumed: 6 done, 0 errors, fn called 2 times" in out
    assert "regex-v1: 0.83   regex-v2: 1.00" in out


def test_examples_refuse_to_overwrite(tmp_path):
    db = tmp_path / "t.db"
    db.write_bytes(b"")
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / "ticket_routing.py"), str(db)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1 and "already exists" in result.stderr
