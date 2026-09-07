from __future__ import annotations

import logging
from typing import Any, Callable

from .config import Config
from .edsl_support import make_model
from .models import BrandObservation, ExtractionManifest, Sample, SampleObservations
from .store import Store
from .util import config_hash, normalize_domain, utc_now

log = logging.getLogger(__name__)
EXTRACTION_IMPLEMENTATION = "ordered-v1"
FIRST_PASS_QUESTIONS = 2
FRAMING_OPTIONS = [
    "Recommended — presented as the answer or a top choice",
    "Neutral mention — named without endorsement",
    "Negative — criticized, cautioned against, or unfavorably compared",
]


def _choice_label(value: Any, options: list[str]) -> str | None:
    """EP may return choice codes while other EDSL versions return option text."""
    if type(value) is int:
        return options[value] if 0 <= value < len(options) else None
    return value if isinstance(value, str) else None


class ExtractionError(RuntimeError):
    """Incomplete extraction; successful observations have been preserved."""


def _validate_first(first: dict[str, Any], config: Config) -> None:
    for key in ("mentioned", "mention_order", "cited_domains"):
        if not isinstance(first.get(key), list) or any(
            not isinstance(value, str) for value in first[key]
        ):
            raise ValueError(f"Missing or invalid judge answer: {key}")
    names = {_canonical(value, config) for value in first["mentioned"] if value != "None of these"}
    order = [_canonical(value, config) for value in first["mention_order"]]
    if (
        None in names
        or None in order
        or set(order) != names
        or len(order) != len(set(order))
        or ("None of these" in first["mentioned"] and names)
    ):
        raise ValueError("Inconsistent judge mention answers")


def _canonical(value: str, config: Config) -> str | None:
    cleaned = value.split(" (aka ", 1)[0].strip().casefold()
    for brand in config.tracked_brands:
        if cleaned in {brand.name.casefold(), *(alias.casefold() for alias in brand.aliases)}:
            return brand.name
    log.debug("Unmapped judge brand: %s", value)
    return None


def assemble_observations(
    sample: Sample,
    config: Config,
    first: dict[str, Any],
    framings: dict[str, str],
    version: int | None = None,
) -> SampleObservations:
    _validate_first(first, config)
    mentioned = {_canonical(str(value), config) for value in (first.get("mentioned") or [])}
    mentioned.discard(None)
    order = []
    for value in first.get("mention_order") or []:
        canonical = _canonical(str(value), config)
        if canonical and canonical not in order:
            order.append(canonical)
    brands = []
    for brand in config.tracked_brands:
        is_mentioned = brand.name in mentioned
        raw = str(framings.get(brand.name) or "").lower()
        if is_mentioned and not any(
            raw == kind or raw.startswith(kind + " ")
            for kind in ("recommended", "neutral", "negative")
        ):
            raise ValueError("Missing or invalid judge framing")
        framing = (
            "recommended"
            if raw.startswith("recommended")
            else "negative"
            if raw.startswith("negative")
            else "neutral"
        )
        brands.append(
            BrandObservation(
                brand=brand.name,
                mentioned=is_mentioned,
                framing=framing if is_mentioned else "not_mentioned",
                first_position=order.index(brand.name) + 1 if brand.name in order else None,
            )
        )
    domains = [normalize_domain(str(value)) for value in first.get("cited_domains") or []]
    return SampleObservations(
        sample_id=sample.sample_id,
        judge_version=version or config.judge.version,
        judge_model=config.judge.model,
        extracted_at=utc_now(),
        brands=brands,
        judged_domains=sorted({x for x in domains if x}),
    )


