"""Render the separate discovery and eight-model measurement as private LaTeX."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

from aivis.config import Config
from aivis.models import CompetitorDiscovery
from aivis.report_context import build_report_context
from aivis.store import Store, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="last-complete")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("hbs_report", root.parent / "build_report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tex, table = module.tex, module.table
    store = Store(root / ".aivis")
    rid = store.resolve_run(args.run)
    run = store.load_run(rid)
    if run.plan.samples_per_prompt != 3 or run.status == "running":
        raise SystemExit("Select the finalized three-repetition measurement, not discovery.")
    config = Config.model_validate(run.config_snapshot)
    context = build_report_context(store, rid, config)
    discovery_path = next((store.data / "discovery").glob("*/candidates.json"))
    discovered = CompetitorDiscovery.model_validate_json(discovery_path.read_text())
    discovery_run = store.load_run(discovered.run_id)
    discovery_samples = list(store.iter_samples(discovered.run_id))
    samples = list(store.iter_samples(rid))
    out = root / "private"
    write_json(out / "measurement-context.json", context)
    tags = {engine: f"M{i}" for i,engine in enumerate(run.plan.engines, 1)}
    sections = [r"""\clearpage
\fancyhead[L]{aivis / CURRENT EIGHT-MODEL STUDY}
\part{Discovery first: the expanded eight-model study}
\section{What changed in this study}
The business question is still HBS visibility among prospective full-time U.S.
MBA applicants. We now discover the competitor vocabulary from unbranded answers
and cover eight collection models. Discovery and measurement are separate runs.
The earlier two-model pilot appears later as historical context and an extraction
walkthrough; these are different instruments, so their rates are not a time trend.

