from __future__ import annotations


def inference_service(model_id: str) -> str | None:
    lowered = model_id.casefold()
    if lowered.startswith(("gpt-", "o1", "o3", "o4")):
        return "openai"
    if lowered.startswith("claude"):
        return "anthropic"
    if lowered.startswith("gemini"):
        return "google"
    if lowered.startswith("sonar"):
        return "perplexity"
    return None


def make_model(model_factory, model_id: str, *, service: str | None = None, **parameters):
    service = service or inference_service(model_id)
    return (model_factory(model_id, service_name=service, **parameters)
            if service else model_factory(model_id, **parameters))


def finish_reasons(value) -> list[str]:
    """Extract only completion metadata, never retain the raw provider payload."""
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"finish_reason", "stop_reason"} and isinstance(item, str):
                found.add(item)
            elif isinstance(item, (dict, list)):
                found.update(finish_reasons(item))
    elif isinstance(value, list):
        for item in value:
            found.update(finish_reasons(item))
    return sorted(found)
