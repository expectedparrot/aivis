import json
import sys
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from aivis import cli
from aivis.config import APIEngine, configure_collection, default_config, save_config
from aivis.extract import ExtractionError, _edsl_judge, assemble_observations, extract_run
from aivis.inspection import inspect_context
from aivis.metrics import (
    avg_first_position,
    citation_influence,
    mention_rate,
    rec_given_mention,
    recommendation_rate,
    sentiment_mix,
    share_of_voice,
)
from aivis.models import RunPlan, Sample
from aivis.prompts import add_prompt, retire_prompt
from aivis.report import snapshot_data
from aivis.report_context import build_report_context
from aivis.store import Store, write_json
from aivis.util import config_hash, sample_id, utc_now


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / ".aivis"
    root.mkdir()
    store = Store(root)
    store.initialize()
    config = configure_collection(
        default_config("Acme", ["Rival"]), engines=["gpt-4o"], samples_per_prompt=2
    )
    save_config(root, config)
    prompt, _ = add_prompt(store, "Recommend a supplier", "category")
    monkeypatch.setattr(cli, "load_local_env", lambda: {})
    return store, config, prompt


def seed(project):
    store, config, prompt = project
    run = store.start_run(RunPlan(prompts=1, engines=["gpt-4o"], samples_per_prompt=2), config)
    samples = []
    for index in range(2):
        sample = Sample(
            sample_id=sample_id(run.run_id, prompt.prompt_id, "gpt-4o", index),
            run_id=run.run_id,
            prompt_id=prompt.prompt_id,
            engine="gpt-4o",
            sample_index=index,
            collected_at=utc_now(),
            collector="edsl",
            status="ok",
            response_text="Acme is recommended.",
        )
        store.write_sample(sample)
        samples.append(sample)
    store.finalize_run(run.run_id)
    return run.run_id, samples


def observation(sample, config):
    return assemble_observations(
        sample,
        config,
        {"mentioned": ["Acme"], "mention_order": ["Acme"], "cited_domains": []},
        {"Acme": "recommended"},
    )


def fake_edsl(monkeypatch, first=None, framing=None, collection=None):
    fake = MagicMock()
    fake.Survey.return_value.by.return_value.by.return_value.run.return_value.to_dicts.return_value = (
        first or []
    )
    fake.QuestionMultipleChoice.return_value.by.return_value.by.return_value.run.return_value.to_dicts.return_value = (
        framing or []
    )
    fake.QuestionFreeText.return_value.by.return_value.by.return_value.run.return_value.to_dicts.return_value = (
        collection or []
    )
    monkeypatch.setitem(sys.modules, "edsl", fake)
    return fake


@pytest.mark.parametrize("bad", [None, {}, {"mentioned": None}, {"mentioned": "Acme"}])
def test_missing_judge_answers_remain_retryable(project, monkeypatch, bad):
    store, config, _ = project
    rid, samples = seed(project)
    first = [] if bad is None else [{"sample_id": samples[0].sample_id, **bad}]
    fake_edsl(monkeypatch, first=first)
    with pytest.raises(ExtractionError, match="incomplete"):
        extract_run(store, rid, config)
    assert store.load_observations(rid) == []
    assert len(store.missing_observations(rid, 1)) == 2
    assert len(store.load_extraction(rid, 1).failures) == 2


@pytest.mark.parametrize("framing", [None, "", "unclear", -1, 3, True])
def test_missing_framing_does_not_become_neutral(project, monkeypatch, framing):
    _, config, _ = project
    _, samples = seed(project)
    sid = samples[0].sample_id
    fake_edsl(
        monkeypatch,
        first=[
            {
                "sample_id": sid,
                "mentioned": ["Acme"],
                "mention_order": ["Acme"],
                "cited_domains": [],
            }
        ],
        framing=[{"sample_id": sid, "brand": "Acme", "framing": framing}],
    )
    assert _edsl_judge(samples, config) == {}


def test_explicit_absence_is_a_valid_measurement(project, monkeypatch):
    _, config, _ = project
    _, samples = seed(project)
    fake_edsl(
        monkeypatch,
        first=[
            {
                "sample_id": samples[0].sample_id,
                "mentioned": ["None of these"],
                "mention_order": [],
                "cited_domains": [],
            }
        ],
    )
    outputs = _edsl_judge(samples, config)
    assert list(outputs) == [samples[0].sample_id]
    assert all(not brand.mentioned for brand in outputs[samples[0].sample_id].brands)


