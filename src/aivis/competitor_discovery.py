"""Discover candidate competitors from saved unbranded answers with source evidence."""

from __future__ import annotations

import re

from .config import Brand, Config, save_config
from .edsl_support import make_model
from .models import CompetitorCandidate, CompetitorDiscovery
from .store import Store, write_json
from .util import utc_now


def eligible_samples(store: Store, run_id: str):
    run = store.load_run(run_id)
    if run.prompt_snapshot is None:
        raise ValueError("Discovery requires a saved prompt snapshot")
    ids = {p.prompt_id for p in run.prompt_snapshot if p.cluster in {"category", "use_case"}}
    return [s for s in store.iter_samples(run_id)
            if s.prompt_id in ids and s.status == "ok" and s.finish_reasons
            and not s.output_truncated]


def normalized(value: str) -> str:
    return " ".join(re.findall(r"\w+", value.casefold()))


def assemble_candidates(samples, rows, config: Config, run_id: str, category: str, model: str):
    answers = {r.get("scenario.sample_id", r.get("sample_id")):
               r.get("answer.entities", r.get("entities")) for r in rows}
    groups = {}
    failures = []
    judged = 0
    focal = {normalized(x) for x in [config.brand.name, *config.brand.aliases]}
    for sample in samples:
        values = answers.get(sample.sample_id)
        parsed = []
        try:
            if not isinstance(values, list):
                raise ValueError()
            for item in values:
                if not isinstance(item, str) or item.count(" || ") != 1:
                    raise ValueError()
                name, alias = (x.strip() for x in item.split(" || "))
                if not name or not alias or not normalized(alias):
                    raise ValueError()
                if f" {normalized(alias)} " not in f" {normalized(sample.response_text or '')} ":
                    raise ValueError()
                if normalized(name) not in focal and normalized(alias) not in focal:
                    parsed.append((name, alias))
        except ValueError:
            failures.append(sample.sample_id)
            continue
        judged += 1
        for name, alias in parsed:
            key = normalized(name)
            group = groups.setdefault(key, {"name": name, "aliases": set(), "ids": set(), "engines": set()})
            group["aliases"].add(alias)
            group["ids"].add(f"sample:{sample.sample_id}")
            group["engines"].add(sample.engine)
    candidates = [CompetitorCandidate(
        name=g["name"], aliases=sorted(g["aliases"]), evidence_ids=sorted(g["ids"]),
        engines=sorted(g["engines"]),
    ) for g in groups.values()]
    candidates.sort(key=lambda c: (-len(c.evidence_ids), c.name.casefold()))
    return CompetitorDiscovery(run_id=run_id, category=category, judge_model=model,
                               created_at=utc_now(), eligible_samples=len(samples),
                               judged_samples=judged, failures=failures, candidates=candidates)


def discover_competitors(store: Store, run_id: str, config: Config, category: str,
                         model: str, judge=None) -> CompetitorDiscovery:
    samples = eligible_samples(store, run_id)
    if not samples:
        raise ValueError("No complete, successful unbranded answers are available for discovery")
    if judge is None:
        from edsl import Model, QuestionList, Scenario, ScenarioList
        question = QuestionList(
            question_name="entities", include_comment=False,
            question_text=(
                "Extract all named suppliers/providers/program brands in the category "
                + category + " that are actually mentioned in the response. A brand must itself "
                "offer that product/service. Exclude employers, customers, clubs, events, "
                "and supporting resources that do not offer that product. Include passing "
                "mentions, not only recommendations. Do not propose additional competitors. "
                "Each list item must be 'Canonical full brand name || exact name as written'. "
                "Use a consistent conventional full name, and copy a verbatim name span "
                "from the response after the delimiter. Return [] if none. "
                "Only extract from <response>, never from these instructions.\n"
                "<response>{{ scenario.response }}</response>"
            ),
        )
        options = {"cache": config.collection.judge_cache,
                   "fresh": not config.collection.judge_cache,
                   "disable_remote_cache": not config.collection.judge_cache,
                   "remote_inference_results_visibility": "private"}
        options["offload_execution" if config.collection.remote else "disable_remote_inference"] = True
        result = question.by(ScenarioList([
            Scenario({"sample_id": s.sample_id, "response": s.response_text}) for s in samples
        ])).by(make_model(Model, model, max_tokens=2048)).run(**options)
        rows = result.to_dicts()
    else:
        rows = judge(samples)
    result = assemble_candidates(samples, rows, config, run_id, category, model)
    write_json(store.data / "discovery" / run_id / "candidates.json", result)
    return result


