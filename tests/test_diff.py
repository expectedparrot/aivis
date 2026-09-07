import json
import shlex

import pytest
from typer.testing import CliRunner

from aivis import cli
from aivis.config import APIEngine, Config, default_config, save_config
from aivis.diff import build_diff, inspect_diff, resolve_comparison
from aivis.extract import ExtractionError, extract_run
from aivis.models import BrandObservation, Prompt, RunPlan, Sample, SampleObservations
from aivis.store import Store, write_json
from aivis.util import prompt_id, sample_id, utc_now


@pytest.fixture
def runs(tmp_path, monkeypatch):
    root = tmp_path / ".aivis"
    root.mkdir()
    store = Store(root)
    store.initialize()
    save_config(root, default_config("Acme", ["Rival"]))
    monkeypatch.setattr(cli, "load_local_env", lambda: {})
    counter = 0

    def create(
        *,
        prompts=None,
        engines=None,
        repetitions=2,
        outcomes=None,
        failures=None,
        missing=None,
        config=None,
        version=1,
        legacy=False,
    ):
        nonlocal counter
        counter += 1
        rid = f"2026-09-{counter:02d}T00-00-00Z-test"
        monkeypatch.setattr("aivis.store.new_run_id", lambda: rid)
        monkeypatch.setattr("aivis.store.utc_now", lambda: f"2026-09-{counter:02d}T00:00:00Z")
        config = (config or default_config("Acme", ["Rival"])).model_copy(deep=True)
        engines = engines or ["gpt-4o"]
        config.engines.api = [APIEngine(id=engine) for engine in engines]
        config.sampling.runs_per_prompt = repetitions
        prompts = prompts or [("Best supplier?", "category")]
        documents = [
            Prompt(prompt_id=prompt_id(text), text=text, cluster=cluster, created_at=utc_now())
            for text, cluster in prompts
        ]
        store.write_prompts(documents)
        run = store.start_run(
            RunPlan(prompts=len(documents), engines=engines, samples_per_prompt=repetitions),
            config,
            prompts=documents,
        )
        observations = {}
        for prompt in documents:
            for engine in engines:
                for index in range(repetitions):
                    key = (prompt.text, engine, index)
                    sid = sample_id(rid, prompt.prompt_id, engine, index)
                    status = "error" if key in (failures or set()) else "ok"
                    sample = Sample(
                        sample_id=sid,
                        run_id=rid,
                        prompt_id=prompt.prompt_id,
                        engine=engine,
                        sample_index=index,
                        collected_at=utc_now(),
                        collector="edsl",
                        status=status,
                        response_text=f"Synthetic evidence: {rid} {prompt.text} {engine} {index}",
                    )
                    store.write_sample(sample)
                    if key in (missing or set()) or status != "ok":
                        continue
                    framing = (outcomes or {}).get(key, {"Acme": "recommended"})
                    observations[sid] = SampleObservations(
                        sample_id=sid,
                        judge_version=version,
                        judge_model=config.judge.model,
                        extracted_at=utc_now(),
                        brands=[
                            BrandObservation(
                                brand=brand.name,
                                mentioned=brand.name in framing,
                                framing=framing.get(brand.name, "not_mentioned"),
                                first_position=1 if brand.name in framing else None,
                            )
                            for brand in config.tracked_brands
                        ],
                    )
        store.finalize_run(rid)
        try:
            extract_run(
                store, rid, config, version=version, judge=lambda samples, cfg: observations
            )
        except ExtractionError:
            assert missing
        if legacy:
            write_json(
                store.runs / rid / "run.json",
                run.model_copy(
                    update={
                        "prompt_snapshot": None,
                        "status": "complete",
                    }
                ),
            )
        return rid

    return store, create


def metric(payload, *, scope="overall", brand="Acme", name="mention_rate_pct", engine=None):
    return next(
        row
        for row in payload["metrics"]
        if row["scope"] == scope
        and row["brand"] == brand
        and row["metric"] == name
        and row["engine"] == engine
    )


