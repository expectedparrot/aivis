from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
    )
    schema_version: Literal[1] = Field(default=1, alias="schema")


class Prompt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt_id: str
    text: str
    cluster: str
    active: bool = True
    created_at: str
    retired_at: str | None = None


class PromptDocument(Record):
    prompts: list[Prompt] = Field(default_factory=list)


class RunPlan(BaseModel):
    prompts: int
    engines: list[str]
    samples_per_prompt: int


class Counts(BaseModel):
    ok: int = 0
    error: int = 0
    not_present: int = 0
    blocked: int = 0


class RunManifest(Record):
    run_id: str
    started_at: str
    finished_at: str | None = None
    status: Literal["running", "complete", "partial", "failed"]
    config_hash: str
    config_snapshot: dict
    plan: RunPlan
    counts: Counts = Field(default_factory=Counts)
    notes: str | None = None
    prompt_snapshot: list[Prompt] | None = None


class ExtractionManifest(Record):
    judge_version: int = Field(ge=1)
    judge_model: str
    config_snapshot: dict
    method_hash: str
    implementation: str = "strict-v1"
    failures: dict[str, str] = Field(default_factory=dict)


class RunOutcome(BaseModel):
    run: RunManifest
    extraction_status: Literal["complete", "failed", "skipped"]
    error_code: str | None = None
    message: str | None = None


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str | None = None
    domain: str
    title: str | None = None
    source: Literal["native"] = "native"


class Sample(Record):
    sample_id: str
    run_id: str
    prompt_id: str
    engine: str
    sample_index: int = Field(ge=0)
    collected_at: str
    collector: Literal["edsl", "playwright"]
    status: Literal["ok", "error", "not_present", "blocked"]
    response_text: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    raw_ref: str | None = None
    error: str | None = None
    finish_reasons: list[str] = Field(default_factory=list)
    output_truncated: bool = False


class BrandObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brand: str
    mentioned: bool
    framing: Literal["recommended", "neutral", "negative", "not_mentioned"]
    first_position: int | None = None


class SampleObservations(Record):
    sample_id: str
    judge_version: int
    judge_model: str
    extracted_at: str
    brands: list[BrandObservation]
    judged_domains: list[str] = Field(default_factory=list)


class CompetitorCandidate(BaseModel):
    name: str
    aliases: list[str]
    evidence_ids: list[str]
    engines: list[str]


class CompetitorDiscovery(Record):
    run_id: str
    category: str
    judge_model: str
    created_at: str
    eligible_samples: int
    judged_samples: int
    failures: list[str]
    candidates: list[CompetitorCandidate]
    consolidated: bool = False
    excluded_candidates: list[str] = Field(default_factory=list)


class ReportInspection(BaseModel):
    """Versioned, paginated report view; metric cells retain canonical denominators."""

    schema_version: int = 1
    run_id: str
    view: str
    reportability: dict
    rows: list[dict]
    total: int
    offset: int
    limit: int
    next_offset: int | None = None


class MetricValue(BaseModel):
    value: float | None
    n: int
    small_sample: bool


class MetricChange(BaseModel):
    scope: str
    brand: str
    engine: str | None = None
    cluster: str | None = None
    metric: str
    before: MetricValue
    after: MetricValue
    delta_pp: float | None


class PromptChange(BaseModel):
    prompt_id: str
    prompt: str
    cluster: str
    engine: str
    brand: str
    mention_rate: MetricChange
    recommendation_rate: MetricChange
    before_evidence_ids: list[str]
    after_evidence_ids: list[str]


class CompetitiveGap(BaseModel):
    prompt_id: str
    prompt: str
    cluster: str
    engine: str
    focal_brand: str
    competitor: str
    successful_samples: int
    gap_samples: int
    gap_rate_pct: float
    focal_mentions: int
    focal_recommendations: int
    competitor_recommendations: int
    small_sample: bool
    evidence_ids: list[str]


class DiffEvidence(BaseModel):
    evidence_id: str
    sample_id: str
    run_id: str
    side: Literal["before", "after"]
    judge_version: int | None
    prompt_id: str
    engine: str
    cluster: str
    brand_observations: list[BrandObservation]
    exact_response_excerpt: str
    retrieval_command: str


class DiffInspection(BaseModel):
    schema_version: int = 1
    from_run: str
    to_run: str
    view: str
    comparability: dict
    coverage: dict
    rows: list[dict]
    total: int
    offset: int
    limit: int
    next_offset: int | None = None
