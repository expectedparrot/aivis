"""Collection orchestration and operational success policy."""

from rich.console import Console

from .collect.edsl_collector import EDSLCollector
from .config import APIEngine, Config
from .extract import ExtractionError, extract_run
from .models import Prompt, RunOutcome, RunPlan
from .store import Store


def collect_run(
    store: Store,
    config: Config,
    plan: RunPlan,
    prompts: list[Prompt],
    engines: list[APIEngine],
    console: Console,
    *,
    no_extract: bool = False,
    notes: str | None = None,
) -> RunOutcome:
    """Caller holds the store lock; always finalize a started run."""
    manifest = store.start_run(plan, config, notes, prompts=prompts)
    extraction_status = "skipped"
    code = message = None
    try:
        EDSLCollector(config).collect(
            prompts, engines, plan.samples_per_prompt, manifest.run_id, store, console
        )
        if not no_extract:
            extraction_status = "failed"
            extract_run(store, manifest.run_id, config)
            extraction_status = "complete"
    except KeyboardInterrupt:
        store.finalize_run(manifest.run_id, "partial")
        raise
    except ExtractionError as exc:
        code, message = "extraction_failed", str(exc)
    except Exception as exc:
        code, message = "collection_failed", f"Run execution failed ({type(exc).__name__})"
    result = store.finalize_run(manifest.run_id)
    if code is None and result.status != "complete":
        code, message = "incomplete_run", "Not every planned sample succeeded"
    return RunOutcome(
        run=result,
        extraction_status=extraction_status,
        error_code=code,
        message=message,
    )
