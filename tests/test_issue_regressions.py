import csv
import io
import json

import pytest
from typer.testing import CliRunner

from aivis.cli import app
from aivis.config import configure_collection, default_config, save_config
from aivis.discovery import CLUSTERS
from aivis.inspection import check_output_size, inspect_context, metrics_csv
from aivis.models import BrandObservation, RunPlan, Sample, SampleObservations
from aivis.prompts import add_prompt
from aivis.report import snapshot_data
from aivis.report_context import build_report_context, write_report_context
from aivis.store import Store, StoreError, write_json
from aivis.util import sample_id, utc_now

runner = CliRunner()


@pytest.fixture
def project(tmp_path):
    root = tmp_path / ".aivis"
    root.mkdir()
    store = Store(root)
    store.initialize()
    config = default_config("Acme", ["Beta"])
    save_config(root, config)
    return store, config


def make_run(store, config, status="partial", run_id=None):
    prompt, _ = add_prompt(store, "Best tool?", "category")
    run = store.start_run(
        RunPlan(prompts=1, engines=["gpt-4o", "gemini-2.5-flash"], samples_per_prompt=2), config
    )
    for index in range(2):
        sid = sample_id(run.run_id, prompt.prompt_id, "gpt-4o", index)
        store.write_sample(
            Sample(
                sample_id=sid,
                run_id=run.run_id,
                prompt_id=prompt.prompt_id,
                engine="gpt-4o",
                sample_index=index,
                collected_at=utc_now(),
                collector="edsl",
                status="ok",
                response_text="Acme " * 1000,
            )
        )
        store.write_observations(
            run.run_id,
            "gpt-4o",
            SampleObservations(
                sample_id=sid,
                judge_version=1,
                judge_model="offline-judge",
                extracted_at=utc_now(),
                brands=[BrandObservation(brand="Acme", mentioned=True, framing="recommended")],
            ),
        )
    store.finalize_run(run.run_id, status)
    if run_id:
        new_run = store.load_run(run.run_id).model_copy(update={"run_id": run_id})
        write_json(store.runs / run_id / "run.json", new_run)
        return run_id
    return run.run_id


def invoke(store, *args):
    return runner.invoke(app, ["--project", str(store.project), *args])


def test_discovery_without_project():
    result = runner.invoke(app, ["capabilities"])
    assert result.exit_code == 0
    data = json.loads(result.stdout)["data"]
    assert data["clusters"]["built_in"] == CLUSTERS
    gemini = next(e for e in data["engines"] if e["id"] == "gemini-2.5-flash")
    assert gemini["aliases"] == ["google/gemini-2.5-flash"]
    assert gemini["availability"] == "not_checked"


@pytest.mark.parametrize("cluster", [*CLUSTERS, "custom:ranking"])
def test_valid_clusters(project, cluster):
    store, _ = project
    assert invoke(store, "prompts", "add", "question", "--cluster", cluster).exit_code == 0


@pytest.mark.parametrize("cluster", ["ranking", "custom:", "custom: ", "other:ranking"])
def test_invalid_cluster_is_structured(project, cluster):
    store, _ = project
    result = invoke(store, "prompts", "add", "question", "--cluster", cluster)
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["errors"][0]["code"] == "invalid_input"
    assert data["next_steps"] == ["aivis capabilities"]
    assert not store.load_prompts()


def test_engine_aliases_and_unknown(project):
    store, config = project
    updated = configure_collection(
        config, engines=["google/gemini-2.5-flash", "openai/gpt-4o"], samples_per_prompt=1
    )
    assert {e.id for e in updated.engines.api if e.enabled} == {"gemini-2.5-flash", "gpt-4o"}
    for engine in ["openai/gpt-oss-120b", "anthropic/gpt-4o"]:
        result = invoke(store, "configure", "--engines", engine)
        assert result.exit_code == 1
        assert json.loads(result.stdout)["data"]["engines"]


def test_no_runs_has_actionable_error(project):
    store, _ = project
    for command in [
        ("report",),
        ("report-context", "--out", str(store.project / "context.json")),
        ("extract", "--estimate"),
        ("export", "--format", "json"),
    ]:
        result = invoke(store, *command)
        assert result.exit_code == 1
        assert json.loads(result.stdout)["next_steps"]


def test_partial_selectors_and_coverage(project, tmp_path):
    store, config = project
    rid = make_run(store, config)
    result = json.loads(invoke(store, "report", "--run", "last").stdout)["data"]
    context = build_report_context(store, rid, config)
    assert result["run"]["run_id"] == rid
    assert result["coverage"] == context["coverage"]
    assert result["reportability"] == context["reportability"]
    out = tmp_path / "context.json"
    response = invoke(store, "report-context", "--run", "last", "--out", str(out))
    assert response.exit_code == 0
    assert json.loads(out.read_text())["run"]["run_id"] == rid
    with pytest.raises(StoreError, match=rid):
        store.resolve_run("last-complete")
    assert store.resolve_run(rid) == rid
    assert context["coverage"]["by_engine"][1]["coverage_pct"] == 0


