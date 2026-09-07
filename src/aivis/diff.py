"""Compare a fixed collection cohort and locate current competitive gaps, offline."""

from __future__ import annotations

import json
import shlex
from collections import Counter, defaultdict
from dataclasses import dataclass

from rich.console import Console
from rich.table import Table

from .config import Config
from .metrics import mention_rate, recommendation_rate, share_of_voice
from .models import (
    CompetitiveGap,
    DiffEvidence,
    DiffInspection,
    ExtractionManifest,
    MetricChange,
    MetricValue,
    Prompt,
    PromptChange,
    RunManifest,
    Sample,
    SampleObservations,
)
from .report_context import _excerpt
from .store import Store

VIEWS = ["summary", "metrics", "prompts", "gaps", "evidence", "coverage", "methodology"]
METRICS = {
    "mention_rate_pct": mention_rate,
    "recommendation_rate_pct": recommendation_rate,
    "share_of_voice_pct": share_of_voice,
}
Unit = tuple[str, str, int]


@dataclass
class Measurement:
    run: RunManifest
    config: Config
    prompts: dict[str, Prompt]
    samples: dict[Unit, Sample]
    observations: dict[str, SampleObservations]
    version: int | None
    extraction: ExtractionManifest | None


def resolve_comparison(store: Store, before: str | None, after: str) -> tuple[str, str]:
    target = store.resolve_run(after)
    if before is not None:
        baseline = store.resolve_run(before)
    else:
        runs = sorted(store.list_runs(), key=lambda run: (run.started_at, run.run_id))
        target_index = next(i for i, run in enumerate(runs) if run.run_id == target)
        candidates = [run for run in runs[:target_index] if run.status == "complete"]
        if not candidates:
            raise ValueError("No earlier complete run; provide --from RUN_ID and --to RUN_ID")
        baseline = candidates[-1].run_id
    if baseline == target:
        raise ValueError("Choose two different runs for --from and --to")
    return baseline, target


def _load(store: Store, run_id: str, version: int | None) -> Measurement:
    run = store.load_run(run_id)
    version = version if version is not None else store.latest_judge_version(run_id)
    extraction = store.load_extraction(run_id, version) if version is not None else None
    if version is not None and not (store.runs / run_id / "observations" / f"v{version}").exists():
        raise ValueError(f"Judge version {version} does not exist for run {run_id}")
    config = Config.model_validate(
        extraction.config_snapshot if extraction else run.config_snapshot
    )
    samples = list(store.iter_samples(run_id))
    by_unit = {(s.prompt_id, s.engine, s.sample_index): s for s in samples}
    if len(by_unit) != len(samples):
        raise ValueError(f"Duplicate collection units in run {run_id}; run aivis doctor")
    observations = store.load_observations(run_id, version) if version is not None else []
    by_id = {obs.sample_id: obs for obs in observations}
    if len(by_id) != len(observations):
        raise ValueError(f"Duplicate observations in run {run_id}; run aivis doctor")
    return Measurement(
        run,
        config,
        {p.prompt_id: p for p in run.prompt_snapshot or []},
        by_unit,
        by_id,
        version,
        extraction,
    )


def _valid_observation(side: Measurement, sample: Sample) -> SampleObservations | None:
    obs = side.observations.get(sample.sample_id)
    brands = {brand.name for brand in side.config.tracked_brands}
    if (
        obs is None
        or obs.judge_version != side.version
        or obs.judge_model != side.config.judge.model
        or {brand.brand for brand in obs.brands} != brands
        or len(obs.brands) != len(brands)
        or any(
            row.mentioned == (row.framing == "not_mentioned")
            or (not row.mentioned and row.first_position is not None)
            for row in obs.brands
        )
    ):
        return None
    return obs


def _planned(side: Measurement, engine: str | None, cluster: str | None) -> set[Unit]:
    return {
        (prompt.prompt_id, model, index)
        for prompt in side.prompts.values()
        if cluster is None or prompt.cluster == cluster
        for model in side.run.plan.engines
        if engine is None or model == engine
        for index in range(side.run.plan.samples_per_prompt)
    }


def _coverage(side: Measurement, units: set[Unit]) -> dict:
    counts = Counter(side.samples[u].status if u in side.samples else "missing" for u in units)
    judged = sum(
        u in side.samples
        and side.samples[u].status == "ok"
        and _valid_observation(side, side.samples[u]) is not None
        for u in units
    )
    return {
        "run_id": side.run.run_id,
        "run_status": side.run.status,
        "judge_version": side.version,
        "planned_samples": len(units),
        "counts": dict(sorted(counts.items())),
        "run_planned_samples": side.run.plan.prompts
        * len(side.run.plan.engines)
        * side.run.plan.samples_per_prompt,
        "judged_samples": judged,
        "missing_judgments": counts["ok"] - judged,
        "prompt_snapshot_available": side.run.prompt_snapshot is not None,
    }


