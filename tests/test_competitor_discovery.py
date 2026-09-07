import pytest
from types import SimpleNamespace

from aivis.competitor_discovery import (
    apply_candidates, assemble_candidates, consolidate_candidates, eligible_samples,
)
from aivis.config import Brand, default_config
from aivis.models import Sample


def sample(sid, text):
    return Sample(sample_id=sid, run_id="run", prompt_id="prompt", engine="model",
                  sample_index=0, collected_at="2026-09-07", collector="edsl", status="ok",
                  response_text=text)


def test_discovery_is_open_ended_excludes_focal_and_deduplicates_evidence():
    config = default_config("Acme", [])
    config.brand = Brand(name="Acme", aliases=["AC"])
    samples = [sample("one", "Try AC, NewCo and NewCo."), sample("two", "NewCo works.")]
    rows = [{"sample_id": "one", "entities": ["Acme || AC", "New Company || NewCo",
                                               "New Company || NewCo"]},
            {"sample_id": "two", "entities": ["New Company || NewCo"]}]
    result = assemble_candidates(samples, rows, config, "run", "software", "judge")
    assert result.judged_samples == 2
    assert result.failures == []
    assert [c.name for c in result.candidates] == ["New Company"]
    assert result.candidates[0].evidence_ids == ["sample:one", "sample:two"]


@pytest.mark.parametrize("value", [None, ["Invented || absent"], ["No delimiter"], [12]])
def test_invalid_or_unverifiable_extraction_is_not_silently_accepted(value):
    config = default_config("Acme", [])
    result = assemble_candidates([sample("one", "NewCo")],
                                 [{"sample_id": "one", "entities": value}],
                                 config, "run", "software", "judge")
    assert result.failures == ["one"]
    assert not result.candidates
    with pytest.raises(ValueError, match="incomplete"):
        apply_candidates(None, config, result, 1)


def test_empty_answer_is_a_valid_discovery_result():
    result = assemble_candidates([sample("one", "No particular company.")],
                                 [{"sample_id": "one", "entities": []}],
                                 default_config("Acme", []), "run", "software", "judge")
    assert result.judged_samples == 1 and result.failures == []
    with pytest.raises(ValueError, match="No discovered"):
        apply_candidates(None, default_config("Acme", []), result, 2)


def test_consolidation_unions_evidence_without_inventing_counts():
    result = assemble_candidates([sample("one", "NewCo and Employer"), sample("two", "NC")],
        [{"sample_id": "one", "entities": ["New Company || NewCo", "Employer || Employer"]},
         {"sample_id": "two", "entities": ["NewCo Inc || NC"]}],
        default_config("Acme", []), "run", "software", "judge")
    ids = [str(i) for i,c in enumerate(result.candidates) if c.name != "Employer"]
    combined = consolidate_candidates(result, ["New Company || " + ",".join(ids)])
    assert combined.consolidated
    assert combined.candidates[0].evidence_ids == ["sample:one", "sample:two"]
    assert combined.candidates[0].aliases == ["NC", "NewCo"]
    assert combined.excluded_candidates == ["Employer"]
    with pytest.raises(ValueError, match="overlapping"):
        consolidate_candidates(result, ["A || 0", "B || 0"])
    with pytest.raises(ValueError, match="Invalid"):
        consolidate_candidates(result, ["Invented || 999"])


def test_discovery_excludes_named_prompts_truncated_and_unknown_completion():
    base = sample("ok", "NewCo")
    complete = base.model_copy(update={"finish_reasons": ["stop"]})
    truncated = complete.model_copy(update={"sample_id": "cut", "output_truncated": True})
    named = complete.model_copy(update={"sample_id": "named", "prompt_id": "branded"})
    store = SimpleNamespace(
        load_run=lambda _: SimpleNamespace(prompt_snapshot=[
            SimpleNamespace(prompt_id="prompt", cluster="category"),
            SimpleNamespace(prompt_id="branded", cluster="branded")]),
        iter_samples=lambda _: iter([base, complete, truncated, named]),
    )
    assert [s.sample_id for s in eligible_samples(store, "run")] == ["ok"]