@pytest.mark.parametrize("code,valid", [(0, True), (-1, False), (3, False), (True, False)])
def test_remote_numeric_framing_codes_are_decoded_strictly(project, monkeypatch, code, valid):
    _, config, _ = project
    _, samples = seed(project)
    sid = samples[0].sample_id
    fake_edsl(monkeypatch, first=[{
        "sample_id": sid, "mention_order": ["Acme"],
        "cited_domains": [],
    }], framing=[{"sample_id": sid, "brand": "Acme", "framing": code}])
    outputs = _edsl_judge(samples, config)
    assert (sid in outputs) is valid
    if valid:
        assert outputs[sid].brands[0].framing == "recommended"


def test_successful_two_pass_judgment_and_framing_failure(project, monkeypatch):
    _, config, _ = project
    _, samples = seed(project)
    first = [
        {
            "sample_id": samples[0].sample_id,
            "mentioned": ["Acme"],
            "mention_order": ["Acme"],
            "cited_domains": [],
        },
        {
            "sample_id": samples[1].sample_id,
            "mentioned": ["None of these"],
            "mention_order": [],
            "cited_domains": [],
        },
    ]
    fake = fake_edsl(
        monkeypatch,
        first=first,
        framing=[
            {
                "sample_id": samples[0].sample_id,
                "brand": "Acme",
                "framing": "Recommended — presented as the answer or a top choice",
            }
        ],
    )
    outputs = _edsl_judge(samples, config)
    assert len(outputs) == 2
    assert outputs[samples[0].sample_id].brands[0].framing == "recommended"
    fake.QuestionMultipleChoice.return_value.by.return_value.by.return_value.run.side_effect = (
        RuntimeError("offline failure")
    )
    assert list(_edsl_judge(samples, config)) == [samples[1].sample_id]


def test_judge_execution_failure_is_recorded_without_exception_contents(project, monkeypatch):
    store, config, _ = project
    rid, _ = seed(project)
    fake = fake_edsl(monkeypatch)
    fake.Survey.return_value.by.return_value.by.return_value.run.side_effect = RuntimeError(
        "synthetic private provider detail"
    )
    with pytest.raises(ExtractionError, match="Judge execution failed") as exc:
        extract_run(store, rid, config)
    assert "private" not in str(exc.value)
    manifest = store.load_extraction(rid, 1)
    assert set(manifest.failures.values()) == {"Judge execution failed"}


def test_legacy_extraction_requires_new_version(project):
    store, config, _ = project
    rid, samples = seed(project)
    store.write_observations(rid, "gpt-4o", observation(samples[0], config))
    with pytest.raises(ExtractionError, match="Legacy observations"):
        extract_run(store, rid, config, judge=lambda rows, cfg: {})
    assert len(store.load_observations(rid, 1)) == 1


def test_old_prompt_implementation_requires_new_observation_version(project):
    store, config, _ = project
    rid, samples = seed(project)
    extract_run(store, rid, config, judge=lambda rows, cfg: {
        s.sample_id: observation(s, cfg) for s in rows
    })
    manifest = store.load_extraction(rid, 1)
    manifest.implementation = "strict-v1"
    manifest.method_hash = config_hash({
        "brands": [b.model_dump(mode="json") for b in config.tracked_brands],
        "judge_model": config.judge.model,
        "implementation": "strict-v1",
    })
    store.write_extraction(rid, manifest)
    with pytest.raises(ExtractionError, match="new --judge-version"):
        extract_run(store, rid, config, judge=lambda rows, cfg: {})
    assert len(store.load_observations(rid, 1)) == len(samples)