def _changes(
    before: Measurement,
    after: Measurement,
    units: set[Unit],
    compatible: bool,
    scope: str,
    engine: str | None = None,
    cluster: str | None = None,
    brand: str | None = None,
) -> list[MetricChange]:
    rows = []
    brands = sorted(
        {b.name for side in (before, after) for b in side.config.tracked_brands},
        key=lambda value: (value.casefold(), value),
    )
    sides = []
    for side in (before, after):
        samples = [side.samples[u] for u in sorted(units)]
        obs = [valid for s in samples if (valid := _valid_observation(side, s)) is not None]
        sides.append((samples, obs))
    for name in brands:
        if brand is not None and name.casefold() != brand.casefold():
            continue
        for metric, calculate in METRICS.items():
            old, new = [calculate(samples, obs, name) for samples, obs in sides]
            rows.append(
                MetricChange(
                    scope=scope,
                    brand=name,
                    engine=engine,
                    cluster=cluster,
                    metric=metric,
                    before=MetricValue(value=old.value, n=old.n, small_sample=old.small_sample),
                    after=MetricValue(value=new.value, n=new.n, small_sample=new.small_sample),
                    delta_pp=round(new.value - old.value, 1)
                    if compatible and old.value is not None and new.value is not None
                    else None,
                )
            )
    return rows


def _change_order(row: MetricChange) -> tuple:
    return (
        row.delta_pp is None,
        -abs(row.delta_pp or 0),
        {"overall": 0, "engine": 1, "cluster": 2}.get(row.scope, 3),
        row.brand.casefold(),
        row.engine or "",
        row.cluster or "",
        row.metric,
    )