def rival_outcomes(engine="gpt-4o", prompt="Best supplier?", repetitions=2):
    return {(prompt, engine, index): {"Rival": "recommended"} for index in range(repetitions)}


def test_comparable_changes_gaps_and_exact_evidence_are_read_only(runs):
    store, create = runs
    old, new = create(), create(outcomes=rival_outcomes())
    original = {p: p.read_bytes() for p in store.data.rglob("*.json")}
    result = build_diff(store, old, new)
    assert result["comparability"]["status"] == "comparable"
    assert result["coverage"]["matched_successful_samples"] == 2
    row = metric(result)
    assert row["before"] == {"value": 100, "n": 2, "small_sample": True}
    assert row["after"]["value"] == 0
    assert row["delta_pp"] == -100
    assert metric(result, name="recommendation_rate_pct")["delta_pp"] == -100
    assert metric(result, name="share_of_voice_pct")["delta_pp"] == -100
    assert result["prompts"][0]["mention_rate"]["delta_pp"] == -100
    gap = result["gaps"][0]
    assert (gap["competitor"], gap["gap_samples"], gap["successful_samples"]) == ("Rival", 2, 2)
    assert gap["focal_mentions"] == 0
    assert gap["competitor_recommendations"] == 2
    evidence_id = gap["evidence_ids"][0]
    evidence = inspect_diff(result, "evidence", evidence_id=evidence_id).rows[0]
    sample = next(s for s in store.iter_samples(new) if s.sample_id == evidence["sample_id"])
    assert evidence["exact_response_excerpt"] == sample.response_text
    command = shlex.split(evidence["retrieval_command"])
    response = CliRunner().invoke(cli.app, command[1:])
    assert response.exit_code == 0, response.stdout
    assert json.loads(response.stdout)["data"]["rows"][0] == evidence
    assert {p: p.read_bytes() for p in store.data.rglob("*.json")} == original


def test_removed_engine_does_not_create_a_visibility_gain(runs):
    store, create = runs
    old = create(
        engines=["gpt-4o", "gemini-2.5-flash"], outcomes=rival_outcomes("gemini-2.5-flash")
    )
    new = create()
    result = build_diff(store, old, new)
    assert metric(result)["delta_pp"] == 0
    assert metric(result)["before"]["value"] == 100
    assert result["coverage"]["excluded_before_samples"] == 2
    assert result["comparability"]["status"] == "directional"


def test_summary_surfaces_engine_changes_and_gaps_on_new_prompts(runs):
    store, create = runs
    engines = ["gpt-4o", "gemini-2.5-flash"]
    old = create(engines=engines)
    new = create(
        engines=engines,
        prompts=[("Best supplier?", "category"), ("New question", "use_case")],
        outcomes={**rival_outcomes(), **rival_outcomes(prompt="New question")},
    )
    payload = build_diff(store, old, new)
    summary = inspect_diff(payload).rows[0]
    assert any(
        row["scope"] == "engine" and row["delta_pp"] == -100 for row in summary["largest_changes"]
    )
    assert any(row["prompt"] == "New question" for row in summary["current_competitive_gaps"])
    assert metric(payload)["after"]["n"] == 4


def test_version_pinned_evidence_and_metrics_survive_reextraction(runs):
    store, create = runs
    old, new = create(), create(outcomes=rival_outcomes())
    payload = build_diff(store, old, new)
    evidence = next(row for row in payload["evidence"] if row["side"] == "after")
    config = Config.model_validate(store.load_run(new).config_snapshot)

    def revised_judge(samples, cfg):
        return {
            s.sample_id: SampleObservations(
                sample_id=s.sample_id,
                judge_version=2,
                judge_model=cfg.judge.model,
                extracted_at=utc_now(),
                brands=[
                    BrandObservation(brand="Acme", mentioned=True, framing="recommended"),
                    BrandObservation(brand="Rival", mentioned=False, framing="not_mentioned"),
                ],
            )
            for s in samples
        }

    extract_run(store, new, config, version=2, judge=revised_judge)
    assert metric(build_diff(store, old, new))["delta_pp"] == 0
    assert metric(build_diff(store, old, new, after_version=1))["delta_pp"] == -100
    result = CliRunner().invoke(cli.app, shlex.split(evidence["retrieval_command"])[1:])
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["data"]["rows"][0] == evidence


