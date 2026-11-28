from __future__ import annotations

import importlib.metadata
import json
import os
import random
from pathlib import Path
from typing import Any

import typer
from edsl import Coop
from rich.console import Console

from . import __version__
from .config import (
    Brand,
    configure_collection,
    default_config,
    get_key,
    load_config,
    save_config,
    set_key,
)
from .environment import load_local_env
from .export import export_csv, export_json
from .extract import FIRST_PASS_QUESTIONS, ExtractionError, extract_run
from .discovery import discovery, normalize_engine, validate_cluster
from .inspection import VIEWS, check_output_size, inspect_context, metrics_csv
from .models import RunPlan
from .models import CompetitorDiscovery
from .competitor_discovery import apply_candidates, discover_competitors, eligible_samples, review_candidates
from .prompts import add_prompt, import_csv, retire_prompt
from .report import render_snapshot, snapshot_data
from .report_context import build_report_context, write_report_context
from .store import Store, StoreError
from .util import find_project
from .workflow import collect_run
from .diff import VIEWS as DIFF_VIEWS, build_diff, inspect_diff, render_diff, resolve_comparison

app = typer.Typer(no_args_is_help=True, help="Measure brand visibility in AI-generated answers.")
prompts_app = typer.Typer(no_args_is_help=True)
config_app = typer.Typer(no_args_is_help=True)
competitors_app = typer.Typer(no_args_is_help=True)
app.add_typer(prompts_app, name="prompts")
app.add_typer(config_app, name="config")
config_app.add_typer(competitors_app, name="competitors")
app.add_typer(competitors_app, name="competitors")


class State:
    project: Path | None = None
    output_format: str = "json"
    human: bool = False


state = State()
stdout = Console()
stderr = Console(stderr=True)


def emit(
    command: str,
    data: Any = None,
    warnings: list[str] | None = None,
    next_steps: list[str] | None = None,
) -> None:
    stdout.print_json(
        data={
            "status": "warning" if warnings else "ok",
            "command": command,
            "data": data or {},
            "warnings": warnings or [],
            "errors": [],
            "next_steps": next_steps or [],
        }
    )


def fail(command: str, code: str, message: str, *, data=None, next_steps=None) -> None:
    stdout.print_json(
        data={
            "status": "error",
            "command": command,
            "data": data or {},
            "warnings": [],
            "errors": [{"code": code, "message": message}],
            "next_steps": next_steps or [],
        }
    )
    raise typer.Exit(1)


def resolve_run(store: Store, selector: str, command: str) -> str:
    try:
        return store.resolve_run(selector)
    except StoreError as exc:
        fail(
            command,
            "run_selection_failed",
            str(exc),
            next_steps=["aivis report --run last", "aivis run --dry-run"],
        )


def input_error(command: str, exc: ValueError, engines=None) -> None:
    fail(
        command,
        "invalid_input",
        str(exc),
        data=discovery(engines),
        next_steps=["aivis capabilities"],
    )


def project_path() -> Path:
    try:
        return find_project(state.project)
    except FileNotFoundError as exc:
        fail("aivis", "project_not_found", str(exc))
        raise