def build_diff(
    store: Store,
    before_id: str,
    after_id: str,
    *,
    before_version: int | None = None,
    after_version: int | None = None,
    engine: str | None = None,
    cluster: str | None = None,
    brand: str | None = None,
    prompt_id: str | None = None,
    min_gap_samples: int = 2,
    excerpt_chars: int = 600,
) -> dict:
    if before_id == after_id:
        raise ValueError("Choose two different runs")
    if min_gap_samples < 1 or not 1 <= excerpt_chars <= 10000:
        raise ValueError("min-gap-samples must be positive; excerpt-chars must be 1–10000")
    before, after = _load(store, before_id, before_version), _load(store, after_id, after_version)
    old_plan, new_plan = [_planned(side, engine, cluster) for side in (before, after)]
    if prompt_id:
        old_plan = {u for u in old_plan if u[0] == prompt_id}
        new_plan = {u for u in new_plan if u[0] == prompt_id}
    common = old_plan & new_plan
    changed_prompts = {
        pid
        for pid in before.prompts.keys() & after.prompts.keys()
        if (before.prompts[pid].text, before.prompts[pid].cluster)
        != (after.prompts[pid].text, after.prompts[pid].cluster)
    }
    common = {u for u in common if u[0] not in changed_prompts}
    paired = {
        u
        for u in common
        if all(u in side.samples and side.samples[u].status == "ok" for side in (before, after))
    }
    blockers, warnings = [], []
    if any(side.run.prompt_snapshot is None for side in (before, after)):
        blockers.append(
            "Historical prompt snapshots are missing; reclassified prompts cannot be verified."
        )
    if any(side.extraction is None for side in (before, after)):
        blockers.append("Verified extraction-method metadata is missing.")
    elif before.extraction.method_hash != after.extraction.method_hash:
        blockers.append(
            "Extraction method changed (judge, tracked brands, aliases, or implementation)."
        )
    if [b.model_dump() for b in before.config.tracked_brands] != [
        b.model_dump() for b in after.config.tracked_brands
    ]:
        blockers.append(
            "Tracked brands or aliases changed; brand rates and share of voice are not comparable."
        )
    # Collection settings must come from the collection run, not later re-extraction.
    old_config, new_config = [
        Config.model_validate(side.run.config_snapshot) for side in (before, after)
    ]
    if (
        old_config.sampling.temperature,
        old_config.sampling.max_tokens,
        old_config.collection.api_cache,
        old_config.collection.remote,
    ) != (
        new_config.sampling.temperature,
        new_config.sampling.max_tokens,
        new_config.collection.api_cache,
        new_config.collection.remote,
    ):
        blockers.append("Collection temperature, output budget, caching, or inference mode changed.")
    common_engines = set(before.run.plan.engines) & set(after.run.plan.engines)
    def model_panel(config):
        return sorted((e.id, e.model or e.id, e.service or "")
                      for e in config.engines.api if e.id in common_engines)
    if model_panel(old_config) != model_panel(new_config):
        blockers.append("Model or inference service changed for a matched engine ID.")
    if before.version != after.version:
        warnings.append(
            "Judge version labels differ; deltas require identical method fingerprints."
        )
    if changed_prompts:
        warnings.append("Prompts whose saved text or cluster changed are excluded.")
    if old_plan != new_plan:
        warnings.append(
            "Plans differ; only common prompt, engine, and repetition slots are compared."
        )
    if len(paired) != len(common):
        warnings.append("Collection failures or missing samples are excluded on both sides.")
    if any(side.run.status != "complete" for side in (before, after)):
        warnings.append(
            "At least one run is incomplete; findings apply only to the matched successful cohort."
        )
    if any(
        _valid_observation(side, side.samples[u]) is None
        for side in (before, after)
        for u in paired
    ):
        warnings.append("Judgment is incomplete; affected slice values and deltas are withheld.")
    compatible = not blockers
    status = (
        "no_overlap"
        if not paired
        else "incompatible"
        if blockers
        else "directional"
        if warnings
        else "comparable"
    )
    coverage = {
        "before": _coverage(before, old_plan),
        "after": _coverage(after, new_plan),
        "common_planned_samples": len(common),
        "matched_successful_samples": len(paired),
        "excluded_before_samples": len(old_plan) - len(paired),
        "excluded_after_samples": len(new_plan) - len(paired),
        "reclassified_prompts": len(changed_prompts),
    }
    changes = []
    if paired:
        changes.extend(_changes(before, after, paired, compatible, "overall", brand=brand))
        for model in sorted({u[1] for u in paired}):
            units = {u for u in paired if u[1] == model}
            changes.extend(
                _changes(before, after, units, compatible, "engine", engine=model, brand=brand)
            )
        for group in sorted({after.prompts[u[0]].cluster for u in paired}):
            units = {u for u in paired if after.prompts[u[0]].cluster == group}
            changes.extend(
                _changes(before, after, units, compatible, "cluster", cluster=group, brand=brand)
            )
    changes.sort(key=_change_order)

    prompt_rows = []
    focal = after.config.brand.name
    for pid, model in sorted({(u[0], u[1]) for u in paired}):
        units = {u for u in paired if u[:2] == (pid, model)}
        prompt = after.prompts[pid]
        metrics = _changes(before, after, units, compatible, "prompt", model, prompt.cluster, focal)
        by_metric = {row.metric: row for row in metrics}
        prompt_rows.append(
            PromptChange(
                prompt_id=pid,
                prompt=prompt.text,
                cluster=prompt.cluster,
                engine=model,
                brand=focal,
                mention_rate=by_metric["mention_rate_pct"],
                recommendation_rate=by_metric["recommendation_rate_pct"],
                before_evidence_ids=[
                    f"sample:{before.samples[u].sample_id}"
                    for u in sorted(units)
                    if _valid_observation(before, before.samples[u])
                ][:3],
                after_evidence_ids=[
                    f"sample:{after.samples[u].sample_id}"
                    for u in sorted(units)
                    if _valid_observation(after, after.samples[u])
                ][:3],
            )
        )
    prompt_rows.sort(
        key=lambda row: (
            row.recommendation_rate.delta_pp is None and row.mention_rate.delta_pp is None,
            -max(abs(row.recommendation_rate.delta_pp or 0), abs(row.mention_rate.delta_pp or 0)),
            row.prompt_id,
            row.engine,
        )
    )

    gaps, unjudged_groups = [], 0
    grouped = defaultdict(list)
    for unit in sorted(new_plan):
        sample = after.samples.get(unit)
        if sample and sample.status == "ok":
            grouped[unit[:2]].append(sample)
    for (pid, model), samples in sorted(grouped.items()):
        observations = [_valid_observation(after, sample) for sample in samples]
        if any(obs is None for obs in observations):
            unjudged_groups += 1
            continue
        rows = [{row.brand: row for row in obs.brands} for obs in observations]
        for competitor in after.config.competitors:
            if brand and brand.casefold() not in {focal.casefold(), competitor.name.casefold()}:
                continue
            evidence = [
                f"sample:{sample.sample_id}"
                for sample, row in zip(samples, rows)
                if row[competitor.name].framing == "recommended"
                and (not row[focal].mentioned or row[focal].framing == "negative")
            ]
            if len(evidence) < min_gap_samples:
                continue
            prompt = after.prompts[pid]
            gaps.append(
                CompetitiveGap(
                    prompt_id=pid,
                    prompt=prompt.text,
                    cluster=prompt.cluster,
                    engine=model,
                    focal_brand=focal,
                    competitor=competitor.name,
                    successful_samples=len(samples),
                    gap_samples=len(evidence),
                    gap_rate_pct=round(100 * len(evidence) / len(samples), 1),
                    focal_mentions=sum(row[focal].mentioned for row in rows),
                    focal_recommendations=sum(row[focal].framing == "recommended" for row in rows),
                    competitor_recommendations=sum(
                        row[competitor.name].framing == "recommended" for row in rows
                    ),
                    small_sample=len(samples) < 20,
                    evidence_ids=evidence[:3],
                )
            )
    gaps.sort(
        key=lambda row: (
            -row.gap_rate_pct,
            -row.gap_samples,
            row.prompt_id,
            row.engine,
            row.competitor,
        )
    )
    coverage["current_gap_groups_withheld"] = unjudged_groups

    command_base = [
        "aivis",
        "--project",
        str(store.project),
        "diff",
        "--from",
        before_id,
        "--to",
        after_id,
    ]
    for flag, version in (
        ("--from-judge-version", before.version),
        ("--to-judge-version", after.version),
    ):
        if version is not None:
            command_base.extend([flag, str(version)])
    evidence = []
    for side, label, units in ((before, "before", paired), (after, "after", new_plan)):
        names = [b.name for b in side.config.tracked_brands]
        for unit in sorted(units):
            sample = side.samples.get(unit)
            if sample is None or sample.status != "ok":
                continue
            obs = _valid_observation(side, sample)
            if obs is None:
                continue
            if brand and not any(row.brand.casefold() == brand.casefold() for row in obs.brands):
                continue
            args = command_base + [
                "--view",
                "evidence",
                "--evidence-id",
                f"sample:{sample.sample_id}",
            ]
            evidence.append(
                DiffEvidence(
                    evidence_id=f"sample:{sample.sample_id}",
                    sample_id=sample.sample_id,
                    run_id=side.run.run_id,
                    side=label,
                    judge_version=side.version,
                    prompt_id=sample.prompt_id,
                    engine=sample.engine,
                    cluster=side.prompts[sample.prompt_id].cluster,
                    brand_observations=obs.brands,
                    exact_response_excerpt=_excerpt(
                        sample.response_text or "", names, excerpt_chars
                    ),
                    retrieval_command=shlex.join(args),
                )
            )
    evidence.sort(key=lambda row: (row.run_id, row.sample_id))
    return {
        "from_run": before_id,
        "to_run": after_id,
        "comparability": {"status": status, "blockers": blockers, "qualifications": warnings},
        "coverage": coverage,
        "metrics": [row.model_dump(mode="json") for row in changes],
        "prompts": [row.model_dump(mode="json") for row in prompt_rows],
        "gaps": [row.model_dump(mode="json") for row in gaps],
        "evidence": [row.model_dump(mode="json") for row in evidence],
        "methodology": {
            "cohort": "Identical prompt text/cluster, engine ID, and repetition index; collection must succeed on both sides.",
            "delta_unit": "percentage points (after minus before), using canonical rounded Aivis rates",
            "interpretation": "Independent answer draws; repetition indices do not imply answer transitions. Deltas are descriptive, not significance tests or causal effects.",
            "gaps": "Current-run successful answers where a competitor is recommended and the focal brand is absent or negatively framed. Entire prompt/engine groups with missing judgment are withheld.",
            "min_gap_samples": min_gap_samples,
            "evidence_ids_per_row": 3,
            "gap_scope": "current_run",
            "metric_scope": "matched_successful_cohort",
            "before_method": before.extraction.method_hash if before.extraction else None,
            "after_method": after.extraction.method_hash if after.extraction else None,
            "evidence_command": shlex.join(
                command_base + ["--view", "evidence", "--evidence-id", "ID"]
            ),
            "follow_up": "Use --view metrics|prompts|gaps|evidence with --offset and --limit; use --evidence-id for an exact answer.",
        },
    }