def test_repetition_counts_match_only_common_slots(runs):
    store, create = runs
    old = create(
        repetitions=4,
        outcomes={
            ("Best supplier?", "gpt-4o", 2): {"Rival": "recommended"},
            ("Best supplier?", "gpt-4o", 3): {"Rival": "recommended"},
        },
    )
    result = build_diff(store, old, create())
    assert metric(result)["delta_pp"] == 0
    assert result["coverage"]["matched_successful_samples"] == 2
    assert result["coverage"]["before"]["planned_samples"] == 4


def test_failed_collection_units_are_excluded_on_both_sides(runs):
    store, create = runs
    old = create(outcomes={("Best supplier?", "gpt-4o", 1): {"Rival": "recommended"}})
    new = create(failures={("Best supplier?", "gpt-4o", 1)})
    result = build_diff(store, old, new)
    assert metric(result)["before"]["n"] == 1
    assert metric(result)["delta_pp"] == 0
    assert result["coverage"]["matched_successful_samples"] == 1
    assert result["coverage"]["after"]["counts"]["error"] == 1


def test_missing_judgment_withholds_affected_slices_and_gaps(runs):
    store, create = runs
    engines = ["gpt-4o", "gemini-2.5-flash"]
    old = create(engines=engines)
    new = create(
        engines=engines, missing={("Best supplier?", "gpt-4o", 1)}, outcomes=rival_outcomes()
    )
    result = build_diff(store, old, new)
    assert metric(result)["delta_pp"] is None
    assert metric(result)["after"]["value"] is None
    assert metric(result, scope="engine", engine="gemini-2.5-flash")["delta_pp"] == 0
    assert result["coverage"]["current_gap_groups_withheld"] == 1
    assert result["gaps"] == []


@pytest.mark.parametrize("change", ["judge", "brands", "aliases", "temperature", "max_tokens", "remote", "cache"])
def test_measurement_changes_suppress_deltas(runs, change):
    store, create = runs
    old = create()
    config = default_config("Acme", ["Rival"])
    if change == "judge":
        config.judge.model = "different-judge"
    elif change == "brands":
        config = default_config("Acme", ["Rival", "Third"])
    elif change == "aliases":
        config.brand.aliases = ["AC"]
    elif change == "temperature":
        config.sampling.temperature = 0.3
    elif change == "max_tokens":
        config.sampling.max_tokens = 8192
    elif change == "remote":
        config.collection.remote = False
    else:
        config.collection.api_cache = True
    new = create(config=config, outcomes=rival_outcomes())
    result = build_diff(store, old, new)
    assert result["comparability"]["status"] == "incompatible"
    assert all(row["delta_pp"] is None for row in result["metrics"])
    assert metric(result)["after"]["value"] == 0
    assert result["gaps"][0]["gap_samples"] == 2
    assert inspect_diff(result).rows[0]["largest_changes"] == []


def test_version_label_change_with_identical_method_is_qualified(runs):
    store, create = runs
    old, new = create(), create(version=2)
    result = build_diff(store, old, new)
    assert result["comparability"]["status"] == "directional"
    assert metric(result)["delta_pp"] == 0
    with pytest.raises(ValueError, match="does not exist"):
        build_diff(store, old, new, before_version=9)


def test_legacy_metadata_is_not_silently_treated_as_comparable(runs, monkeypatch):
    store, create = runs
    old, new = create(), create()
    load = store.load_extraction
    monkeypatch.setattr(
        store, "load_extraction", lambda rid, version: None if rid == old else load(rid, version)
    )
    result = build_diff(store, old, new)
    assert result["comparability"]["status"] == "incompatible"
    assert metric(result)["delta_pp"] is None
    legacy = create(legacy=True)
    result = build_diff(store, old, legacy)
    assert result["comparability"]["status"] == "no_overlap"
    assert result["coverage"]["after"]["run_planned_samples"] == 2
    assert not result["coverage"]["after"]["prompt_snapshot_available"]


