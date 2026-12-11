"""Web interface for a folder of golden sets. It only calls gabareeto's public API.

``gabareeto ui folder/`` serves every golden set (``*.db``) in the folder;
``gabareeto ui faq.db`` serves the folder that contains it. Each golden set stays
one file. The server listens on 127.0.0.1 only and has no login.
"""

from __future__ import annotations

import difflib
import json
import os
import random
import re
import shlex
import tempfile
from collections import Counter
from pathlib import Path, PurePath
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup, escape

import gabareeto
from gabareeto import Benchmark, Comparison, GabareetoError, GoldenSet, Output, Run, csvio

HERE = Path(__file__).parent
STATUSES = ("worsened", "improved", "same", "incomplete")
SET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


# --- display helpers -------------------------------------------------------------


def as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def render_value(value: Any, limit: int = 280) -> Markup:
    """Show text as text and JSON pretty-printed; long values start collapsed."""
    if value is None:
        return Markup('<span class="muted">—</span>')
    text = as_text(value)
    kind = "text" if isinstance(value, str) else "json"
    body = Markup('<div class="val {}">{}</div>').format(kind, text)
    if len(text) <= limit and text.count("\n") < 8:
        return body
    preview = " ".join(text[:160].split()) + "…"
    return Markup('<details class="long"><summary>{}</summary>{}</details>').format(preview, body)


def render_metadata(metadata: dict) -> Markup:
    if not metadata:
        return Markup('<span class="muted">—</span>')
    chips = Markup("").join(
        Markup('<span class="chip"><b>{}</b> {}</span>').format(
            k, v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        )
        for k, v in metadata.items()
    )
    return Markup('<div class="chips">{}</div>').format(chips)


def render_diff(old: Any, new: Any) -> Markup:
    """Word-level difference between two values, with removals and insertions marked."""
    a, b = re.split(r"(\s+)", as_text(old)), re.split(r"(\s+)", as_text(new))
    parts = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            parts.append(escape("".join(a[i1:i2])))
        if op in ("delete", "replace"):
            parts.append(Markup("<del>{}</del>").format("".join(a[i1:i2])))
        if op in ("insert", "replace"):
            parts.append(Markup("<ins>{}</ins>").format("".join(b[j1:j2])))
    return Markup('<div class="val diff">{}</div>').format(Markup("").join(parts))


def set_folder_command(folder: PurePath, windows: bool = os.name == "nt") -> str:
    """The shell command that points GABAREETO_DIR at a folder."""
    if windows:  # PowerShell
        return "$env:GABAREETO_DIR = '{}'".format(str(folder).replace("'", "''"))
    return f"export GABAREETO_DIR={shlex.quote(str(folder))}"


def when(iso: str | None) -> str:
    return "" if not iso else f"{iso[:10]} {iso[11:16]} UTC"