def inspect_diff(
    payload: dict,
    view: str = "summary",
    *,
    limit: int = 20,
    offset: int = 0,
    evidence_id: str | None = None,
    max_bytes: int = 100000,
) -> DiffInspection:
    if view not in VIEWS:
        raise ValueError(f"Unknown diff view; allowed: {', '.join(VIEWS)}")
    if not 1 <= limit <= 1000 or offset < 0:
        raise ValueError("limit must be 1–1000 and offset nonnegative")
    if evidence_id is not None and view != "evidence":
        raise ValueError("--evidence-id requires --view evidence")
    if view == "summary":
        rows = [
            {
                "largest_changes": [
                    row for row in payload["metrics"] if row["delta_pp"] not in (None, 0)
                ][:5],
                "prompt_changes": [
                    row
                    for row in payload["prompts"]
                    if row["mention_rate"]["delta_pp"] not in (None, 0)
                    or row["recommendation_rate"]["delta_pp"] not in (None, 0)
                ][:5],
                "current_competitive_gaps": payload["gaps"][:5],
                "totals": {
                    key: len(payload[key]) for key in ("metrics", "prompts", "gaps", "evidence")
                },
                "evidence_follow_up": payload["methodology"]["evidence_command"],
            }
        ]
    elif view in {"coverage", "methodology"}:
        rows = [payload[view]]
    else:
        rows = payload[view]
    if evidence_id:
        rows = [row for row in rows if row["evidence_id"] == evidence_id]
    result = DiffInspection(
        from_run=payload["from_run"],
        to_run=payload["to_run"],
        view=view,
        comparability=payload["comparability"],
        coverage=payload["coverage"],
        rows=rows[offset : offset + limit],
        total=len(rows),
        offset=offset,
        limit=limit,
        next_offset=offset + limit if offset + limit < len(rows) else None,
    )
    if (
        len(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=4).encode())
        + 2048
        > max_bytes
    ):
        raise ValueError(
            "Diff exceeds --max-bytes; select a view and reduce --limit or --excerpt-chars"
        )
    return result