def test_reclassified_prompts_are_excluded_but_new_gaps_remain_visible(runs):
    store, create = runs
    old = create()
    new = create(prompts=[("Best supplier?", "comparison")], outcomes=rival_outcomes())
    result = build_diff(store, old, new)
    assert result["comparability"]["status"] == "no_overlap"
    assert result["coverage"]["reclassified_prompts"] == 1
    assert result["metrics"] == []
    assert result["gaps"][0]["cluster"] == "comparison"


def test_gap_definition_and_minimum_repetition_support(runs):
    store, create = runs
    old = create()
    new = create(
        outcomes={
            ("Best supplier?", "gpt-4o", 0): {"Acme": "negative", "Rival": "recommended"},
            ("Best supplier?", "gpt-4o", 1): {"Acme": "neutral", "Rival": "recommended"},
        }
    )
    assert build_diff(store, old, new)["gaps"] == []
    gap = build_diff(store, old, new, min_gap_samples=1)["gaps"][0]
    assert gap["gap_samples"] == 1 and gap["gap_rate_pct"] == 50
    assert gap["focal_mentions"] == 2 and gap["competitor_recommendations"] == 2


def test_filters_pagination_and_output_budget(runs):
    store, create = runs
    prompts = [("Best supplier?", "category"), ("Compare options", "comparison")]
    engines = ["gpt-4o", "gemini-2.5-flash"]
    old, new = create(prompts=prompts, engines=engines), create(prompts=prompts, engines=engines)
    full = build_diff(store, old, new)
    first = inspect_diff(full, "metrics", limit=1)
    second = inspect_diff(full, "metrics", limit=1, offset=first.next_offset)
    assert first.rows != second.rows
    assert inspect_diff(full, "metrics", offset=10000).rows == []
    assert build_diff(store, old, new, prompt_id="unknown")["metrics"] == []
    selected = build_diff(store, old, new, engine="gpt-4o", cluster="comparison", brand="Rival")
    assert selected["coverage"]["matched_successful_samples"] == 2
    assert {row["brand"] for row in selected["metrics"]} == {"Rival"}
    assert all(row["cluster"] == "comparison" for row in selected["evidence"])
    with pytest.raises(ValueError, match="exceeds"):
        inspect_diff(full, "evidence", max_bytes=2048)
    with pytest.raises(ValueError, match="requires"):
        inspect_diff(full, "metrics", evidence_id="sample:unknown")
    assert full == build_diff(store, old, new)


def test_run_selection_and_cli_defaults(runs):
    store, create = runs
    old, new = create(), create()
    partial = create(failures={("Best supplier?", "gpt-4o", 1)})
    assert resolve_comparison(store, None, "last-complete") == (old, new)
    assert resolve_comparison(store, None, "last") == (new, partial)
    with pytest.raises(ValueError, match="earlier complete"):
        resolve_comparison(store, None, old)
    with pytest.raises(ValueError, match="different"):
        resolve_comparison(store, old, old)
    result = CliRunner().invoke(cli.app, ["--project", str(store.project), "diff"])
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["data"]["to_run"] == new


def test_cli_errors_human_summary_and_discovery(runs):
    store, create = runs
    runner = CliRunner()
    args = ["--project", str(store.project)]
    result = runner.invoke(cli.app, args + ["diff"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["errors"][0]["code"] == "invalid_comparison"
    create()
    create(outcomes=rival_outcomes())
    for extra in (["--view", "unknown"], ["--brand", "Acme"], ["--max-bytes", "2048"]):
        result = runner.invoke(cli.app, args + ["diff", *extra])
        assert result.exit_code == 1
        assert json.loads(result.stdout)["errors"][0]["code"] == "invalid_comparison"
    result = runner.invoke(cli.app, args + ["--human", "diff"])
    assert result.exit_code == 0, result.stdout
    assert "Current competitive gaps" in result.stdout
    assert "Prompts with the largest changes" in result.stdout
    result = runner.invoke(cli.app, ["capabilities"])
    assert "gaps" in json.loads(result.stdout)["data"]["diff_views"]
