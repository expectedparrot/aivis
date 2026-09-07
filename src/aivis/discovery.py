"""Offline discovery and validation of the configured collection vocabulary."""

from .config import Engines
from .edsl_support import inference_service

CLUSTERS = ["branded", "category", "comparison", "use_case"]


def validate_cluster(cluster: str) -> str:
    if cluster not in CLUSTERS and not (cluster.startswith("custom:") and cluster[7:].strip()):
        raise ValueError(
            f"Unknown cluster {cluster!r}; allowed: {', '.join(CLUSTERS)}, custom:<name>"
        )
    return cluster


def normalize_engine(value: str, available: set[str]) -> str:
    value = value.strip()
    if value in available:
        return value
    provider, sep, model = value.partition("/")
    if sep and model in available and provider == inference_service(model):
        return model
    raise ValueError(f"Unknown API engine {value!r}; available: {', '.join(sorted(available))}")


def discovery(engines=None) -> dict:
    engines = engines if engines is not None else Engines().api
    return {
        "engines": [
            {
                "id": item.id,
                "provider": item.service or inference_service(item.model or item.id),
                "model": item.model or item.id,
                "enabled": item.enabled,
                "aliases": [f"{inference_service(item.id)}/{item.id}"]
                if inference_service(item.id)
                else [],
                "availability": "not_checked",
            }
            for item in sorted(engines, key=lambda item: item.id)
        ],
        "clusters": {
            "built_in": CLUSTERS,
            "extension": "custom:<name>",
            "name_rule": "A nonempty name is required after custom:.",
        },
    }