def render_diff(result: DiffInspection, console: Console) -> None:
    console.print(f"{result.from_run} → {result.to_run}", markup=False)
    console.print(f"Comparability: {result.comparability['status']}")
    console.print(
        f"Matched successful samples per run: {result.coverage['matched_successful_samples']}"
    )
    for reason in result.comparability["blockers"] + result.comparability["qualifications"]:
        console.print(reason, markup=False)
    if result.view not in {"summary", "metrics", "gaps"}:
        console.print_json(data=result.model_dump(mode="json"))
        return
    summary = result.rows[0] if result.view == "summary" and result.rows else {}
    metrics = (
        summary.get("largest_changes", [])
        if result.view == "summary"
        else result.rows
        if result.view == "metrics"
        else []
    )
    gaps = (
        summary.get("current_competitive_gaps", [])
        if result.view == "summary"
        else result.rows
        if result.view == "gaps"
        else []
    )
    table = Table(title="Changes in percentage points")
    for name in ("Brand", "Slice", "Metric", "Before (n)", "After (n)", "Δ pp"):
        table.add_column(name)
    for row in metrics:
        cells = [
            "—"
            if row[key]["value"] is None
            else (
                f"{row[key]['value']:.1f} ({row[key]['n']})"
                + ("†" if row[key]["small_sample"] else "")
            )
            for key in ("before", "after")
        ]
        table.add_row(
            row["brand"],
            row["engine"] or row["cluster"] or "overall",
            row["metric"],
            *cells,
            "—" if row["delta_pp"] is None else f"{row['delta_pp']:+.1f}",
        )
    if metrics:
        console.print(table)
    if result.view == "summary" and summary.get("prompt_changes"):
        table = Table(title="Prompts with the largest changes")
        for name in ("Prompt", "Engine", "Mention Δ pp", "Recommend Δ pp", "Evidence"):
            table.add_column(name)
        for row in summary["prompt_changes"]:
            deltas = [
                "—" if row[key]["delta_pp"] is None else f"{row[key]['delta_pp']:+.1f}"
                for key in ("mention_rate", "recommendation_rate")
            ]
            table.add_row(
                row["prompt"],
                row["engine"],
                *deltas,
                ", ".join(row["before_evidence_ids"] + row["after_evidence_ids"]),
            )
        console.print(table)
    table = Table(title="Current competitive gaps")
    for name in ("Prompt", "Engine", "Competitor", "Gap answers", "Evidence"):
        table.add_column(name)
    for row in gaps:
        table.add_row(
            row["prompt"],
            row["engine"],
            row["competitor"],
            f"{row['gap_samples']}/{row['successful_samples']}"
            + ("†" if row["small_sample"] else ""),
            ", ".join(row["evidence_ids"]),
        )
    if gaps:
        console.print(table)
    console.print(
        "† Small samples (<20) are directional; changes are descriptive, not significance tests."
    )
    if result.next_offset is not None:
        console.print(f"More rows: --offset {result.next_offset}")