def _edsl_judge(samples: list[Sample], config: Config) -> dict[str, SampleObservations]:
    try:
        from edsl import (
            Model,
            QuestionList,
            QuestionMultipleChoice,
            Scenario,
            ScenarioList,
            Survey,
        )
    except ImportError as exc:
        raise RuntimeError("EDSL is required for extraction") from exc
    displays = [brand.render() for brand in config.tracked_brands]
    scenarios = ScenarioList(
        [Scenario({"sample_id": s.sample_id, "response": s.response_text or ""}) for s in samples]
    )
    survey = Survey(
        [
            QuestionList(
                question_name="mention_order",
                question_text=(
                    "List only tracked brands that actually appear inside <response>, "
                    "in first-appearance order using canonical names. Include passing mentions "
                    "and comparisons, even without endorsement. Do not list a brand merely "
                    "because it appears in the tracked-brand reference list."
                    "\nTracked brands: "
                    + "; ".join(displays)
                    + "\n<response>\n{{ scenario.response }}\n</response>"
                ),
                include_comment=False,
            ),
            QuestionList(
                question_name="cited_domains",
                question_text="List website domains cited, linked, or named as sources; empty list if none.\n\nRESPONSE:\n{{ scenario.response }}",
                include_comment=False,
            ),
        ]
    )
    run_options = {
        "cache": config.collection.judge_cache,
        "fresh": not config.collection.judge_cache,
        "disable_remote_cache": not config.collection.judge_cache,
        "remote_inference_results_visibility": "private",
    }
    if config.collection.remote:
        run_options["offload_execution"] = True
    else:
        run_options["disable_remote_inference"] = True
    results = survey.by(scenarios).by(make_model(Model, config.judge.model)).run(**run_options)
    first_by_id: dict[str, dict[str, Any]] = {}
    for row in results.to_dicts():
        sid = row.get("scenario.sample_id") or row.get("sample_id")
        first = {
            key: row.get(f"answer.{key}", row.get(key))
            for key in ("mention_order", "cited_domains")
        }
        # One authoritative ordered list defines both membership and position.
        first["mentioned"] = first["mention_order"]
        try:
            if any(row.get(f"error.{key}") for key in ("mention_order", "cited_domains")):
                continue
            _validate_first(first, config)
        except ValueError:
            continue
        first_by_id[sid] = first
    framing_scenarios = []
    for sample in samples:
        first = first_by_id.get(sample.sample_id, {})
        names = {_canonical(str(x), config) for x in first.get("mentioned") or []}
        for name in sorted(names - {None}):
            framing_scenarios.append(
                {
                    "sample_id": sample.sample_id,
                    "response": sample.response_text or "",
                    "brand": name,
                }
            )
    framing_by_id: dict[str, dict[str, str]] = {}
    if framing_scenarios:
        question = QuestionMultipleChoice(
            question_name="framing",
            question_text="How is {{ scenario.brand }} framed?\n\nRESPONSE:\n{{ scenario.response }}",
            question_options=FRAMING_OPTIONS,
            use_code=True,
            include_comment=False,
        )
        try:
            results2 = (
                question.by(ScenarioList([Scenario(item) for item in framing_scenarios]))
                .by(make_model(Model, config.judge.model))
                .run(**run_options)
            )
            framing_rows = results2.to_dicts()
        except Exception:
            framing_rows = []
        for row in framing_rows:
            if row.get("error.framing"):
                continue
            sid = row.get("scenario.sample_id") or row.get("sample_id")
            name = row.get("scenario.brand") or row.get("brand")
            framing_by_id.setdefault(sid, {})[name] = _choice_label(
                row.get("answer.framing", row.get("framing")), FRAMING_OPTIONS
            )
    outputs = {}
    for sample in samples:
        try:
            outputs[sample.sample_id] = assemble_observations(
                sample,
                config,
                first_by_id.get(sample.sample_id, {}),
                framing_by_id.get(sample.sample_id, {}),
            )
        except ValueError:
            continue
    return outputs


def extract_run(
    store: Store,
    run_id: str,
    config: Config,
    version: int | None = None,
    judge: Callable[[list[Sample], Config], dict[str, SampleObservations]] | None = None,
) -> int:
    version = version or config.judge.version
    method_hash = config_hash(
        {
            "brands": [brand.model_dump(mode="json") for brand in config.tracked_brands],
            "judge_model": config.judge.model,
            "implementation": EXTRACTION_IMPLEMENTATION,
        }
    )
    manifest = store.load_extraction(run_id, version)
    if manifest is not None and manifest.method_hash != method_hash:
        raise ExtractionError("Extraction method changed; use a new --judge-version")
    if manifest is None:
        if store.load_observations(run_id, version):
            raise ExtractionError(
                "Legacy observations have no verified extraction method; use a new --judge-version"
            )
        manifest = ExtractionManifest(
            judge_version=version,
            judge_model=config.judge.model,
            config_snapshot=config.model_dump(mode="json"),
            method_hash=method_hash,
            implementation=EXTRACTION_IMPLEMENTATION,
        )
    samples = store.missing_observations(run_id, version)
    if not samples:
        return 0
    store.write_extraction(run_id, manifest)
    try:
        outputs = (judge or _edsl_judge)(samples, config)
    except Exception:
        manifest.failures.update({s.sample_id: "Judge execution failed" for s in samples})
        store.write_extraction(run_id, manifest)
        raise ExtractionError("Judge execution failed; retry extraction for this run") from None
    failures = {}
    completed = 0
    for sample in samples:
        obs = outputs.get(sample.sample_id)
        expected_brands = {brand.name for brand in config.tracked_brands}
        if (
            obs is None
            or obs.sample_id != sample.sample_id
            or obs.judge_model != config.judge.model
            or {brand.brand for brand in obs.brands} != expected_brands
            or len(obs.brands) != len(expected_brands)
        ):
            failures[sample.sample_id] = "Missing or invalid judge answers"
            continue
        obs = obs.model_copy(update={"judge_version": version})
        store.write_observations(run_id, sample.engine, obs)
        manifest.failures.pop(sample.sample_id, None)
        completed += 1
    manifest.failures.update(failures)
    store.write_extraction(run_id, manifest)
    if failures:
        raise ExtractionError(
            f"Extraction incomplete: {len(failures)} failed, {completed} saved; retry this run"
        )
    return completed