@app.callback()
def main(
    project: Path | None = typer.Option(None, "--project"),
    output_format: str = typer.Option("json", "--format", help="json or table"),
    human: bool = typer.Option(False, "--human", help="Render human-readable tables."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
    quiet: bool = typer.Option(False, "--quiet", "-q"),
) -> None:
    load_local_env()
    state.project, state.output_format, state.human = (
        project,
        output_format,
        human or output_format == "table",
    )


@app.command("version")
def version_cmd() -> None:
    emit("aivis version", {"version": __version__})


@app.command()
def init(
    brand: str = typer.Option(..., "--brand"),
    competitors: str = typer.Option("", "--competitors"),
    no_generate: bool = typer.Option(True, "--no-generate/--generate"),
    force: bool = typer.Option(False, "--force"),
) -> None:
    base = (state.project or Path.cwd()).resolve()
    project = base if base.name == ".aivis" else base / ".aivis"
    config_path = project / "aivis.yaml"
    if config_path.exists() and not force:
        fail("aivis init", "project_exists", f"Refusing to overwrite {config_path}; pass --force")
    project.mkdir(parents=True, exist_ok=True)
    config = default_config(brand, [x.strip() for x in competitors.split(",") if x.strip()])
    save_config(project, config)
    (project / "raw").mkdir(exist_ok=True)
    (project / "screenshots").mkdir(exist_ok=True)
    (project / ".gitignore").write_text("raw/\nscreenshots/\n.lock\n", newline="\n")
    store = Store(project)
    with store.locked():
        store.initialize()
    warning = (
        []
        if any((p / ".git").exists() for p in (base, *base.parents))
        else ["Not inside a git repository; consider 'git init' and commit .aivis/data/."]
    )
    emit(
        "aivis init",
        {"project": str(project), "brand": brand},
        warning,
        [
            f"cd {base}",
            "aivis prompts add 'your customer question' --cluster category",
            "aivis run --dry-run",
        ],
    )


@prompts_app.command("add")
def prompts_add(text: str, cluster: str = typer.Option(..., "--cluster")) -> None:
    store = Store(project_path())
    try:
        with store.locked():
            item, created = add_prompt(store, text, cluster)
    except ValueError as exc:
        input_error("aivis prompts add", exc)
    emit("aivis prompts add", {"prompt": item.model_dump(mode="json"), "created": created})


@prompts_app.command("list")
def prompts_list(
    cluster: str | None = typer.Option(None, "--cluster"), all_: bool = typer.Option(False, "--all")
) -> None:
    items = Store(project_path()).load_prompts(include_retired=all_)
    if cluster:
        try:
            validate_cluster(cluster)
        except ValueError as exc:
            input_error("aivis prompts list", exc)
        items = [x for x in items if x.cluster == cluster]
    emit("aivis prompts list", {"prompts": [x.model_dump(mode="json") for x in items]})


@prompts_app.command("rm")
def prompts_rm(prompt: str) -> None:
    store = Store(project_path())
    with store.locked():
        item = retire_prompt(store, prompt)
    emit("aivis prompts rm", {"prompt": item.model_dump(mode="json")})


@prompts_app.command("import")
def prompts_import(path: Path) -> None:
    store = Store(project_path())
    try:
        with store.locked():
            added, duplicates = import_csv(store, path)
    except ValueError as exc:
        input_error("aivis prompts import", exc)
    emit("aivis prompts import", {"added": added, "duplicates": duplicates})


@prompts_app.command("export")
def prompts_export(format_: str = typer.Option("json", "--format")) -> None:
    items = Store(project_path()).load_prompts(include_retired=True)
    if format_ == "json":
        emit("aivis prompts export", {"prompts": [x.model_dump(mode="json") for x in items]})
    else:
        stdout.print("text,cluster")
        for item in items:
            stdout.print(f"{json.dumps(item.text)},{json.dumps(item.cluster)}")


@config_app.command("get")
def config_get(key: str) -> None:
    config = load_config(project_path())
    emit("aivis config get", {"key": key, "value": get_key(config.model_dump(mode="json"), key)})


@config_app.command("set")
def config_set(key: str, value: str) -> None:
    project = project_path()
    config = set_key(load_config(project), key, value)
    store = Store(project)
    with store.locked():
        save_config(project, config)
    emit("aivis config set", {"key": key, "value": get_key(config.model_dump(mode="json"), key)})


@competitors_app.command("add")
def competitor_add(name: str) -> None:
    project = project_path()
    config = load_config(project)
    if name.casefold() not in {x.name.casefold() for x in config.tracked_brands}:
        config.competitors.append(Brand(name=name))
    with Store(project).locked():
        save_config(project, config)
    emit("aivis config competitors add", {"competitors": [x.name for x in config.competitors]})


@competitors_app.command("rm")
def competitor_rm(name: str) -> None:
    project = project_path()
    config = load_config(project)
    config.competitors = [x for x in config.competitors if x.name.casefold() != name.casefold()]
    with Store(project).locked():
        save_config(project, config)
    emit("aivis config competitors rm", {"competitors": [x.name for x in config.competitors]})


@app.command()
def configure(
    engines: str = typer.Option(..., "--engines", help="Comma-separated configured API engines."),
    samples_per_prompt: int = typer.Option(3, "--samples-per-prompt", min=1),
) -> None:
    project = project_path()
    try:
        config = configure_collection(
            load_config(project),
            engines=engines.split(","),
            samples_per_prompt=samples_per_prompt,
        )
    except ValueError as exc:
        fail(
            "aivis configure",
            "invalid_collection_config",
            str(exc),
            data=discovery(load_config(project).engines.api),
            next_steps=["aivis capabilities"],
        )
    with Store(project).locked():
        save_config(project, config)
    emit(
        "aivis configure",
        {
            "engines": [item.id for item in config.engines.api if item.enabled],
            "samples_per_prompt": config.sampling.runs_per_prompt,
            "remote_inference": config.collection.remote,
        },
        next_steps=["aivis prompts list", "aivis run --dry-run", "aivis doctor"],
    )


@competitors_app.command("discover")
def discover_competitors_cmd(
    category: str = typer.Option(..., "--category"),
    run: str = typer.Option("last-complete", "--run"),
    model: str = typer.Option("gpt-4.1", "--model"),
    estimate: bool = typer.Option(False, "--estimate"),
    apply: bool = typer.Option(False, "--apply"),
    saved: bool = typer.Option(False, "--saved", help="Reuse saved candidates; --review still incurs inference."),
    review: bool = typer.Option(False, "--review", help="Paid category filtering and name consolidation."),
    min_samples: int = typer.Option(2, "--min-samples", min=1),
) -> None:
    """Discover competitors from complete unbranded answers, with evidence IDs."""
    store = Store(project_path())
    rid = resolve_run(store, run, "aivis competitors discover")
    config = load_config(store.project)
    try:
        if estimate:
            emit("aivis competitors discover", {"run_id": rid,
                 "discovery_calls": (0 if saved else len(eligible_samples(store, rid))) + int(review),
                 "judge_model": model})
            return
        with store.locked():
            if saved:
                result = CompetitorDiscovery.model_validate_json(
                    (store.data / "discovery" / rid / "candidates.json").read_text())
                if result.run_id != rid or result.category != category:
                    raise ValueError("Saved discovery does not match the requested run/category")
            else:
                result = discover_competitors(store, rid, config, category, model)
            if review:
                if result.consolidated:
                    raise ValueError("Saved candidates are already consolidated")
                result = review_candidates(store, config, result)
            if apply:
                apply_candidates(store, config, result, min_samples)
        emit("aivis competitors discover", {**result.model_dump(mode="json"), "applied": apply},
             warnings=["Some source answers were not extracted; candidates are provisional."]
             if result.failures else [],
             next_steps=["Review names, aliases and evidence; use --saved --apply to freeze candidates.",
                         "Use a new judge version if the tracked vocabulary changed."])
    except (ValueError, OSError) as exc:
        fail("aivis competitors discover", "discovery_failed", str(exc))


@app.command("run")
def run_cmd(
    engines: str | None = typer.Option(None, "--engines"),
    cluster: str | None = typer.Option(None, "--cluster"),
    sample: int | None = typer.Option(None, "--sample"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    no_extract: bool = typer.Option(False, "--no-extract"),
    notes: str | None = typer.Option(None, "--notes"),
) -> None:
    project = project_path()
    config = load_config(project)
    store = Store(project)
    prompts = store.load_prompts()
    if cluster:
        try:
            allowed = {validate_cluster(item.strip()) for item in cluster.split(",")}
        except ValueError as exc:
            input_error("aivis run", exc)
        prompts = [x for x in prompts if x.cluster in allowed]
    if sample is not None:
        prompts = random.sample(prompts, min(sample, len(prompts)))
    enabled = [x for x in config.engines.api if x.enabled]
    if engines:
        try:
            requested = {
                normalize_engine(item, {x.id for x in config.engines.api})
                for item in engines.split(",")
            }
        except ValueError as exc:
            input_error("aivis run", exc, config.engines.api)
        enabled = [x for x in enabled if x.id in requested]
    plan = RunPlan(
        prompts=len(prompts),
        engines=[x.id for x in enabled],
        samples_per_prompt=config.sampling.runs_per_prompt,
    )
    calls = plan.prompts * len(plan.engines) * plan.samples_per_prompt
    if dry_run:
        emit(
            "aivis run",
            {
                "dry_run": True,
                "plan": plan.model_dump(),
                "remote_inference": config.collection.remote,
                "collection_calls": calls,
                "judge_first_pass_calls": 0 if no_extract else FIRST_PASS_QUESTIONS * calls,
                "judge_framing_calls": f"0–{0 if no_extract else calls * len(config.tracked_brands)}",
            },
        )
        return
    if not prompts or not enabled:
        fail("aivis run", "empty_plan", "No active prompts or enabled API engines")
    with store.locked():
        outcome = collect_run(
            store, config, plan, prompts, enabled, stderr, no_extract=no_extract, notes=notes
        )
    data = {
        "run": outcome.run.model_dump(mode="json"),
        "extraction_status": outcome.extraction_status,
    }
    next_steps = [f"aivis report --run {outcome.run.run_id}"]
    if outcome.extraction_status == "failed":
        next_steps.append(f"aivis extract --run {outcome.run.run_id}")
    if outcome.error_code:
        fail(
            "aivis run",
            outcome.error_code,
            outcome.message or "Run failed",
            data=data,
            next_steps=next_steps,
        )
    emit(
        "aivis run",
        data,
        next_steps=next_steps,
    )


@app.command()
def extract(
    run: str = typer.Option("last", "--run"),
    estimate: bool = typer.Option(False, "--estimate"),
    judge_version: int | None = typer.Option(None, "--judge-version", min=1),
) -> None:
    project = project_path()
    store = Store(project)
    config = load_config(project)
    version = judge_version or config.judge.version
    runs = store.list_runs()
    selected = runs if run == "all" else [store.load_run(resolve_run(store, run, "aivis extract"))]
    missing = {
        item.run_id: len(store.missing_observations(item.run_id, version)) for item in selected
    }
    if estimate:
        emit(
            "aivis extract",
            {
                "judge_version": version,
                "missing_samples": missing,
                "first_pass_calls": FIRST_PASS_QUESTIONS * sum(missing.values()),
                "framing_calls": f"0–{sum(missing.values()) * len(config.tracked_brands)}",
            },
        )
        return
    try:
        with store.locked():
            total = sum(extract_run(store, item.run_id, config, version) for item in selected)
    except (ExtractionError, StoreError) as exc:
        fail(
            "aivis extract",
            "extraction_failed",
            str(exc),
            data={"judge_version": version, "run_ids": [item.run_id for item in selected]},
            next_steps=["aivis extract --help", f"aivis extract --run {run} --estimate"],
        )
    emit("aivis extract", {"judge_version": version, "samples_extracted": total})


@app.command()
def report(
    run: str | None = typer.Option(None, "--run"),
    engines: str | None = typer.Option(None, "--engines"),
    view: str | None = typer.Option(None, "--view", help="Reporting slice; see capabilities."),
    brand: str | None = typer.Option(None, "--brand"),
    engine: str | None = typer.Option(None, "--engine"),
    cluster: str | None = typer.Option(None, "--cluster"),
    prompt_id: str | None = typer.Option(None, "--prompt-id"),
    evidence_id: str | None = typer.Option(None, "--evidence-id"),
    limit: int = typer.Option(100, "--limit", min=1, max=1000),
    offset: int = typer.Option(0, "--offset", min=0),
    excerpt_chars: int = typer.Option(1200, "--excerpt-chars", min=1, max=10000),
    max_bytes: int = typer.Option(100000, "--max-bytes", min=2048, max=1000000),
    format_: str = typer.Option("json", "--format", help="json or csv (metrics view)"),
) -> None:
    project = project_path()
    store = Store(project)
    config = load_config(project)
    run = resolve_run(store, run or "last", "aivis report")
    if view:
        try:
            if engines:
                raise ValueError("Use --engine with --view")
            context = build_report_context(store, run, config, excerpt_chars)
            result = inspect_context(
                context,
                view,
                brand=brand,
                engine=engine,
                cluster=cluster,
                prompt_id=prompt_id,
                evidence_id=evidence_id,
                limit=limit,
                offset=offset,
            )
            check_output_size(result, max_bytes)
            if format_ == "csv" and view == "metrics":
                stdout.print(
                    metrics_csv(result), markup=False, highlight=False, end="", soft_wrap=True
                )
            elif format_ == "json":
                emit("aivis report", result.model_dump(mode="json"))
            else:
                raise ValueError("CSV is supported for --view metrics; otherwise use json")
        except ValueError as exc:
            fail(
                "aivis report",
                "invalid_report_view",
                str(exc),
                next_steps=["aivis capabilities", "aivis report --help"],
            )
        return
    if (
        any(value is not None for value in (brand, engine, cluster, prompt_id, evidence_id))
        or format_ != "json"
    ):
        fail("aivis report", "missing_view", "Use --view with report filters or --format csv")
    try:
        selected = (
            [
                normalize_engine(item, {e.id for e in config.engines.api})
                for item in engines.split(",")
            ]
            if engines
            else None
        )
    except ValueError as exc:
        input_error("aivis report", exc, config.engines.api)
    if state.human:
        render_snapshot(store, run, config, stdout, selected)
    else:
        emit("aivis report", snapshot_data(store, run, config, selected))


@app.command("diff")
def diff_cmd(
    from_run: str | None = typer.Option(
        None, "--from", help="Baseline selector; defaults to the preceding complete run."
    ),
    to_run: str = typer.Option(
        "last-complete", "--to", help="Target run ID, last, or last-complete."
    ),
    view: str = typer.Option(
        "summary", "--view", help="summary, metrics, prompts, gaps, evidence, coverage, methodology"
    ),
    engine: str | None = typer.Option(None, "--engine"),
    cluster: str | None = typer.Option(None, "--cluster"),
    brand: str | None = typer.Option(None, "--brand", help="Filter metrics, gaps, or evidence."),
    prompt_id: str | None = typer.Option(None, "--prompt-id"),
    evidence_id: str | None = typer.Option(None, "--evidence-id"),
    from_judge_version: int | None = typer.Option(None, "--from-judge-version", min=1),
    to_judge_version: int | None = typer.Option(None, "--to-judge-version", min=1),
    min_gap_samples: int = typer.Option(2, "--min-gap-samples", min=1),
    limit: int = typer.Option(20, "--limit", min=1, max=1000),
    offset: int = typer.Option(0, "--offset", min=0),
    excerpt_chars: int = typer.Option(600, "--excerpt-chars", min=1, max=10000),
    max_bytes: int = typer.Option(100000, "--max-bytes", min=2048, max=1000000),
) -> None:
    """Compare matched measurements and inspect current competitive gaps without inference."""
    store = Store(project_path())
    try:
        if brand is not None and view not in {"metrics", "gaps", "evidence"}:
            raise ValueError("--brand is supported by --view metrics, gaps, or evidence")
        if cluster is not None:
            validate_cluster(cluster)
        before, after = resolve_comparison(store, from_run, to_run)
        if engine is not None:
            available = set(
                store.load_run(before).plan.engines + store.load_run(after).plan.engines
            )
            engine = normalize_engine(engine, available)
        payload = build_diff(
            store,
            before,
            after,
            before_version=from_judge_version,
            after_version=to_judge_version,
            engine=engine,
            cluster=cluster,
            brand=brand,
            prompt_id=prompt_id,
            min_gap_samples=min_gap_samples,
            excerpt_chars=excerpt_chars,
        )
        result = inspect_diff(
            payload, view, limit=limit, offset=offset, evidence_id=evidence_id, max_bytes=max_bytes
        )
    except (ValueError, StoreError) as exc:
        fail("aivis diff", "invalid_comparison", str(exc), next_steps=["aivis diff --help"])
    if state.human:
        render_diff(result, stdout)
    else:
        emit("aivis diff", result.model_dump(mode="json"), next_steps=["aivis diff --help"])


@app.command("export")
def export_cmd(
    format_: str = typer.Option(..., "--format"),
    run: str = typer.Option("last", "--run"),
    out: Path | None = typer.Option(None, "--out"),
) -> None:
    project = project_path()
    store = Store(project)
    runs = store.list_runs()
    ids = [x.run_id for x in runs] if run == "all" else [resolve_run(store, run, "aivis export")]
    if format_ == "json":
        paths = export_json(store, ids, out or Path("aivis-export.json"))
    elif format_ == "csv":
        paths = export_csv(store, ids, out or Path("aivis-export"))
    else:
        fail("aivis export", "unsupported_format", "v1 supports csv and json")
    emit("aivis export", {"paths": [str(x) for x in paths]})


@app.command()
def doctor(fix: bool = typer.Option(False, "--fix")) -> None:
    project = project_path()
    checks: dict[str, Any] = {}
    errors = []
    try:
        config = load_config(project)
        checks["config"] = "ok"
    except Exception as exc:
        fail("aivis doctor", "invalid_config", str(exc))
    try:
        checks["edsl_version"] = importlib.metadata.version("edsl")
    except importlib.metadata.PackageNotFoundError:
        checks["edsl_version"] = None
        errors.append("EDSL is not installed")
    env_state = load_local_env()
    checks["env_file"] = env_state["path"]
    checks["api_keys_present"] = env_state["present_keys"]
    required = {"gpt": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "gemini": "GOOGLE_API_KEY"}
    checks["remote_inference"] = config.collection.remote
    if config.collection.remote:
        checks["expected_parrot_auth"] = Coop().has_api_key
        if not checks["expected_parrot_auth"]:
            errors.append("EXPECTED_PARROT_API_KEY is missing for remote inference")
    else:
        for engine in (x for x in config.engines.api if x.enabled):
            key = next(
                (value for prefix, value in required.items() if engine.id.startswith(prefix)), None
            )
            if key and not os.getenv(key):
                errors.append(f"{key} is missing for enabled engine {engine.id}")
    store = Store(project)
    with store.locked() if fix else _nullcontext():
        checks["store_errors"] = store.fsck(fix)
    errors.extend(checks["store_errors"])
    if errors:
        fail("aivis doctor", "doctor_failed", "; ".join(errors))
    emit("aivis doctor", checks)


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *args):
        return False


@app.command("next")
def next_command() -> None:
    """Suggest a step from the local project, prompts and runs."""
    try:
        project = find_project(state.project)
    except FileNotFoundError:
        command = "aivis init --help"
    else:
        store = Store(project)
        if not store.load_prompts():
            command = "aivis prompts add --help"
        elif not store.list_runs():
            command = "aivis run --dry-run"
        else:
            command = "aivis report --run last"
    emit("aivis next", {"next_command": command}, next_steps=[command])


@app.command()
def guide() -> None:
    emit(
        "aivis guide",
        {
            **discovery(),
            "run_selectors": {
                "last": "Newest run regardless of status",
                "last-complete": "Newest complete run",
                "ID": "Exact run",
            },
            "report_views": VIEWS,
            "diff_views": DIFF_VIEWS,
            "comparison_workflow": [
                "aivis diff",
                "aivis diff --view prompts",
                "aivis diff --view gaps",
                "aivis diff --view evidence --evidence-id sample:ID",
            ],
            "competitor_discovery_workflow": [
                "aivis init --brand NAME",
                "aivis run --cluster category,use_case --no-extract --dry-run",
                "aivis doctor",
                "aivis run --cluster category,use_case --no-extract",
                "aivis competitors discover --run RUN_ID --category CATEGORY --estimate",
                "aivis competitors discover --run RUN_ID --category CATEGORY",
                "Review candidates and evidence before --saved --apply.",
            ],
            "measurement_policy": {
                "incomplete_judgment": "Affected metric values are null; retry aivis extract.",
                "extraction_retry": "Only missing observations are judged; successful files are preserved.",
                "method_changes": "Use a new --judge-version when changing judge or tracked brands.",
                "exit_codes": {
                    "0": "Requested work completed",
                    "1": "Operational failure or partial collection",
                },
            },
            "workflow": [
                "aivis capabilities",
                "aivis init --brand NAME",
                "aivis prompts add TEXT --cluster category",
                "aivis prompts list",
                "aivis configure --engines ENGINE[,ENGINE] --samples-per-prompt N",
                "aivis run --dry-run",
                "aivis doctor",
                "aivis run",
                "aivis report",
            ],
        },
        next_steps=[
            "Configure engines and repetitions atomically before preflight.",
            "Run 'aivis doctor' before paid collection.",
            "Commit .aivis/data/ after each completed run.",
        ],
    )


@app.command()
def capabilities() -> None:
    try:
        project = find_project(state.project)
    except FileNotFoundError:
        catalog = discovery()
    else:
        catalog = discovery(load_config(project).engines.api)
    emit(
        "aivis capabilities",
        {
            **catalog,
            "report_views": VIEWS,
            "diff_views": DIFF_VIEWS,
            "run_selectors": ["last", "last-complete", "<run-id>"],
            "store": "flat-json-v1",
            "collection": ["edsl-api"],
            "competitor_discovery": "saved unbranded answers; evidence-backed candidates; explicit apply",
            "model_configuration": "stable engine ID plus optional model and service",
            "output_budget": "sampling.max_tokens; finish reasons and truncation in coverage",
            "exports": ["csv", "json"],
            "later_milestones": ["trend", "playwright", "html"],
        },
    )


@app.command("report-context")
def report_context_cmd(
    run: str = typer.Option("last", "--run"),
    out: Path = typer.Option(..., "--out"),
    excerpt_chars: int = typer.Option(1200, "--excerpt-chars", min=200, max=10000),
    evidence_limit: int | None = typer.Option(None, "--evidence-limit", min=0),
) -> None:
    project = project_path()
    store = Store(project)
    config = load_config(project)
    run = resolve_run(store, run, "aivis report-context")
    payload = write_report_context(store, run, config, out, excerpt_chars, evidence_limit)
    emit(
        "aivis report-context",
        {
            "path": str(out),
            "run_id": run,
            "reportability": payload["reportability"],
            "evidence_records": len(payload["evidence"]),
        },
        next_steps=[f"Use {out} as the evidence context when composing the report."],
    )


if __name__ == "__main__":
    app()
