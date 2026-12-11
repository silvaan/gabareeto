"""Ticket routing: compare two classifiers on exactly the same frozen examples.

    python examples/ticket_routing.py            # writes ticket-routing.db here
    python examples/ticket_routing.py other.db
    gabareeto ui ticket-routing.db               # look at it in the browser

The two "models" are keyword rules so that the example runs anywhere without an
API key. Replace them with any function that takes the input and returns the label:
an LLM call, an HTTP request to your service, a scikit-learn pipeline.
"""

import sys
from pathlib import Path

import gabareeto

TICKETS = [
    ("I was charged twice for my subscription this month", "billing"),
    ("The app crashes when I open the settings page", "bug"),
    ("How do I export my data to CSV?", "how-to"),
    ("Please refund the last invoice, I cancelled in March", "billing"),
    ("Error 500 when saving a draft", "bug"),
    ("Can I change the email on my account?", "account"),
    ("I forgot my password and the reset link expired", "account"),
    ("Where can I find the API documentation?", "how-to"),
    ("My card was declined but the payment shows as pending", "billing"),
    ("Buttons overlap on mobile after the last update", "bug"),
    ("How do I invite a teammate to my workspace?", "how-to"),
    ("Please delete my account and all my data", "account"),
]


def classify(text: str, rules: dict[str, list[str]]) -> str:
    text = text.lower()
    for label, words in rules.items():
        if any(word in text for word in words):
            return label
    return "how-to"


RULES_V1 = {
    "billing": ["charge", "refund", "invoice"],
    "bug": ["crash", "error"],
    "account": ["password", "account"],
}

RULES_V2 = {
    "billing": ["charge", "refund", "invoice", "payment", "card", "invite"],
    "bug": ["crash", "error", "overlap", "broken"],
    "account": ["password", "account"],
}


def main(path: str) -> None:
    if Path(path).exists():
        sys.exit(f"{path} already exists: delete it or pass another path")

    with gabareeto.open(path) as gs:
        for text, label in TICKETS:
            gs.add(text, label, metadata={"source": "support inbox"})
        bench = gs.freeze("v1")
        print(f"benchmark {bench.name}: {bench.size} examples")

        run_a = gs.run(
            bench,
            model="keywords-v1",
            fn=lambda text: classify(text, RULES_V1),
            scorers=[gabareeto.exact_match],
            config={"rules": RULES_V1},
        )
        run_b = gs.run(
            bench,
            model="keywords-v2",
            fn=lambda text: classify(text, RULES_V2),
            scorers=[gabareeto.exact_match],
            config={"rules": RULES_V2},
        )

        cmp = gs.compare(run_a, run_b, scorer="exact_match")
        print(f"{cmp.run_a.model}: {cmp.mean_a:.2f}   {cmp.run_b.model}: {cmp.mean_b:.2f}")
        print(f"improved {cmp.improved}, worsened {cmp.worsened}, same {cmp.same}")
        for row in cmp.rows:
            if row.status != "same":
                print(
                    f"  {row.status:<9} {row.example.input!r}: expected {row.example.expected}, "
                    f"{row.output_a.response} -> {row.output_b.response}"
                )

        # Fixing the golden set later creates version 2 of the example;
        # the frozen benchmark keeps comparing runs on version 1.
        first = gs.examples()[0]
        gs.edit(first.id, first.version, metadata={"source": "support inbox", "checked": True})
        print(f"example {first.id} is now v{gs.get(first.id).version}; benchmark v1 still uses v1")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "ticket-routing.db")