def num(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def headline(cmp: Comparison) -> str:
    """One sentence that says how run B did against run A."""
    a, b = cmp.run_a.model, cmp.run_b.model
    if not cmp.paired:
        return f"No example has a '{cmp.scorer}' score in both {a} and {b} yet."
    delta = cmp.mean_b - cmp.mean_a
    trend = "better than" if delta > 0 else "worse than" if delta < 0 else "the same as"
    text = (
        f"{b} did {trend} {a} on {cmp.scorer} ({cmp.mean_a:.2f} → {cmp.mean_b:.2f}): "
        f"better on {cmp.improved} example(s), worse on {cmp.worsened}, tied on {cmp.same}"
    )
    return text + (f", and {cmp.incomplete} incomplete." if cmp.incomplete else ".")


# --- form helpers -------------------------------------------------------------------


def _parse(text: str, as_json: bool, field: str) -> Any:
    if not as_json:
        return text
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise GabareetoError(f"{field} is not valid JSON: {exc}") from None


def example_fields(form: dict) -> dict:
    """Turn the example form into ``add``/``edit`` arguments."""
    text = {
        k: str(form.get(k, "")).replace("\r\n", "\n") for k in ("input", "expected", "metadata")
    }
    expected = text["expected"]
    return {
        "input": _parse(text["input"], "input_json" in form, "Input"),
        "expected": _parse(expected, "expected_json" in form, "Expected")
        if expected.strip()
        else None,
        "metadata": _parse(text["metadata"], True, "Metadata") if text["metadata"].strip() else {},
    }


def example_form(example) -> dict:
    """Fill the example form from a stored example."""
    return {
        "input": as_text(example.input),
        "input_json": not isinstance(example.input, str),
        "expected": as_text(example.expected),
        "expected_json": example.expected is not None and not isinstance(example.expected, str),
        "metadata": json.dumps(example.metadata, ensure_ascii=False) if example.metadata else "",
        "base_version": example.version,
    }


# --- summaries ------------------------------------------------------------------------


def score_means(outputs: list[Output]) -> dict[str, tuple[float, int]]:
    values: dict[str, list[float]] = {}
    for out in outputs:
        for name, score in out.scores.items():
            values.setdefault(name, []).append(score.value)
    return {name: (sum(v) / len(v), len(v)) for name, v in sorted(values.items())}


def to_review(outputs: list[Output]) -> list[Output]:
    return [o for o in outputs if o.error is None and "human" not in o.scores]


def benchmark_by_id(gs: GoldenSet, bench_id: int) -> Benchmark:
    for bench in gs.benchmarks():
        if bench.id == bench_id:
            return bench
    raise GabareetoError(f"benchmark {bench_id} does not exist")


def default_pair(runs: list[Run]) -> tuple[Run, Run] | None:
    """The last two runs of the most recent benchmark that has at least two."""
    for last in reversed(runs):
        same = [r for r in runs if r.benchmark.id == last.benchmark.id]
        if len(same) > 1:
            return same[-2], same[-1]
    return None


def scorer_names(gs: GoldenSet, *runs: Run) -> list[str]:
    return sorted({n for r in runs for o in gs.outputs(r) for n in o.scores})


def set_summary(gs: GoldenSet) -> dict:
    """Counts and the last activity of a golden set, for the home page."""
    everything = gs.examples(include_removed=True)
    runs, benches = gs.runs(), gs.benchmarks()
    outputs = [o for r in runs for o in gs.outputs(r)]
    stamps = [e.created_at for e in everything] + [e.deleted_at for e in everything if e.deleted_at]
    stamps += [b.created_at for b in benches] + [r.created_at for r in runs]
    stamps += [o.created_at for o in outputs] + [
        s.created_at for o in outputs for s in o.scores.values()
    ]
    return {
        "examples": sum(e.deleted_at is None for e in everything),
        "benchmarks": len(benches),
        "runs": len(runs),
        "to_review": len(to_review(outputs)),
        "last": max(stamps) if stamps else None,
    }


def overview_steps(gs: GoldenSet, base: str) -> tuple[list[dict], Comparison | None]:
    """The five steps of the workflow, each with its state and next action."""
    examples, benches, runs = gs.examples(), gs.benchmarks(), gs.runs()
    latest = benches[-1] if benches else None
    steps: list[dict] = []

    steps.append(
        {
            "title": "Examples",
            "done": bool(examples),
            "detail": f"{len(examples)} active example(s)."
            if examples
            else "Add the questions or inputs you want every model to be tested on.",
            "action": ("Add or import examples", f"{base}/examples"),
        }
    )

    if latest:
        frozen = {e.id: e.version for e in gs.benchmark_examples(latest)}
        current = {e.id: e for e in gs.examples(include_removed=True)}
        new = sum(e.id not in frozen for e in examples)
        changed = sum(
            current[i].deleted_at is None and current[i].version != v for i, v in frozen.items()
        )
        removed = sum(current[i].deleted_at is not None for i in frozen)
        drift = ", ".join(
            f"{n} {label}"
            for n, label in ((new, "new"), (changed, "edited"), (removed, "removed"))
            if n
        )
        detail = f"Latest: {latest.name} ({latest.size} examples)."
        detail += (
            f" Since then: {drift}. Freeze a new benchmark to include them."
            if drift
            else (" It matches the current examples.")
        )
    else:
        drift = ""
        detail = "Freeze the current examples so every model is tested on exactly the same set."
    steps.append(
        {
            "title": "Freeze a benchmark",
            "done": latest is not None,
            "attention": bool(drift),
            "detail": detail,
            "action": ("Freeze a benchmark", f"{base}/benchmarks"),
        }
    )

    latest_runs = gs.runs(latest) if latest else []
    steps.append(
        {
            "title": "Run models",
            "done": bool(latest_runs),
            "detail": f"{len(latest_runs)} run(s) on {latest.name}."
            if latest_runs
            else "Run each model from Python; its outputs and scores land here.",
            "action": ("See runs", f"{base}/runs"),
            "code": latest.name if latest else "v1",
        }
    )

    pending = len(to_review([o for r in runs for o in gs.outputs(r)]))
    steps.append(
        {
            "title": "Review",
            "done": bool(runs) and pending == 0,
            "optional": True,
            "detail": f"{pending} output(s) waiting for a human score."
            if pending
            else "Optional: score outputs by hand, without seeing which model wrote them.",
            "action": ("Start blind review", f"{base}/review"),
        }
    )

    pair = default_pair(runs)
    cmp = None
    if pair:
        names = scorer_names(gs, *pair)
        if names:
            cmp = gs.compare(pair[0], pair[1], "human" if "human" in names else names[0])
    steps.append(
        {
            "title": "Compare",
            "done": cmp is not None,
            "detail": headline(cmp)
            if cmp
            else "Run a second model on the same benchmark to compare the two, example by example.",
            "action": ("Open comparison", f"{base}/compare"),
        }
    )

    for step in steps:
        if not step["done"] and not (step.get("optional") and not runs):
            step["next"] = True
            break
    return steps, cmp


# --- app ---------------------------------------------------------------------------------


def create_app(path: str | Path) -> FastAPI:
    """Serve the golden sets in a folder (or in the folder of the given file)."""
    path = Path(path).resolve()
    root = path if path.is_dir() else path.parent

    app = FastAPI(title="gabareeto", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    env = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals.update(
        value=render_value,
        meta=render_metadata,
        version=gabareeto.__version__,
        statuses=STATUSES,
        root=str(root),
        set_folder=set_folder_command(root),
    )
    env.filters.update(when=when, num=num, headline=headline)

    # --- golden sets in the folder -----------------------------------------------

    def set_names() -> list[str]:
        return sorted(p.stem for p in root.glob("*.db") if gabareeto.is_golden_set(p))

    def set_path(name: str) -> Path:
        candidate = root / f"{name}.db"
        if "/" in name or "\\" in name or not gabareeto.is_golden_set(candidate):
            raise GabareetoError(f"golden set '{name}' does not exist in {root}")
        return candidate

    def open_set(name: str) -> GoldenSet:
        return gabareeto.open(set_path(name))

    def url(name: str) -> str:
        return f"/s/{quote(name)}"

    # --- responses -------------------------------------------------------------------

    def page(request: Request, template: str, code: int = 200, **ctx: Any) -> HTMLResponse:
        ctx.setdefault("msg", request.query_params.get("msg"))
        ctx.setdefault("err", request.query_params.get("err"))
        name = ctx.get("name")
        if name and not template.startswith("_"):
            ctx.setdefault("sets", set_names())
            with open_set(name) as gs:
                ctx.setdefault(
                    "pending", len(to_review([o for r in gs.runs() for o in gs.outputs(r)]))
                )
        if name:
            ctx.setdefault("base", url(name))
        html = env.get_template(template).render(request=request, **ctx)
        return HTMLResponse(html, status_code=code)

    def go(target: str, **params: Any) -> RedirectResponse:
        query = urlencode({k: v for k, v in params.items() if v})
        return RedirectResponse(f"{target}?{query}" if query else target, status_code=303)

    def partial(request: Request) -> bool:
        return "HX-Request" in request.headers

    @app.exception_handler(GabareetoError)
    async def gabareeto_error(request: Request, exc: GabareetoError) -> HTMLResponse:
        code = 404 if "does not exist" in str(exc) else 400
        html = env.get_template("error.html").render(request=request, error=str(exc))
        return HTMLResponse(html, status_code=code)

    # --- home: every golden set ---------------------------------------------------

    @app.get("/")
    def home(request: Request) -> HTMLResponse:
        cards = []
        for name in set_names():
            with open_set(name) as gs:
                cards.append({"name": name, "url": url(name), **set_summary(gs)})
        cards.sort(key=lambda c: c["last"] or "", reverse=True)
        return page(request, "home.html", cards=cards, form={})

    @app.post("/sets")
    async def create_set(request: Request) -> Response:
        form = await request.form()
        name = str(form.get("name", "")).strip().removesuffix(".db")
        upload = form.get("file")
        error = None
        if not SET_NAME.match(name):
            error = "Use letters, digits, '-', '_' or '.' for the name (up to 64 characters)."
        elif (root / f"{name}.db").exists():
            error = f"There is already a file named {name}.db in this folder."
        if error:
            cards = []
            for existing in set_names():
                with open_set(existing) as gs:
                    cards.append({"name": existing, "url": url(existing), **set_summary(gs)})
            return page(request, "home.html", 400, cards=cards, form={"name": name}, err=error)

        gabareeto.open(root / f"{name}.db").close()
        if not getattr(upload, "filename", ""):
            return go(url(name), msg=f"Golden set '{name}' created. Start by adding examples.")
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "upload.csv"
            csv_path.write_bytes(await upload.read())
            try:
                with open_set(name) as gs:
                    r = gs.import_csv(csv_path)
            except GabareetoError as exc:
                return go(
                    f"{url(name)}/examples", err=f"Golden set created, but the import failed: {exc}"
                )
        return go(
            url(name),
            msg=f"Golden set '{name}' created with {r.added} example(s) "
            f"({r.skipped_empty} empty and {r.skipped_duplicate} duplicate row(s) skipped).",
        )

    # --- overview ---------------------------------------------------------------------

    @app.get("/s/{name}")
    def overview(request: Request, name: str) -> HTMLResponse:
        with open_set(name) as gs:
            steps, cmp = overview_steps(gs, url(name))
        return page(request, "overview.html", name=name, section="overview", steps=steps, cmp=cmp)

    # --- examples ---------------------------------------------------------------------

    def examples_page(request, name, code=200, **ctx):
        q, removed = ctx.pop("q", ""), ctx.pop("removed", False)
        with open_set(name) as gs:
            rows = gs.examples(search=q or None, include_removed=removed)
            total = len(gs.examples())
        if partial(request):
            return page(request, "_examples_table.html", name=name, examples=rows, q=q)
        ctx.setdefault("form", {})
        return page(
            request, "examples.html", code, name=name, section="examples",
            examples=rows, q=q, removed=removed, total=total, **ctx,
        )  # fmt: skip

    @app.get("/s/{name}/examples")
    def examples(request: Request, name: str, q: str = "", removed: bool = False) -> HTMLResponse:
        return examples_page(request, name, q=q, removed=removed)

    @app.post("/s/{name}/examples")
    async def add_example(request: Request, name: str) -> Response:
        form = dict(await request.form())
        try:
            with open_set(name) as gs:
                ex = gs.add(**example_fields(form))
        except GabareetoError as exc:
            return examples_page(request, name, 400, form=form, err=str(exc), open_add=True)
        return go(f"{url(name)}/examples", msg=f"Example {ex.id} added.")

    @app.post("/s/{name}/examples/import")
    async def import_examples(request: Request, name: str) -> Response:
        upload = (await request.form()).get("file")
        target = f"{url(name)}/examples"
        if not getattr(upload, "filename", ""):
            return go(target, err="Choose a CSV file to import.")
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "upload.csv"
            csv_path.write_bytes(await upload.read())
            try:
                with open_set(name) as gs:
                    r = gs.import_csv(csv_path)
            except GabareetoError as exc:
                return go(target, err=f"Import failed: {exc}")
        return go(
            target,
            msg=f"Imported {r.added} example(s). Skipped {r.skipped_empty} empty and "
            f"{r.skipped_duplicate} duplicate row(s).",
        )

    def example_page(request, name, example_id, code=200, form=None, **ctx):
        with open_set(name) as gs:
            history = gs.history(example_id)
        rows = []
        for i, version in enumerate(history):
            before = history[i - 1] if i else None
            changes = {}
            if before:
                for field in ("input", "expected", "metadata"):
                    old, new = getattr(before, field), getattr(version, field)
                    if old != new:
                        changes[field] = render_diff(old, new)
            rows.append({"example": version, "changes": changes})
        current = history[-1]
        return page(
            request, "example.html", code, name=name, section="examples", current=current,
            rows=rows[::-1], form=form or example_form(current), **ctx,
        )  # fmt: skip

    @app.get("/s/{name}/examples/{example_id}")
    def example(request: Request, name: str, example_id: int) -> HTMLResponse:
        return example_page(request, name, example_id)

    @app.post("/s/{name}/examples/{example_id}/edit")
    async def edit_example(request: Request, name: str, example_id: int) -> Response:
        form = dict(await request.form())
        target = f"{url(name)}/examples/{example_id}"
        try:
            base = int(form.get("base_version", 0))
            with open_set(name) as gs:
                ex = gs.edit(example_id, base, **example_fields(form))
        except gabareeto.VersionConflict as exc:
            return example_page(request, name, example_id, 409, form=form, err=str(exc))
        except (GabareetoError, ValueError) as exc:
            return example_page(request, name, example_id, 400, form=form, err=str(exc))
        if ex.version == base:
            return go(target, msg="No changes, so no new version was saved.")
        return go(target, msg=f"Saved version {ex.version}.")

    @app.post("/s/{name}/examples/{example_id}/remove")
    def remove_example(name: str, example_id: int) -> Response:
        with open_set(name) as gs:
            gs.remove(example_id)
        return go(f"{url(name)}/examples/{example_id}", msg=f"Example {example_id} removed.")

    # --- benchmarks ---------------------------------------------------------------------

    def benchmarks_page(request, name, code=200, **ctx):
        with open_set(name) as gs:
            benches, runs, active = gs.benchmarks(), gs.runs(), gs.examples()
        return page(
            request, "benchmarks.html", code, name=name, section="benchmarks",
            benchmarks=benches[::-1], run_count=Counter(r.benchmark.id for r in runs),
            active=active, suggested=f"v{len(benches) + 1}", **ctx,
        )  # fmt: skip

    @app.get("/s/{name}/benchmarks")
    def benchmarks(request: Request, name: str) -> HTMLResponse:
        return benchmarks_page(request, name, bench_name="", selected=None)

    @app.post("/s/{name}/benchmarks")
    async def create_benchmark(request: Request, name: str) -> Response:
        form = await request.form()
        bench_name = str(form.get("name", ""))
        ids = [int(i) for i in form.getlist("example_id")]
        try:
            with open_set(name) as gs:
                bench = gs.freeze(bench_name, ids)
        except GabareetoError as exc:
            return benchmarks_page(
                request, name, 400, bench_name=bench_name, selected=set(ids), err=str(exc)
            )
        return go(
            f"{url(name)}/benchmarks/{bench.id}",
            msg=f"Benchmark '{bench.name}' frozen with {bench.size} example(s).",
        )

    @app.get("/s/{name}/benchmarks/{bench_id}")
    def benchmark(request: Request, name: str, bench_id: int) -> HTMLResponse:
        with open_set(name) as gs:
            bench = benchmark_by_id(gs, bench_id)
            frozen = gs.benchmark_examples(bench)
            current = {e.id: e for e in gs.examples(include_removed=True)}
            runs = gs.runs(bench)
        return page(
            request, "benchmark.html", name=name, section="benchmarks", bench=bench,
            examples=frozen, current=current, runs=runs,
        )  # fmt: skip

    # --- runs --------------------------------------------------------------------------

    @app.get("/s/{name}/runs")
    def runs(request: Request, name: str) -> HTMLResponse:
        groups, means = [], {}
        with open_set(name) as gs:
            for bench in gs.benchmarks()[::-1]:
                bench_runs = gs.runs(bench)
                if not bench_runs:
                    continue
                outputs = []
                for run in bench_runs:
                    run_outputs = gs.outputs(run)
                    means[run.id] = score_means(run_outputs)
                    outputs += run_outputs
                groups.append((bench, bench_runs, len(to_review(outputs))))
        template = "_runs_table.html" if partial(request) else "runs.html"
        return page(
            request, template, name=name, section="runs", groups=groups, means=means,
        )  # fmt: skip

    @app.get("/s/{name}/runs/{run_id}")
    def run(request: Request, name: str, run_id: int, show: str = "all") -> HTMLResponse:
        with open_set(name) as gs:
            run = gs.get_run(run_id)
            outputs = gs.outputs(run)
        shown = [o for o in outputs if o.error] if show == "errors" else outputs
        template = "_run_outputs.html" if partial(request) else "run.html"
        return page(
            request, template, name=name, section="runs", run=run, outputs=shown, show=show,
            means=score_means(outputs),
        )  # fmt: skip

    # --- review --------------------------------------------------------------------------

    @app.get("/s/{name}/review")
    def review_index(request: Request, name: str) -> Response:
        items = []
        with open_set(name) as gs:
            for bench in gs.benchmarks()[::-1]:
                outputs = [o for r in gs.runs(bench) for o in gs.outputs(r)]
                done = [o for o in outputs if o.error is None]
                if done:
                    items.append((bench, len(done), len(to_review(done))))
        waiting = [i for i in items if i[2]]
        if len(waiting) == 1:
            return go(f"{url(name)}/review/{waiting[0][0].id}")
        return page(request, "review_index.html", name=name, section="review", items=items)

    @app.get("/s/{name}/review/{bench_id}")
    def review(request: Request, name: str, bench_id: int) -> HTMLResponse:
        with open_set(name) as gs:
            bench = benchmark_by_id(gs, bench_id)
            done = [o for r in gs.runs(bench) for o in gs.outputs(r) if o.error is None]
        queue = to_review(done)
        return page(
            request, "review.html", name=name, section="review", bench=bench,
            output=random.choice(queue) if queue else None, left=len(queue), total=len(done),
        )  # fmt: skip

    @app.post("/s/{name}/review/{bench_id}")
    async def save_review(request: Request, name: str, bench_id: int) -> Response:
        form = await request.form()
        target = f"{url(name)}/review/{bench_id}"
        try:
            output_id, value = int(form.get("output_id", "")), float(form.get("value", ""))
        except ValueError:
            return go(target, err="Choose correct, partial or incorrect.")
        comment = str(form.get("comment", "")).strip() or None
        with open_set(name) as gs:
            gs.score(output_id, value, scorer="human", comment=comment)
        return go(target, msg="Score saved.")

    # --- compare ----------------------------------------------------------------------

    @app.get("/s/{name}/compare")
    def compare(
        request: Request,
        name: str,
        bench: int | None = None,
        a: int | None = None,
        b: int | None = None,
        scorer: str = "",
        status: str = "",
    ) -> HTMLResponse:
        ctx: dict[str, Any] = {"cmp": None, "rows": [], "scorers": [], "error": None}
        with open_set(name) as gs:
            benches = [x for x in gs.benchmarks() if gs.runs(x)][::-1]
            if bench is None:
                if a is not None:
                    bench = gs.get_run(a).benchmark.id
                else:
                    pair = default_pair(gs.runs())
                    bench = pair[1].benchmark.id if pair else (benches[0].id if benches else None)
            bench_runs = gs.runs(benchmark_by_id(gs, bench)) if bench is not None else []
            ids = [r.id for r in bench_runs]
            if a not in ids or b not in ids:
                a, b = (ids[-2], ids[-1]) if len(ids) > 1 else (None, None)
            if a is not None and b is not None:
                run_a, run_b = gs.get_run(a), gs.get_run(b)
                ctx["scorers"] = scorer_names(gs, run_a, run_b)
                if ctx["scorers"]:
                    if scorer not in ctx["scorers"]:
                        scorer = ctx["scorers"][0]
                    cmp = gs.compare(run_a, run_b, scorer)
                    ctx["cmp"] = cmp
                    ctx["rows"] = [r for r in cmp.rows if not status or r.status == status]
                    ctx["counts"] = Counter(r.status for r in cmp.rows)
                else:
                    ctx["error"] = (
                        "These runs have no scores yet. Pass scorers to gs.run(...) "
                        "or score them in the blind review."
                    )
        return page(
            request, "compare.html", name=name, section="compare", benches=benches,
            bench=bench, bench_runs=bench_runs, a=a, b=b, scorer=scorer, status=status, **ctx,
        )  # fmt: skip

    @app.get("/s/{name}/compare.csv")
    def compare_csv(name: str, a: int, b: int, scorer: str, status: str = "") -> Response:
        with open_set(name) as gs:
            cmp = gs.compare(a, b, scorer)
        filename = f"{name}-{cmp.run_a.model}-vs-{cmp.run_b.model}-{scorer}.csv"
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in filename)
        return Response(
            csvio.comparison_csv(cmp, status or None),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe}"'},
        )

    return app
