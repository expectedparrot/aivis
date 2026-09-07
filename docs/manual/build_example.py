"""Build the manual's authored fixtures and real CLI reports without inference."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shlex
import tempfile
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from aivis import __version__
from aivis.cli import app
from aivis.config import APIEngine, load_config, save_config
from aivis.extract import assemble_observations, extract_run
from aivis.models import RunPlan, Sample
from aivis.store import Store, write_json
from aivis.util import sample_id

PROMPTS = [
    ("Where can I hire a freelance developer for a small business?", "category"),
    ("Which service should I use for recurring design work?", "category"),
    ("How does Northstar compare with TaskHarbor?", "comparison"),
    ("Is Northstar suitable for a one-off project?", "branded"),
    ("Where can I find a specialist for an urgent project?", "use_case"),
    ("How should I hire a freelancer on a limited budget?", "use_case"),
]
ENGINES = ["demo-model-a", "demo-model-b"]


def tex(value: object) -> str:
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(char, char) for char in str(value))


def seed_run(store: Store, week: int) -> str:
    """Author answers and judgments; never collect or judge with a model."""
    timestamp = f"2026-09-{1 if week == 1 else 8:02d}T09:00:00Z"
    rid = timestamp.replace(":", "-") + "-demo"
    config = load_config(store.project)
    prompts = store.load_prompts()
    with (
        store.locked(),
        patch("aivis.store.new_run_id", return_value=rid),
        patch("aivis.store.utc_now", return_value=timestamp),
    ):
        run = store.start_run(
            RunPlan(prompts=len(prompts), engines=ENGINES, samples_per_prompt=5),
            config,
            notes="SYNTHETIC MANUAL FIXTURE: authored answers and labels; no model inference.",
            prompts=prompts,
        )
        observations = {}
        for prompt in prompts:
            for engine in ENGINES:
                for index in range(5):
                    frames = {}
                    if index < 3:
                        frames["Northstar"] = "recommended" if index < 2 else "neutral"
                    if index in (1, 3, 4):
                        frames["TaskHarbor"] = "recommended" if index > 2 else "neutral"
                    if index == 4:
                        frames["ExpertLane"] = "neutral"
                    if week == 2 and engine == ENGINES[0]:
                        if prompt.text == PROMPTS[0][0]:
                            frames.pop("Northstar", None)
                            frames["TaskHarbor"] = "recommended"
                        elif prompt.text == PROMPTS[1][0]:
                            frames["Northstar"] = "recommended" if index < 4 else "neutral"
                            frames.pop("TaskHarbor", None)
                            if index in (3, 4):
                                frames["TaskHarbor"] = "recommended"
                    names = [brand.name for brand in config.tracked_brands if brand.name in frames]
                    sentences = [
                        f"{name} is a strong choice for this request."
                        if frames[name] == "recommended"
                        else f"{name} is another available service."
                        for name in names
                    ]
                    sid = sample_id(rid, prompt.prompt_id, engine, index)
                    sample = Sample(
                        sample_id=sid,
                        run_id=rid,
                        prompt_id=prompt.prompt_id,
                        engine=engine,
                        sample_index=index,
                        collected_at=timestamp,
                        collector="edsl",
                        status="ok",
                        response_text="Synthetic teaching answer. " + " ".join(sentences),
                    )
                    store.write_sample(sample)
                    observations[sid] = assemble_observations(
                        sample,
                        config,
                        {"mentioned": names, "mention_order": names, "cited_domains": []},
                        frames,
                    ).model_copy(update={"extracted_at": timestamp})
        store.finalize_run(run.run_id)
        extract_run(store, rid, config, judge=lambda samples, cfg: observations)
    return rid


def build(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    # Every build creates a fresh fixture project; finalized samples are never replaced.
    demo = Path(tempfile.mkdtemp(prefix="example-", dir=output)).resolve()
    project = demo / ".aivis"
    runner = CliRunner()
    transcript = []

    def command(*args: str) -> dict:
        invocation = ["--project", str(project), *args]
        result = runner.invoke(app, invocation)
        if result.exit_code != 0:
            raise RuntimeError(f"Manual command failed: {shlex.join(args)}\n{result.stdout}")
        envelope = json.loads(result.stdout)
        transcript.append({"argv": ["aivis", *invocation], "response": envelope})
        return envelope["data"]

    with (
        patch("aivis.cli.load_local_env", return_value={}),
        patch(
            "aivis.collect.edsl_collector.EDSLCollector.collect",
            side_effect=AssertionError("Manual builds must not collect from models"),
        ),
        patch(
            "aivis.extract._edsl_judge",
            side_effect=AssertionError("No live judge in manual builds"),
        ),
    ):
        command(
            "init",
            "--brand",
            "Northstar",
            "--competitors",
            "TaskHarbor,ExpertLane",
            "--no-generate",
        )
        csv_path = demo / "prompts.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["text", "cluster"])
            writer.writerows(PROMPTS)
        command("prompts", "import", str(csv_path))
        config = load_config(project)
        config.engines.api = [APIEngine(id=name) for name in ENGINES]
        config.judge.model = "authored-demo-judge"
        save_config(project, config)
        command("configure", "--engines", ",".join(ENGINES), "--samples-per-prompt", "5")
        command("capabilities")
        plan = command("run", "--dry-run")
        assert plan["collection_calls"] == 60 and plan["judge_first_pass_calls"] == 120
        store = Store(project)
        before, after = seed_run(store, 1), seed_run(store, 2)
        assert not store.fsck()
        first = command("report", "--run", before)
        second = command("report", "--run", after)
        summary = command("diff", "--from", before, "--to", after)
        gaps = command("diff", "--from", before, "--to", after, "--view", "gaps")
        prompts = command("diff", "--from", before, "--to", after, "--view", "prompts")
        evidence = command(
            "diff",
            "--from",
            before,
            "--to",
            after,
            "--view",
            "evidence",
            "--evidence-id",
            gaps["rows"][0]["evidence_ids"][0],
        )
        command("extract", "--run", after, "--estimate")
        command("export", "--run", after, "--format", "csv", "--out", str(demo / "csv"))
        command(
            "report-context",
            "--run",
            after,
            "--out",
            str(demo / "context.json"),
            "--evidence-limit",
            "0",
        )

    def northstar(snapshot):
        return next(row for row in snapshot["brands"] if row["brand"] == "Northstar")

    old, new = northstar(first), northstar(second)
    assert old["mention_rate"]["value"] == 60.0 and new["mention_rate"]["value"] == 58.3
    assert old["recommendation_rate"]["value"] == new["recommendation_rate"]["value"] == 40.0
    assert summary["comparability"]["status"] == "comparable"
    assert gaps["rows"][0]["gap_samples"] == 5 and gaps["rows"][0]["successful_samples"] == 5
    results = {
        "before": first,
        "after": second,
        "diff": summary,
        "gaps": gaps,
        "prompts": prompts,
        "evidence": evidence,
        "synthetic": True,
        "aivis_version": __version__,
    }
    write_json(output / "results.json", results)
    write_json(output / "commands.json", {"synthetic": True, "commands": transcript})
    (output / "version.tex").write_text(r"\newcommand{\AivisVersion}{" + tex(__version__) + "}\n")
    lines = [r"\begin{tabular}{lrrr}\toprule Metric & Week 1 & Week 2 & Change (pp) \\\midrule"]
    for name, key in (
        ("Mention rate", "mention_rate"),
        ("Recommendation rate", "recommendation_rate"),
        ("Share of voice", "sov"),
    ):
        a, b = old[key]["value"], new[key]["value"]
        lines.append(f"{name} & {a:.1f} & {b:.1f} & {b - a:+.1f}" + r" \\")
    lines.append(r"\bottomrule\end{tabular}")
    (output / "metrics.tex").write_text("\n".join(lines) + "\n")
    lines = [
        r"\begin{tabular}{p{.43\linewidth}rrr}\toprule Prompt (demo-model-a) & Before & After & Change \\\midrule"
    ]
    for text, _ in PROMPTS[:2]:
        row = next(
            row for row in prompts["rows"] if row["prompt"] == text and row["engine"] == ENGINES[0]
        )
        change = row["recommendation_rate"]
        lines.append(
            tex(text)
            + f" & {change['before']['value']:.1f} & {change['after']['value']:.1f} & {change['delta_pp']:+.1f}"
            + r" \\"
        )
    lines.append(r"\bottomrule\end{tabular}")
    (output / "prompt-changes.tex").write_text("\n".join(lines) + "\n")
    (output / "evidence.txt").write_text(evidence["rows"][0]["exact_response_excerpt"] + "\n")
    (output / "inspect-example.txt").write_text(
        shlex.join(
            [
                "aivis",
                "--project",
                str(project.relative_to(output.parent)),
                "diff",
                "--view",
                "gaps",
            ]
        )
        + "\n"
    )
    with (output / "rates.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["week", "mention", "recommendation"])
        for week, row in enumerate((old, new), 1):
            writer.writerow(
                [week, row["mention_rate"]["value"], row["recommendation_rate"]["value"]]
            )
    source_root = Path(__file__).resolve().parents[2] / "src" / "aivis"
    write_json(
        output / "build-manifest.json",
        {
            "aivis_version": __version__,
            "synthetic": True,
            "project": str(project),
            "source_sha256": {
                str(path.relative_to(source_root)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(source_root.rglob("*.py"))
            },
            "results_sha256": hashlib.sha256((output / "results.json").read_bytes()).hexdigest(),
        },
    )
    print(f"Verified offline example: 120 synthetic answers; artifacts in {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("build"))
    build(parser.parse_args().out.resolve())
