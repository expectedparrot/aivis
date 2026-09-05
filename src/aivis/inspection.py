"""Select bounded reporting slices from the canonical analytic context."""

from __future__ import annotations

import csv
import io
import json

from .models import ReportInspection

VIEWS = ["coverage", "metrics", "prompts", "evidence", "methodology", "run", "engines", "clusters"]


def inspect_context(
    context: dict,
    view: str,
    *,
    brand: str | None = None,
    engine: str | None = None,
    cluster: str | None = None,
    prompt_id: str | None = None,
    evidence_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> ReportInspection:
    if view not in VIEWS:
        raise ValueError(f"Unknown view {view!r}; allowed: {', '.join(VIEWS)}")
    if not 1 <= limit <= 1000 or offset < 0:
        raise ValueError("limit must be 1–1000 and offset must be nonnegative")
    supported = {
        "metrics": {"brand", "engine", "cluster"},
        "prompts": {"engine", "cluster", "prompt_id"},
        "evidence": {"brand", "engine", "cluster", "prompt_id", "evidence_id"},
        "engines": {"engine"},
        "clusters": {"cluster"},
    }
    filters = {
        "brand": brand,
        "engine": engine,
        "cluster": cluster,
        "prompt_id": prompt_id,
        "evidence_id": evidence_id,
    }
    invalid = [
        key
        for key, value in filters.items()
        if value is not None and key not in supported.get(view, set())
    ]
    if invalid:
        raise ValueError(f"View {view} does not support filters: {', '.join(invalid)}")
    if view == "metrics":
        metrics = context["metrics"]
        if engine and cluster:
            rows = metrics["by_engine_cluster"].get(engine, {}).get(cluster, [])
        elif engine:
            rows = metrics["by_engine"].get(engine, [])
        elif cluster:
            rows = metrics["by_cluster"].get(cluster, [])
        else:
            rows = metrics["overall"]
        rows = [
            dict(row, engine=engine, cluster=cluster)
            for row in rows
            if brand is None or row["brand"].casefold() == brand.casefold()
        ]
    elif view == "prompts":
        rows = [
            {k: v for k, v in row.items() if k != "observed_focal_outcomes"}
            for row in context["prompt_outcomes"]
        ]
    elif view == "evidence":
        rows = context["evidence"]
        if brand:
            rows = [
                dict(
                    row,
                    brand_observations=[
                        b
                        for b in row["brand_observations"]
                        if b["brand"].casefold() == brand.casefold()
                    ],
                )
                for row in rows
            ]
            rows = [row for row in rows if row["brand_observations"]]
    elif view == "engines":
        rows = context["coverage"]["by_engine"]
    elif view == "clusters":
        rows = [{"cluster": key} for key in sorted(context["metrics"]["by_cluster"])]
    else:
        rows = [context[view]]
    if view != "metrics":
        for key in ("engine", "cluster", "prompt_id", "evidence_id"):
            value = filters[key]
            if value is not None:
                rows = [row for row in rows if row.get(key) == value]
    # Sort independently of store traversal and configuration ordering.
    rows = sorted(
        rows,
        key=lambda row: tuple(
            str(row.get(key, ""))
            for key in ("brand", "prompt_id", "engine", "cluster", "evidence_id")
        ),
    )
    return ReportInspection(
        run_id=context["run"]["run_id"],
        view=view,
        reportability=context["reportability"],
        rows=rows[offset : offset + limit],
        total=len(rows),
        offset=offset,
        limit=limit,
        next_offset=offset + limit if offset + limit < len(rows) else None,
    )


def metrics_csv(inspection: ReportInspection) -> str:
    output = io.StringIO(newline="")
    names = [
        "share_of_voice_pct",
        "mention_rate_pct",
        "recommendation_rate_pct",
        "recommendation_given_mention_pct",
        "average_first_position",
    ]
    columns = ["run_id", "reportability", "brand", "engine", "cluster"] + [
        f"{name}_{field}" for name in names for field in ("value", "n", "small_sample")
    ]
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    for row in inspection.rows:
        flat = {key: row.get(key) for key in ("brand", "engine", "cluster")}
        flat.update(run_id=inspection.run_id, reportability=inspection.reportability["status"])
        for name in names:
            flat.update({f"{name}_{key}": value for key, value in row[name].items()})
        writer.writerow(flat)
    return output.getvalue()


def check_output_size(inspection: ReportInspection, max_bytes: int) -> None:
    if (
        len(
            json.dumps(inspection.model_dump(mode="json"), ensure_ascii=False, indent=4).encode(
                "utf-8"
            )
        )
        + 2048
        > max_bytes
    ):
        raise ValueError(
            "View exceeds --max-bytes; reduce --limit or --excerpt-chars, "
            "or use filters and --offset"
        )
