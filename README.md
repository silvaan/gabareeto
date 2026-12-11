# gabareeto

**A versioned golden set for comparing models on exactly the same examples.**
One SQLite file, no server, no infrastructure. [Leia em português](https://github.com/silvaan/gabareeto/blob/main/README.pt-BR.md).

You keep your examples (input + expected answer) in a golden set. When you want to
measure something, you **freeze** the examples into a benchmark. Every model, prompt or
agent version you **run** on that benchmark sees the very same example versions, so
when you **compare** two runs the difference comes from the model, not from the data.

```python
import gabareeto

gs = gabareeto.open("evals.db")
gs.add("What is the capital of France?", "Paris")
gs.add("2 + 2 = ?", "4")
bench = gs.freeze("v1")

run_a = gs.run(bench, model="small", fn=small_model, scorers=[gabareeto.exact_match])
run_b = gs.run(bench, model="large", fn=large_model, scorers=[gabareeto.exact_match])

cmp = gs.compare(run_a, run_b, scorer="exact_match")
print(cmp.mean_a, cmp.mean_b, cmp.improved, cmp.worsened)
```

It works for anything that maps an input to an output: RAG, classification,
extraction, agents.

- **Nothing is ever overwritten.** Editing an example creates a new version, removing
  marks it as removed, and benchmarks keep pointing at the versions they froze.
- **Errors don't stop a run.** A failed example is recorded, and `resume` retries only
  the failures.
- **The core uses only the Python standard library.** The web interface is an optional
  extra that only calls the public API.

## Install

```bash
pip install gabareeto           # library and command line
pip install "gabareeto[web]"    # plus the local web interface
```

Python 3.10 or newer.

## Concepts

| Term | Meaning |
|---|---|
| **Golden set** | One `.db` file holding examples, benchmarks, runs and scores. |
| **Example** | An `input`, an `expected` answer and free `metadata`. Each edit adds a version. |
| **Benchmark** | A named, immutable set of (example, version) pairs, made with `freeze`. |
| **Run** | One model on one benchmark: a name (`model`), a free JSON `config` and a date. |
| **Output** | What the model returned for one example, or the error it raised. |
| **Score** | A value from 0 to 1 given by a scorer, with an optional comment. |

Inputs, expected answers, outputs and metadata can be any JSON value: text, numbers,
lists or objects.

## Usage

### Examples

```python
gs = gabareeto.open("evals.db")

ex = gs.add("Is the store open on Sundays?", "Yes, from 10am to 4pm.",
            metadata={"topic": "hours"})
ex = gs.edit(ex.id, ex.version, expected="Yes, from 10am to 6pm.")   # version 2
gs.history(ex.id)        # [version 1, version 2]
gs.remove(ex.id)         # kept in history, left out of new benchmarks
gs.examples(search="store")
```

`edit` takes the version you based your change on and refuses it with
`VersionConflict` if a newer version was saved in the meantime. Saving without any
change creates no version. A removed example cannot be edited.

### Benchmarks

```python
bench = gs.freeze("v1")                     # all active examples, at their current version
smoke = gs.freeze("smoke", example_ids=[1, 2, 3])
gs.benchmarks()
gs.benchmark_examples("v1")                 # the frozen versions, even after later edits
```

### Runs

```python
def my_model(input):
    return call_my_model(input)             # any function: input in, output out

run = gs.run("v1", model="small-prompt-2", fn=my_model,
             scorers=[gabareeto.exact_match], config={"temperature": 0})
print(run.done, run.errors, run.pending)
```

`fn` is called once per example. If it raises, the error is stored and the run moves
on. Continue the run later with the same `fn`; only examples without a successful output
are called again:

```python
run = gs.resume(run, fn=my_model, scorers=[gabareeto.exact_match])
```

Runs execute one example at a time. A retry adds a new output; the latest one counts.

### Scorers

A scorer is a named function `(input, expected, output, metadata) -> float` between
0 and 1. Its function name is the scorer name. The only built-in scorer is
`exact_match`: it compares JSON values and ignores surrounding spaces in text.

```python
def field_accuracy(input, expected, output, metadata):
    return sum(output.get(k) == v for k, v in expected.items()) / len(expected)

def cites_source(input, expected, output, metadata):
    return float(metadata["source"] in output)
```

An **LLM judge** is just a scorer that calls a model. gabareeto does not ship one, so
you keep full control of the prompt and the provider:

```python
def judge(input, expected, output, metadata):
    verdict = call_llm(
        f"Question: {input}\nReference answer: {expected}\nAnswer: {output}\n"
        "Does the answer agree with the reference? Reply with exactly YES or NO."
    )
    return 1.0 if verdict.strip().upper().startswith("YES") else 0.0
```

If a scorer raises, the output is kept unscored, a warning is shown, and `resume`
computes the missing scores later.

**Human scores** use the scorer name `human` with 1 (correct), 0.5 (partial) or
0 (incorrect). Give them from the web interface's blind review, or from code:

```python
for out in gs.outputs(run):
    gs.score(out.id, 1, comment="checked by Ana")
```

Scoring again adds a new score; the latest one per scorer counts.

### Compare

```python
cmp = gs.compare(run_a, run_b, scorer="exact_match")
cmp.mean_a, cmp.mean_b              # means over the examples scored in both runs
cmp.improved, cmp.worsened, cmp.same
cmp.incomplete                      # examples missing a score in either run
for row in cmp.rows:                # side by side, in benchmark order
    print(row.example.input, row.score_a, row.score_b, row.status)
```

Both runs must be on the same benchmark (`BenchmarkMismatch` otherwise), and one scorer
is compared at a time.

## Connecting models and agents

There are no provider integrations: anything you can call from Python is a model.

```python
# An LLM through your provider's SDK (adapt the call to your client)
def answer(question):
    return llm_client.complete(question)

# An agent served over HTTP, with the standard library only
import json, urllib.request

def agent(message):
    request = urllib.request.Request(
        "http://localhost:8080/chat",
        data=json.dumps({"message": message}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response)["answer"]

# An agent with conversation memory: a fresh thread for every example
import uuid

def agent_fresh(message):
    return my_agent.invoke(message, thread_id=str(uuid.uuid4()))
```

Put the model name, prompt version and settings in `config` so that each run records
how it was produced.

## Where golden sets live

`gabareeto.open("support-faq")` opens `support-faq.db` in the folder named by the
`GABAREETO_DIR` environment variable, or in the current folder. A path ending in `.db`
or containing a `/` is used as given. The file is created if it does not exist.

```bash
export GABAREETO_DIR=~/evals
```

## Command line

```bash
gabareeto import support-faq data.csv      # add examples from a CSV file
gabareeto export support-faq out.csv       # write the active examples to CSV
gabareeto ui                               # web interface for every set in GABAREETO_DIR
gabareeto ui support-faq --port 8001       # open one set (created if missing)
```

**CSV format:** an `input` column, an optional `expected` column, and any other column
becomes metadata. Comma or semicolon separated, UTF-8 with or without BOM. Empty rows
and inputs that already exist among the active examples are skipped and counted.

## Web interface

`pip install "gabareeto[web]"`, then `gabareeto ui`. It runs on `127.0.0.1`, without
login, and needs no build step or CDN.

- **Home:** every golden set in the folder, and a form to create one (optionally from a CSV).
- **Overview:** the next step for this set, from adding examples to comparing runs.
- **Examples:** add, edit, remove, search, import CSV, and each example's history with diffs.
- **Benchmarks:** freeze examples and see what changed since each benchmark.
- **Runs:** progress and errors, refreshed while a script is running.
- **Review:** blind human review: the model is hidden and examples come in random order.
  Keys `1` correct, `2` partial, `3` incorrect, `S` skip.
- **Compare:** a one-sentence summary, filters (worse, better, tied, incomplete) and CSV export.

Runs are started from code, not from the interface. You can keep the interface open
while a script writes to the same file: SQLite runs in WAL mode.

## Runnable examples

Both run without an API key:

```bash
python examples/ticket_routing.py        # classification: two classifiers, one regression found
python examples/invoice_extraction.py    # JSON extraction: per-field scorer, resume after failures
gabareeto ui .                           # then look at the results
```

## Guarantees

The database enforces these rules itself, with SQLite triggers, so they hold for any
client:

- no row is ever deleted, and the only update allowed is marking the latest version of
  an example as removed;
- each new version of an example is the previous one plus one;
- an output can only be stored for an example that is in the run's benchmark;
- a benchmark's examples never change.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## License

MIT