def test_retry_preserves_successful_observations_and_finalized_samples(project):
    store, config, _ = project
    rid, samples = seed(project)
    original = {p: p.read_bytes() for p in (store.runs / rid / "samples").rglob("*.json")}
    with pytest.raises(ExtractionError):
        extract_run(
            store,
            rid,
            config,
            judge=lambda rows, cfg: {samples[0].sample_id: observation(samples[0], cfg)},
        )
    path = store.runs / rid / "observations/v1/gpt-4o" / f"{samples[0].sample_id}.json"
    saved = path.read_bytes()
    received = []

    def retry(rows, cfg):
        received.extend(s.sample_id for s in rows)
        return {s.sample_id: observation(s, cfg) for s in rows}

    assert extract_run(store, rid, config, judge=retry) == 1
    assert received == [samples[1].sample_id]
    assert path.read_bytes() == saved
    assert all(p.read_bytes() == data for p, data in original.items())
    assert store.load_extraction(rid, 1).failures == {}
    assert extract_run(store, rid, config, judge=retry) == 0
    assert store.fsck() == []


def test_method_changes_require_new_version(project):
    store, config, _ = project
    rid, _ = seed(project)

    def judge(rows, cfg):
        return {s.sample_id: observation(s, cfg) for s in rows}

    extract_run(store, rid, config, judge=judge)
    config.judge.model = "different-judge"
    with pytest.raises(ExtractionError, match="new --judge-version"):
        extract_run(store, rid, config, judge=judge)
    assert extract_run(store, rid, config, version=2, judge=judge) == 2
    assert len(store.load_observations(rid, 1)) == 2
    assert len(store.load_observations(rid, 2)) == 2
    context = build_report_context(store, rid, config)
    assert context["methodology"]["judge_model"] == "different-judge"


def test_incomplete_new_version_does_not_blend_previous_judgments(project):
    store, config, _ = project
    rid, samples = seed(project)

    def judge(rows, cfg):
        return {s.sample_id: observation(s, cfg) for s in rows}

    extract_run(store, rid, config, judge=judge)
    with pytest.raises(ExtractionError):
        extract_run(
            store,
            rid,
            config,
            version=2,
            judge=lambda rows, cfg: {samples[0].sample_id: observation(samples[0], cfg)},
        )
    context = build_report_context(store, rid, config)
    assert context["methodology"]["judge_version"] == 2
    assert context["metrics"]["overall"][0]["mention_rate_pct"]["value"] is None
    assert len(store.load_observations(rid, 1)) == 2


def test_extraction_metadata_is_checked_by_doctor(project):
    store, config, _ = project
    rid, _ = seed(project)
    with pytest.raises(ExtractionError):
        extract_run(store, rid, config, judge=lambda rows, cfg: {})
    path = store.runs / rid / "observations/v1/extraction.json"
    path.write_text("broken fixture")
    assert any(str(path) in error for error in store.fsck())


@pytest.mark.parametrize(
    "metric",
    [mention_rate, recommendation_rate, rec_given_mention, share_of_voice, avg_first_position],
)
def test_incomplete_judgment_withholds_metrics(project, metric):
    _, config, _ = project
    _, samples = seed(project)
    observations = [observation(samples[0], config)]
    assert metric(samples, observations, "Acme").value is None
    assert metric(samples[:1], observations, "Acme").value is not None
    assert all(m.value is None for m in sentiment_mix(samples, observations, "Acme").values())
    assert citation_influence(samples, observations, "Acme") == {}


def test_context_and_snapshot_agree_on_incomplete_extraction(project):
    store, config, _ = project
    rid, samples = seed(project)
    store.write_observations(rid, "gpt-4o", observation(samples[0], config))
    context = build_report_context(store, rid, config)
    metric = inspect_context(context, "metrics").rows[0]["mention_rate_pct"]
    assert metric == {"value": None, "n": 2, "small_sample": True}
    assert snapshot_data(store, rid, config)["brands"][0]["mention_rate"] == {"value": None, "n": 2}
    assert context["coverage"]["missing_observations"] == 1
    assert context["reportability"]["status"] == "directional"


def test_prompt_snapshot_survives_reclassification(project):
    store, config, prompt = project
    rid, samples = seed(project)
    store.write_observations(rid, "gpt-4o", observation(samples[0], config))
    before = build_report_context(store, rid, config)
    retire_prompt(store, prompt.prompt_id)
    add_prompt(store, prompt.text, "comparison")
    add_prompt(store, "A later prompt", "custom:later")
    after = build_report_context(store, rid, config)
    assert before == after
    assert after["evidence"][0]["cluster"] == "category"