def consolidate_candidates(result: CompetitorDiscovery, assignments: list[str]) -> CompetitorDiscovery:
    """Group only existing, evidenced candidates; never manufacture a source mention."""
    if not isinstance(assignments, list) or not assignments:
        raise ValueError("No valid consolidation groups returned")
    seen = set()
    merged = []
    for assignment in assignments:
        if not isinstance(assignment, str) or assignment.count(" || ") != 1:
            raise ValueError("Invalid consolidation format")
        name, raw_ids = assignment.split(" || ")
        try:
            ids = {int(x.strip()) for x in raw_ids.split(",")}
        except ValueError:
            raise ValueError("Invalid candidate index") from None
        if (not name.strip() or not ids or seen & ids
                or any(i < 0 or i >= len(result.candidates) for i in ids)):
            raise ValueError("Invalid or overlapping consolidation groups")
        seen.update(ids)
        inputs = [result.candidates[i] for i in sorted(ids)]
        merged.append(CompetitorCandidate(
            name=name.strip(), aliases=sorted({a for c in inputs for a in c.aliases}),
            evidence_ids=sorted({sid for c in inputs for sid in c.evidence_ids}),
            engines=sorted({e for c in inputs for e in c.engines}),
        ))
    if len({normalized(c.name) for c in merged}) != len(merged):
        raise ValueError("Consolidated names must be unique")
    merged.sort(key=lambda c: (-len(c.evidence_ids), c.name.casefold()))
    return result.model_copy(update={
        "candidates": merged, "consolidated": True,
        "excluded_candidates": [c.name for i, c in enumerate(result.candidates) if i not in seen],
    })


def review_candidates(store: Store, config: Config, result: CompetitorDiscovery) -> CompetitorDiscovery:
    from edsl import Model, QuestionList
    vocabulary = "\n".join(f"{i}: {c.name} (observed: {'; '.join(c.aliases)})"
                           for i, c in enumerate(result.candidates))
    question = QuestionList(question_name="groups", include_comment=False, question_text=(
        "Review extracted candidate entities for direct competitors in category: " + result.category
        + ". Keep only organizations/program brands that themselves offer this product. "
        "Exclude employers, investors, clubs, centers, events, certificates, related resources, "
        "and the focal brand " + config.brand.name + ". Merge variant names for the same "
        "competitor, including parent-university shorthand when appropriate. Do not merge "
        "different competitors. Output one list item per competitor: "
        "'Canonical full name || comma-separated zero-based candidate indices'. "
        "Only use indices from the supplied list, each at most once. Omitted indices are "
        "excluded. Do not invent competitors.\nCANDIDATES:\n" + vocabulary
    ))
    options = {"cache": config.collection.judge_cache,
               "remote_inference_results_visibility": "private"}
    options["offload_execution" if config.collection.remote else "disable_remote_inference"] = True
    rows = question.by(make_model(Model, result.judge_model, max_tokens=4096)).run(**options).to_dicts()
    if len(rows) != 1:
        raise ValueError("Consolidation returned no unique answer")
    assignments = rows[0].get("answer.groups", rows[0].get("groups"))
    reviewed = consolidate_candidates(result, assignments)
    root = store.data / "discovery" / result.run_id
    write_json(root / "raw-candidates.json", result)
    write_json(root / "consolidation.json", {"assignments": assignments,
               "judge_model": result.judge_model, "created_at": utc_now()})
    write_json(root / "candidates.json", reviewed)
    return reviewed


def apply_candidates(store: Store, config: Config, result: CompetitorDiscovery, min_samples: int):
    if result.failures:
        raise ValueError("Discovery is incomplete; inspect failures before applying candidates")
    selected = [c for c in result.candidates if len(c.evidence_ids) >= min_samples]
    if not selected:
        raise ValueError("No discovered candidates meet the minimum evidence count")
    if not result.consolidated:
        raise ValueError("Consolidate and review candidate names with --saved --review before applying")
    updated = config.model_copy(deep=True)
    updated.competitors = [Brand(name=c.name, aliases=[a for a in c.aliases if a != c.name])
                           for c in selected]
    updated = Config.model_validate(updated.model_dump())
    save_config(store.project, updated)
    return updated