\section{The model panel and collection quality}
The panel combines OpenAI, Anthropic, Google, and two open models served through
DeepInfra on EP. Local IDs identify models consistently in the store. All models
received the same eight unbranded prompts. The configured output budget is 8,192
tokens; finish reasons are checked for each returned answer.
"""]
    quality = []
    for e in config.engines.api:
        if e.id not in tags:
            continue
        rows = [s for s in samples if s.engine == e.id]
        quality.append([tags[e.id], e.id, sum(s.status == "ok" for s in rows),
                        sum(s.output_truncated for s in rows),
                        sum(not s.finish_reasons for s in rows if s.status == "ok")])
    sections.append(table(["Key", "Model / local ID", "OK / 24", "Cutoffs", "Unknown stop"],
                          quality, "lp{0.43\\linewidth}rrr"))
    sections.append("Llama maps to \\nolinkurl{meta-llama/Llama-3.3-70B-Instruct-Turbo}; "
                    "Qwen maps to \\nolinkurl{Qwen/Qwen3-235B-A22B-Instruct-2507}, both on "
                    "\\texttt{deep\\_infra}. A pooled rate weights each model equally; it "
                    "does not weight consumer usage or give independent votes to related models.\n")
    sections.append(r"\section{The competitors actually discovered}")
    sections.append(
        f"The discovery run returned {len(discovery_samples)} answers with "
        f"{sum(s.output_truncated for s in discovery_samples)} reported token cutoffs. "
        "The initial project had no competitors configured. An open-ended extraction "
        "produced names and verbatim source spans; a separate consolidation pass merged "
        "variants and excluded non-MBA entities. Codex checked that consolidation, "
        "restored Fuqua using three source answers, and merged university shorthand "
        "under the documented MBA alias policy. Raw candidates, model consolidation, "
        "and the operator review are all retained.\n\n"
        "Fourteen competitors appeared in at least two discovery answers and were "
        "frozen for measurement. McCombs appeared once and remains a documented candidate "
        "outside this threshold. Counts below deduplicate each school within an answer. "
        "They measure the discovery sample, not the subsequent measurement.\n"
    )
    sections.append(table(["Discovered competitor", "Answers / 64", "Models", "Selected"], [
        [c.name, len(c.evidence_ids), len(c.engines), "yes" if len(c.evidence_ids)>=2 else "no"]
        for c in discovered.candidates], "p{0.61\\linewidth}rrl"))
    sections.append(r"\section{Measurement coverage before interpretation}")
    coverage = context["coverage"]
    sections.append(table(["Item", "Recorded value"], [
        ["Discovery run", discovered.run_id], ["Measurement run", rid],
        ["Measurement plan", "8 prompts x 8 models x 3 repetitions = 192 answers"],
        ["Successful measurement answers", coverage["successful_samples"]],
        ["Automated observations", coverage["observation_files"]],
        ["Missing observations", coverage["missing_observations"]],
        ["Output cutoffs", coverage["output_truncated"]],
        ["Reportability", context["reportability"]["status"]],
    ], "p{0.37\\linewidth}p{0.54\\linewidth}"))
    for reason in context["reportability"]["reasons"]:
        sections.append(tex(reason) + "\n\n")
    sections.append("All tables in this expanded study use the canonical automated observations. "
                    "The earlier pilot's one-answer review supplement is not used here. "
                    "A dash means a metric is unavailable; it is never a zero.\n")
    audit_path = out / "ep-audit.json"
    if audit_path.exists():
        audit = json.loads(audit_path.read_text())
        sections.append("EP's recorded cost for the expanded discovery, measurement, "
                        "consolidation, and extraction/recovery jobs is USD "
                        + f"{audit['total_reported_cost_usd']:.4f}"
                        + ". The earlier pilot's cost is separate.\n")
    sections.append(r"\subsection{Coverage is not semantic accuracy}")
    sections.append(
        "A check of explicit HBS/Harvard mentions against the automated labels found "
        "two missed passing comparisons, in Gemini Flash sample "
        "\\texttt{71de81885c3082f6} and Gemini Pro sample \\texttt{3d735f7a1c9e2e40}. "
        "Both are answers to the career-opportunities-versus-cost prompt. The source "
        "text confirms the mentions. They are documented in \\texttt{label-audit.json}; "
        "the canonical automated labels have not been overwritten.\n\n"
        "Consequently, the pooled automated HBS mention count is 162/192 (84.4\\%); "
        "correcting these two known misses gives 164/192 (85.4\\%). For Flash the "
        "corresponding counts are 20 versus 21 of 24; for Pro, 21 versus 22 of 24. "
        "The tables and chart below show the automated values, with this sensitivity "
        "disclosed. Other brands and framing labels have not received an exhaustive "
        "manual audit. Validate labels supporting a business decision.\n"
    )
    sections.append(r"\section{How HBS varies across models}")
    focal_rows = []
    for engine in run.plan.engines:
        b = next(b for b in context["metrics"]["by_engine"][engine]
                 if b["brand"] == config.brand.name)
        focal_rows.append([tags[engine], engine, b["mention_rate_pct"]["value"],
                           b["recommendation_rate_pct"]["value"],
                           b["share_of_voice_pct"]["value"]])
    sections.append(table(["Key", "Model", "Mention %", "Rec. %", "SOV %"], focal_rows,
                          "lp{0.41\\linewidth}rrr"))
    if all(row[2] is not None and row[3] is not None for row in focal_rows):
        sections.append(
            "\\begin{center}\\begin{tikzpicture}\n"
            "\\begin{axis}[ybar,bar width=7pt,width=.94\\linewidth,height=6cm,"
            "ymin=0,ymax=105,ylabel={Percent of answers},symbolic x coords={"
            + ",".join(tags.values()) + "},xtick=data,enlarge x limits=.09,"
            "legend style={at={(.5,-.18)},anchor=north,legend columns=2},"
            "ymajorgrids=true,grid style={gray!15}]\n"
            "\\addplot[fill=blue!55,draw=blue!70] coordinates {"
            + " ".join(f"({r[0]},{r[2]})" for r in focal_rows) + "};\n"
            "\\addplot[fill=teal!60,draw=teal!80] coordinates {"
            + " ".join(f"({r[0]},{r[3]})" for r in focal_rows) + "};\n"
            "\\legend{HBS mentioned,HBS recommended}\n"
            "\\end{axis}\\end{tikzpicture}\\end{center}\n"
        )
    sections.append("Each model has 24 planned measurement answers. Mention and recommendation "
                    "rates use successful answers; incomplete extraction withholds affected "
                    "values. SOV uses tracked-school mentions within that model's answers.\n")
    sections.append(r"\section{Which schools the expanded panel mentions}")
    sections.append("The following rates pool the separate measurement answers, with equal "
                    "weight per successful sample. The tracked set has 15 schools including "
                    "HBS; this changes the SOV denominator relative to the earlier pilot.\n")
    sections.append(table(["School", "Mention %", "Rec. %", "SOV %"], [
        [b["brand"], b["mention_rate_pct"]["value"], b["recommendation_rate_pct"]["value"],
         b["share_of_voice_pct"]["value"]] for b in context["metrics"]["overall"]
    ], "p{0.60\\linewidth}rrr"))
    sections.append(r"\clearpage\section{Current study: prompt-level results across all eight models}")
    sections.append(r"\label{sec:eight-prompt-results}")
    sections.append(
        "These tables cover all 192 answers in the expanded measurement: eight unbranded "
        "prompts, eight models, and three repetitions per cell. Each entry is an automated "
        "count divided by the number of successful answers. A dash would indicate "
        "incomplete judgment coverage. The two known passing-mention misses disclosed "
        "above remain in these automated counts. Three answers per cell support "
        "inspection, not a precise population estimate.\n"
    )
    prompt_ids = {p["prompt_id"] for p in context["prompt_outcomes"]}
    prompt_panel = sorted((p for p in run.prompt_snapshot if p.prompt_id in prompt_ids),
                          key=lambda p: (p.cluster, p.prompt_id))
    prompt_labels = {p.prompt_id: f"U{i:02}" for i, p in enumerate(prompt_panel, 1)}
    outcomes = {(p["prompt_id"], p["engine"]): p for p in context["prompt_outcomes"]}
    short_models = ["GPT4.1", "GPTmini", "Sonnet", "Haiku", "G.Flash", "G.Pro", "Llama", "Qwen"]
    for title, field in [("HBS mentions", "focal_brand_mentions"),
                         ("HBS recommendations", "focal_brand_recommendations")]:
        rows = []
        for prompt in prompt_panel:
            cells = []
            for engine in run.plan.engines:
                cell = outcomes[(prompt.prompt_id, engine)]
                cells.append(f"{cell[field]}/{cell['successful_samples']}"
                             if cell["successful_samples"] and
                             cell["judged_samples"] == cell["successful_samples"] else None)
            rows.append([prompt_labels[prompt.prompt_id], *cells])
        sections.append("\\subsection*{" + title + "}\n{\\small\n" +
                        table(["Prompt", *short_models], rows, "lrrrrrrrr") + "}\n")
    sections.append(
        "GPT4.1 and GPTmini are GPT-4.1 and GPT-4.1-mini; Sonnet and Haiku are "
        "Claude Sonnet 4.6 and Haiku 4.5; G.Flash and G.Pro are Gemini 2.5 Flash "
        "and Gemini 2.5 Pro; Llama and Qwen are Llama 3.3 70B and Qwen3 235B. "
        "The model panel table gives the stored IDs. U01--U08 below identify the "
        "current unbranded prompts; historical P labels belong to the earlier pilot.\n"
    )
    sections.append(r"\subsection*{Questions behind these rows}")
    for prompt in prompt_panel:
        sections.append("\\textbf{" + prompt_labels[prompt.prompt_id] + " / " + tex(prompt.cluster)
                        + "}: " + tex(prompt.text) + "\n\n{\\small Stable ID: \\texttt{"
                        + tex(prompt.prompt_id) + "}}\\par\n")
    sections.append(r"\section{One intent across all eight models}")
    pid = "96e83d97b61a7e31"
    sections.append("For the engineering-to-technology-product-management question, each model "
                    "has three planned answers. The table gives observed counts, with judgment "
                    "coverage alongside them, so an unjudged answer cannot be mistaken for absence.\n")
    sections.append(table(["Model", "Successful", "Judged", "HBS mentions", "HBS rec."], [
        [tags[p["engine"]], p["successful_samples"], p["judged_samples"],
         p["focal_brand_mentions"], p["focal_brand_recommendations"]]
        for p in context["prompt_outcomes"] if p["prompt_id"] == pid
    ], "lrrrr"))
    sections.append("Three repetitions describe variation for this prompt, not a precise "
                    "population rate. Inspect the saved answers behind model differences before "
                    "turning them into a business recommendation. Discovery frequencies should "
                    "not be substituted for these separate measurement results.\n")
    interpretation = out / "interpretation.tex"
    if interpretation.exists():
        sections.append(interpretation.read_text())
    sections.append(r"\section{Reproducing this extension}")
    sections.append("The frozen vocabulary is in the measurement run's configuration snapshot. "
                    "The discovery directory contains raw candidates, consolidation assignments, "
                    "the operator review, and final candidates. \\texttt{measurement-context.json} "
                    "contains canonical metrics and evidence IDs. Use the run IDs above with "
                    "\\texttt{aivis report --view evidence} to inspect any conclusion.\n")
    sections.append("Discovery started at " + tex(discovery_run.started_at) + ". "
                    "These artifacts remain in the ignored study directories.\n")
    (out / "broad-results.tex").write_text("\n".join(sections))
    print(f"Rendered {rid}: {coverage['successful_samples']} answers; "
          f"{coverage['observation_files']} observations")


if __name__ == "__main__":
    main()