def test_legacy_run_reports_prompt_metadata_limit(project):
    store, config, _ = project
    rid, _ = seed(project)
    record = store.load_run(rid).model_dump(mode="json")
    record.pop("prompt_snapshot")
    write_json(store.runs / rid / "run.json", record)
    context = build_report_context(store, rid, config)
    assert context["methodology"]["prompt_metadata_source"] == "current_library"
    assert any("no prompt snapshot" in reason for reason in context["reportability"]["reasons"])


@pytest.mark.parametrize("successful", [0, 1, 2])
def test_collection_exit_policy_and_selected_prompt_snapshot(project, monkeypatch, successful):
    store, _, prompt = project
    add_prompt(store, "Excluded question", "comparison")
    fake = fake_edsl(
        monkeypatch,
        collection=[
            {
                "scenario.prompt_id": prompt.prompt_id,
                "model.model": "gpt-4o",
                "scenario.sample_index": index,
                "answer.response": "Acme",
            }
            for index in range(successful)
        ],
    )
    result = CliRunner().invoke(
        cli.app,
        [
            "--project",
            str(store.project),
            "run",
            "--cluster",
            "category",
            "--no-extract",
        ],
    )
    assert result.exit_code == (0 if successful == 2 else 1)
    payload = json.loads(result.stdout)
    assert payload["status"] == ("ok" if successful == 2 else "error")
    assert payload["data"]["run"]["counts"]["ok"] == successful
    assert len(payload["data"]["run"]["prompt_snapshot"]) == 1
    assert payload["data"]["extraction_status"] == "skipped"
    options = fake.QuestionFreeText.return_value.by.return_value.by.return_value.run.call_args.kwargs
    assert options["fresh"] is True
    assert options["disable_remote_cache"] is True
    assert options["remote_inference_results_visibility"] == "private"


def test_named_engine_maps_remote_model_and_records_output_cutoff(project, monkeypatch):
    store, config, prompt = project
    config.engines.api = [APIEngine(id="llama", model="meta-llama/test", service="deep_infra")]
    config.sampling.max_tokens = 8192
    config.sampling.runs_per_prompt = 1
    save_config(store.project, config)
    fake = fake_edsl(monkeypatch, collection=[{
        "prompt_id": prompt.prompt_id, "model": "meta-llama/test", "sample_index": 0,
        "response": "Acme", "response_raw_model_response": {
            "choices": [{"finish_reason": "length"}], "unrelated": "not retained",
        },
    }])
    result = CliRunner().invoke(cli.app, ["--project", str(store.project), "run", "--no-extract"])
    assert result.exit_code == 0
    fake.Model.assert_called_once_with("meta-llama/test", service_name="deep_infra", max_tokens=8192)
    run = store.list_runs()[-1]
    row = list(store.iter_samples(run.run_id))[0]
    assert row.engine == "llama" and row.output_truncated
    assert row.finish_reasons == ["length"]
    context = build_report_context(store, run.run_id, config)
    assert context["coverage"]["output_truncated"] == 1


def test_extraction_failure_has_structured_cli_recovery(project, monkeypatch):
    store, _, prompt = project
    fake_edsl(
        monkeypatch,
        collection=[
            {
                "prompt_id": prompt.prompt_id,
                "model": "gpt-4o",
                "sample_index": index,
                "response": "Acme",
            }
            for index in range(2)
        ],
    )
    runner = CliRunner()
    result = runner.invoke(cli.app, ["--project", str(store.project), "run"])
    payload = json.loads(result.stdout)
    assert result.exit_code == 1
    assert payload["data"]["run"]["status"] == "complete"
    assert payload["data"]["extraction_status"] == "failed"
    assert payload["errors"][0]["code"] == "extraction_failed"
    retry = runner.invoke(cli.app, ["--project", str(store.project), "extract"])
    assert retry.exit_code == 1
    assert json.loads(retry.stdout)["errors"][0]["code"] == "extraction_failed"


@pytest.mark.parametrize("skip, expected", [(False, 4), (True, 0)])
def test_dry_run_counts_judge_questions(project, skip, expected):
    store, _, _ = project
    args = ["--project", str(store.project), "run", "--dry-run"]
    if skip:
        args.append("--no-extract")
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"]["judge_first_pass_calls"] == expected
    assert store.list_runs() == []
