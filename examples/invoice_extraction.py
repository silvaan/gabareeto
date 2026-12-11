"""Invoice extraction: score structured JSON output field by field, and resume a run
that failed halfway.

    python examples/invoice_extraction.py            # writes invoice-extraction.db here
    python examples/invoice_extraction.py other.db
    gabareeto ui invoice-extraction.db

The extractors are regular expressions so that the example runs anywhere. In practice
``fn`` would ask an LLM for JSON; the golden set, the scorer and the comparison stay
the same.
"""

import re
import sys
from pathlib import Path

import gabareeto

INVOICES = [
    (
        "ACME Corp\nInvoice INV-001\nDate: 2026-03-02\nTotal: USD 1,250.00",
        {"vendor": "ACME Corp", "date": "2026-03-02", "currency": "USD", "total": 1250.0},
        "en",
    ),
    (
        "Blue Harbor Ltd — invoice 7781\nIssued 2026-02-14\nAmount due: EUR 980.50",
        {"vendor": "Blue Harbor Ltd", "date": "2026-02-14", "currency": "EUR", "total": 980.5},
        "en",
    ),
    (
        "Papelaria Central\nNota 3310\nData: 05/01/2026\nTotal: BRL 1.234,56",
        {"vendor": "Papelaria Central", "date": "2026-01-05", "currency": "BRL", "total": 1234.56},
        "pt",
    ),
    (
        "Northwind Traders\nInvoice #A-19\nDate: 2026-04-30\nTotal due: GBP 74.99",
        {"vendor": "Northwind Traders", "date": "2026-04-30", "currency": "GBP", "total": 74.99},
        "en",
    ),
    (
        "Café Aurora\nFatura 88\nData: 28/02/2026\nTotal: EUR 312,40",
        {"vendor": "Café Aurora", "date": "2026-02-28", "currency": "EUR", "total": 312.4},
        "pt",
    ),
    (
        "Kite & Co.\nINVOICE 2026-117\nDate: 2026-05-11\nBalance: USD 18,400.00",
        {"vendor": "Kite & Co.", "date": "2026-05-11", "currency": "USD", "total": 18400.0},
        "en",
    ),
]

AMOUNT = re.compile(r"\b(USD|EUR|GBP|BRL)\s+([\d.,]+)")


def extract_v1(text: str) -> dict:
    vendor = text.splitlines()[0].split(" — ")[0].strip()
    date = re.search(r"\d{4}-\d{2}-\d{2}", text)
    amount = AMOUNT.search(text)
    return {
        "vendor": vendor,
        "date": date.group(0) if date else None,
        "currency": amount.group(1) if amount else None,
        "total": float(amount.group(2).replace(",", "")) if amount else None,
    }


def extract_v2(text: str) -> dict:
    """Also reads day/month/year dates and comma decimals (1.234,56)."""
    result = extract_v1(text)
    if result["date"] is None:
        day_first = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", text)
        if day_first:
            day, month, year = day_first.groups()
            result["date"] = f"{year}-{month}-{day}"
    amount = AMOUNT.search(text)
    if amount and re.search(r",\d{2}$", amount.group(2)):
        result["total"] = float(amount.group(2).replace(".", "").replace(",", "."))
    return result


def field_accuracy(input, expected, output, metadata) -> float:
    """Share of expected fields that the output got exactly right."""
    return sum(output.get(key) == value for key, value in expected.items()) / len(expected)


def flaky(fn, fail_on: set[str]):
    """Wrap fn so that the first call for some inputs times out, like a busy API."""
    calls = []

    def call(text: str) -> dict:
        calls.append(text)
        vendor = text.splitlines()[0]
        if vendor in fail_on:
            fail_on.discard(vendor)
            raise TimeoutError("the service did not answer in 30 s")
        return fn(text)

    call.calls = calls
    return call


def main(path: str) -> None:
    if Path(path).exists():
        sys.exit(f"{path} already exists: delete it or pass another path")

    with gabareeto.open(path) as gs:
        for text, fields, language in INVOICES:
            gs.add(text, fields, metadata={"language": language})
        bench = gs.freeze("v1")

        fn = flaky(extract_v1, fail_on={"Northwind Traders", "Kite & Co."})
        run = gs.run(bench, model="regex-v1", fn=fn, scorers=[field_accuracy])
        print(f"{run.model}: {run.done} done, {run.errors} errors")
        for out in gs.outputs(run):
            if out.error:
                print(f"  example {out.example.id}: {out.error}")

        fn.calls.clear()
        run = gs.resume(run, fn=fn, scorers=[field_accuracy])
        print(f"resumed: {run.done} done, {run.errors} errors, fn called {len(fn.calls)} times")

        run_b = gs.run(bench, model="regex-v2", fn=extract_v2, scorers=[field_accuracy])
        cmp = gs.compare(run, run_b, scorer="field_accuracy")
        print(f"{cmp.run_a.model}: {cmp.mean_a:.2f}   {cmp.run_b.model}: {cmp.mean_b:.2f}")
        print(f"improved {cmp.improved}, worsened {cmp.worsened}, same {cmp.same}")
        for row in cmp.rows:
            if row.status == "improved":
                lang = row.example.metadata["language"]
                print(f"  example {row.example.id} ({lang}): {row.score_a} -> {row.score_b}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "invoice-extraction.db")