def test_mixed_selectors(project):
    store, config = project
    complete = make_run(store, config, "complete", "2099-01-01-complete")
    assert store.resolve_run("last") == complete
    partial = make_run(store, config, "partial", "2099-01-02-partial")
    assert store.resolve_run("last") == partial
    assert store.resolve_run("last-complete") == complete
    assert store.resolve_run(complete) == complete


def test_views_filters_pagination_and_csv(project):
    store, config = project
    rid = make_run(store, config)
    context = build_report_context(store, rid, config)
    result = inspect_context(context, "metrics", brand="Acme", engine="gpt-4o", cluster="category")
    assert (
        result.rows[0]["mention_rate_pct"] == context["metrics"]["overall"][0]["mention_rate_pct"]
    )
    csv_rows = list(csv.DictReader(io.StringIO(metrics_csv(result))))
    assert csv_rows[0]["mention_rate_pct_n"] == "2"
    assert csv_rows[0]["reportability"] == "directional"
    assert inspect_context(context, "metrics", engine="missing").rows == []
    assert inspect_context(context, "metrics", brand="missing").rows == []
    first = inspect_context(context, "evidence", limit=1)
    second = inspect_context(context, "evidence", limit=1, offset=first.next_offset)
    assert first.rows[0]["evidence_id"] < second.rows[0]["evidence_id"]
    assert second.next_offset is None
    assert (
        inspect_context(context, "evidence", evidence_id=first.rows[0]["evidence_id"]).rows
        == first.rows
    )
    assert inspect_context(context, "evidence", prompt_id="missing").total == 0
    assert inspect_context(context, "prompts", cluster="category").total == 1
    assert inspect_context(context, "engines", engine="gemini-2.5-flash").rows[0]["counts"] == {}
    assert inspect_context(context, "clusters").rows == [{"cluster": "category"}]
    assert inspect_context(context, "methodology").rows[0]["observed_judge_models"] == [
        "offline-judge"
    ]
    with pytest.raises(ValueError, match="exceeds"):
        check_output_size(first, 2048)
    with pytest.raises(ValueError, match="does not support"):
        inspect_context(context, "coverage", brand="Acme")
    result = invoke(store, "report", "--view", "metrics", "--format", "csv")
    assert result.exit_code == 0
    assert len(list(csv.DictReader(io.StringIO(result.stdout)))) == 2
    result = invoke(store, "report", "--view", "evidence", "--max-bytes", "2048")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["errors"][0]["code"] == "invalid_report_view"
    result = invoke(store, "report", "--view", "coverage")
    assert result.exit_code == 0
    assert len(result.stdout.encode()) < 100000


def test_bounded_context_and_historical_config(project, tmp_path):
    store, config = project
    rid = make_run(store, config)
    config.brand.name = "Changed"
    context = write_report_context(store, rid, config, tmp_path / "context.json", evidence_limit=0)
    assert context["evidence"] == []
    assert len(context["evidence_ids"]) == 2
    assert "--evidence-id" in context["evidence_retrieval"]
    assert context["metrics"]["overall"][0]["brand"] == "Acme"
    assert snapshot_data(store, rid, config)["brands"][0]["brand"] == "Acme"


def test_engine_coverage_uses_plan_when_sample_missing(project):
    store, config = project
    prompt, _ = add_prompt(store, "Missing repetitions?", "category")
    run = store.start_run(RunPlan(prompts=1, engines=["gpt-4o"], samples_per_prompt=2), config)
    store.write_sample(
        Sample(
            sample_id=sample_id(run.run_id, prompt.prompt_id, "gpt-4o", 0),
            run_id=run.run_id,
            prompt_id=prompt.prompt_id,
            engine="gpt-4o",
            sample_index=0,
            collected_at=utc_now(),
            collector="edsl",
            status="ok",
            response_text="Acme",
        )
    )
    store.finalize_run(run.run_id)
    context = build_report_context(store, run.run_id, config)
    assert context["coverage"]["by_engine"][0]["coverage_pct"] == 50


def test_invalid_import_does_not_partially_add_prompts(project, tmp_path):
    store, _ = project
    path = tmp_path / "prompts.csv"
    path.write_text("text,cluster\nvalid,category\ninvalid,ranking\n")
    result = invoke(store, "prompts", "import", str(path))
    assert result.exit_code == 1
    assert json.loads(result.stdout)["errors"][0]["code"] == "invalid_input"
    assert store.load_prompts() == []
