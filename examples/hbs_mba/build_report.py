"""Build a private LaTeX case study from a real HBS collection.

Run from the repository root with PYTHONPATH=src. This script makes no model calls.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from aivis.config import Config
from aivis.metrics import (
    avg_first_position,
    mention_rate,
    recommendation_rate,
    share_of_voice,
)
from aivis.report_context import build_report_context
from aivis.models import SampleObservations
from aivis.store import Store, write_json


def tex(value: object) -> str:
    if value is None:
        return "---"
    replacements = {
        "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
        "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
        "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
        "\u2014": "---", "\u2013": "--", "\u2019": "'", "\u2018": "'",
        "\u201c": "``", "\u201d": "''", "\u2022": r"\textbullet{}",
        "\u2265": r"$\geq$", "\u2264": r"$\leq$", "\u2192": r"$\rightarrow$",
        "\u202f": " ", "\u00a0": " ",
        "★": r"$\star$", "⭐": r"$\star$", "✅": r"$\checkmark$",
        "❌": r"$\times$", "⚠": "[caution]", "\ufe0f": "",
    }
    return "".join(replacements.get(char, char) for char in str(value))


def table(headers: list[str], rows: list[list[object]], widths: str) -> str:
    row_end = " \\\\\n"
    return (
        "\\begin{longtable}{" + widths + "}\n\\toprule\n"
        + " & ".join(tex(x) for x in headers) + row_end + "\\midrule\n\\endhead\n"
        + "".join(" & ".join(tex(x) for x in row) + row_end for row in rows)
        + "\\bottomrule\n\\end{longtable}\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="last-complete")
    parser.add_argument("--review", type=Path, help="Explicitly attributed review supplement")
    args = parser.parse_args()
    project = Path(__file__).resolve().parent
    audit = json.loads((project / "private" / "ep-audit.json").read_text())
    store = Store(project / ".aivis")
    run_id = store.resolve_run(args.run)
    run = store.load_run(run_id)
    if audit["run_id"] != run_id:
        raise SystemExit("The EP audit must belong to the selected run.")
    config = Config.model_validate(run.config_snapshot)
    context = build_report_context(store, run_id, config)
    if run.status != "complete":
        raise SystemExit("A complete collection is required.")
    version = store.latest_judge_version(run_id)
    extraction = store.load_extraction(run_id, version)
    config = Config.model_validate(extraction.config_snapshot)
    samples = list(store.iter_samples(run_id))
    observations = store.load_observations(run_id, version)
    automated_count = len(observations)
    review = None
    if args.review:
        review = json.loads(args.review.read_text())
        audited = SampleObservations.model_validate(review["observation"])
        sample = next(s for s in samples if s.sample_id == audited.sample_id)
        if (review["run_id"] != run_id
                or sha256(sample.response_text.encode()).hexdigest() != review["response_sha256"]
                or audited.sample_id in {o.sample_id for o in observations}
                or {b.brand for b in audited.brands} != {b.name for b in config.tracked_brands}):
            raise SystemExit("Review must match an unjudged source answer and tracked brands.")
        observations.append(audited)
    if {o.sample_id for o in observations} != {s.sample_id for s in samples}:
        raise SystemExit("Complete judgment or an explicitly attributed supplement is required.")
    obs = {item.sample_id: {b.brand: b for b in item.brands} for item in observations}
    prompts = sorted(run.prompt_snapshot, key=lambda p: (p.cluster, p.prompt_id))
    labels = {p.prompt_id: f"P{i:02}" for i, p in enumerate(prompts, 1)}
    by_prompt = {p.prompt_id: p for p in prompts}
    focal = config.brand.name
    output = project / "private"
    output.mkdir(exist_ok=True)

    def metrics(rows):
        return [
            {"brand": brand.name, **{
                name: asdict(fn(rows, observations, brand.name))
                for name, fn in (
                    ("mention_pct", mention_rate),
                    ("recommendation_pct", recommendation_rate),
                    ("share_of_voice_pct", share_of_voice),
                    ("average_first_position", avg_first_position),
                )
            }} for brand in config.tracked_brands
        ]

    scopes = {
        "Unbranded": [s for s in samples if by_prompt[s.prompt_id].cluster
                      in {"category", "use_case"}],
        "HBS named": [s for s in samples if by_prompt[s.prompt_id].cluster
                      in {"branded", "comparison"}],
    }
    scope_metrics = {name: metrics(rows) for name, rows in scopes.items()}
    worked = next(s for s in samples if s.sample_id == "16119be62658f247")
    headings = re.findall(r"^\d+\. \*\*.+?\*\*.*$", worked.response_text, re.MULTILINE)
    worked_text = (
        "The question below is P11 in this report (stable prompt ID \\texttt{"
        + tex(worked.prompt_id) + "}). It is a use-case prompt, and it never names HBS.\n"
        + "\\begin{quote}" + tex(by_prompt[worked.prompt_id].text) + "\\end{quote}\n"
        + "We sent this exact prompt three times to each collection model. Consider "
        "GPT-4o's first saved answer, sample \\texttt{" + worked.sample_id + "}. "
        "The following are its five numbered school headings, quoted from the saved "
        "text; the intervening explanations are omitted here.\n\\begin{quote}\n"
        + "\\par\n".join("\\textbf{" + tex(line.replace("**", "")) + "}"
                           for line in headings) + "\n\\end{quote}\n"
        + "The complete answer contains no HBS mention. The judge then reads that "
        "answer against the eight-school vocabulary. Here are the actual saved "
        "version-3 observations, arranged in the configured school order:\n"
        + table(["School", "Mentioned", "Framing", "Position"], [
            [b.name, "yes" if obs[worked.sample_id][b.name].mentioned else "no",
             obs[worked.sample_id][b.name].framing,
             obs[worked.sample_id][b.name].first_position]
            for b in config.tracked_brands
        ], "p{0.46\\linewidth}lp{0.19\\linewidth}r")
        + "Notice two details. First, absent is a measured outcome here: HBS has "
        "\\texttt{mentioned=false} and \\texttt{framing=not\\_mentioned}. That differs "
        "from a missing judge answer, which aivis treats as unknown. Second, Tepper "
        "appears fourth in the model's list but is outside our tracked vocabulary. "
        "Kellogg therefore receives tracked first-position 4, although its numbered "
        "heading is 5.\n\n"
        "For HBS, this sample adds one to the answer denominator, zero to the mention "
        "numerator, and zero to the recommendation numerator. It is also a competitive "
        "gap for each tracked school recommended in it. To identify a repeated gap, "
        "we check the other repetitions of the same prompt and model; we do not "
        "extrapolate from this one answer.\n"
    )
    example_rows = []
    for engine in run.plan.engines:
        rows = [s for s in samples if s.prompt_id == worked.prompt_id and s.engine == engine]
        example_rows.append([
            engine, len(rows), sum(obs[s.sample_id][focal].mentioned for s in rows),
            sum(obs[s.sample_id][focal].framing == "recommended" for s in rows),
        ])
    worked_text += table(["P11 model", "Answers", "HBS mentions", "HBS rec."],
                         example_rows, "p{0.38\\linewidth}rrr")
    worked_text += (
        "Two GPT-4o repetitions omit HBS while recommending Stanford, Haas, and MIT "
        "Sloan. The gap table later lists those competitors separately, each with "
        "2/3 answers. Those rows share evidence; they are not independent sets of "
        "two omissions. The full saved answer can be retrieved with the evidence "
        "command in the previous section.\n"
    )
    unbranded = scopes["Unbranded"]
    n = len(unbranded)
    mentioned = sum(obs[s.sample_id][focal].mentioned for s in unbranded)
    recommended = sum(obs[s.sample_id][focal].framing == "recommended" for s in unbranded)
    total_mentions = sum(b.mentioned for s in unbranded for b in obs[s.sample_id].values())
    metric_text = (
        f"For the HBS unbranded slice in this PDF, $N={n}$ answers, "
        f"$M_{{\\mathrm{{HBS}}}}={mentioned}$ mentions, and "
        f"$Q_{{\\mathrm{{HBS}}}}={recommended}$ recommendations. "
        "These counts include the explicitly attributed one-answer supplement "
        "explained in the next section.\n"
        "\\begin{align*}\n"
        + rf"\text{{Mention rate}} &= 100\times {mentioned}/{n} = {100*mentioned/n:.1f}\%,\\"
        + "\n"
        + rf"\text{{Recommendation rate}} &= 100\times {recommended}/{n} = {100*recommended/n:.1f}\%,\\"
        + "\n"
        + rf"\text{{Recommendation given mention}} &= 100\times {recommended}/{mentioned} = {100*recommended/mentioned:.1f}\%,\\"
        + "\n"
        + rf"\text{{Share of voice}} &= 100\times {mentioned}/{total_mentions} = {100*mentioned/total_mentions:.1f}\%."
        + "\n\\end{align*}\n"
    )
    tutorial = (project / "tutorial.tex").read_text()
    tutorial = tutorial.replace("@@WORKED_EXAMPLE@@", worked_text)
    tutorial = tutorial.replace("@@METRIC_WALKTHROUGH@@", metric_text)
    gaps = []
    for prompt in prompts:
        if prompt.cluster not in {"category", "use_case"}:
            continue
        for engine in run.plan.engines:
            rows = [s for s in samples if s.prompt_id == prompt.prompt_id and s.engine == engine]
            for brand in config.competitors:
                matches = [s.sample_id for s in rows
                           if obs[s.sample_id][brand.name].framing == "recommended"
                           and (not obs[s.sample_id][focal].mentioned
                                or obs[s.sample_id][focal].framing == "negative")]
                if len(matches) >= 2:
                    gaps.append({"prompt": labels[prompt.prompt_id], "engine": engine,
                                 "competitor": brand.name, "gap_samples": len(matches),
                                 "n": len(rows), "sample_ids": matches})
    gaps.sort(key=lambda g: (-g["gap_samples"], g["prompt"], g["engine"], g["competitor"]))
    duplicate_groups = []
    for prompt in prompts:
        for engine in run.plan.engines:
            texts = [s.response_text for s in samples
                     if s.prompt_id == prompt.prompt_id and s.engine == engine]
            if len(set(texts)) < len(texts):
                duplicate_groups.append({"prompt": labels[prompt.prompt_id], "engine": engine,
                                         "unique": len(set(texts)), "n": len(texts)})
    source_hashes = {
        str(p.relative_to(project)): sha256(p.read_bytes()).hexdigest()
        for p in sorted((store.runs / run_id).rglob("*.json"))
    }
    write_json(output / "report-context.json", context)
    write_json(output / "study-summary.json", {
        "run_id": run_id, "judge_version": version, "scope_metrics": scope_metrics,
        "repeated_competitive_gaps": gaps, "identical_response_groups": duplicate_groups,
        "prompt_labels": labels, "source_sha256": source_hashes,
        "automated_observations": automated_count, "review_supplement": review,
    })
    chunks = [r"""\documentclass[11pt]{article}
\usepackage[T1]{fontenc}
\usepackage[utf8]{inputenc}
\usepackage{lmodern,microtype,booktabs,longtable,array,xcolor,geometry,fancyhdr,xurl,amssymb}
\usepackage{amsmath,listings,tikz,pgfplots}
\pgfplotsset{compat=1.18}
\usetikzlibrary{positioning}
\lstset{basicstyle=\ttfamily\footnotesize,breaklines=true,columns=fullflexible,
  keepspaces=true,showstringspaces=false,frame=single,rulecolor=\color{black!20},
  backgroundcolor=\color{black!2},xleftmargin=5pt,xrightmargin=5pt}
@@SYNTAX@@
\usepackage[colorlinks=true,linkcolor=blue,urlcolor=blue]{hyperref}
\geometry{margin=0.85in}
\setlength{\parindent}{0pt}
\setlength{\parskip}{6pt}
\setlength{\emergencystretch}{3em}
\setlength{\headheight}{14pt}
\pagestyle{fancy}\fancyhf{}\fancyhead[L]{aivis / an operator's worked manual}\fancyfoot[C]{\thepage}
\title{Using aivis at Work\\An Operator's Manual\\\large The HBS MBA Study, from Brief to Evidence}
\author{A practical workflow using real Expected Parrot calls}
\date{""" + tex(run.started_at[:10]) + r"""}
\begin{document}
\maketitle
You have been asked to find out whether AI assistants mention and recommend your
company's product. This manual shows how to turn that assignment into a defined
study, execute it with aivis, check the evidence, and return useful findings to a
business stakeholder. It assumes you are comfortable with Python and a terminal;
it does not assume you already know how AI visibility should be measured.

The running example is an elite MBA study with Harvard Business School as the
focal brand. The answers were collected through real Expected Parrot jobs. The
example includes the problems encountered, the fixes, and the remaining
limitations---the information a colleague needs to operate this process for real.

\textbf{How to read this manual.} Part I follows the job from stakeholder brief
through commands, one traced answer, metric arithmetic, and handoff. Part II
contains the discovery-first, eight-model HBS results. Part III preserves the
earlier two-model pilot and its lessons. The appendices preserve the exact questions and
selected evidence. If you already have the project, the saved-study commands let
you inspect it without buying another collection.
\clearpage
\tableofcontents
\clearpage
@@TUTORIAL@@
@@BROAD_RESULTS@@
\clearpage
\fancyhead[L]{aivis / HISTORICAL TWO-MODEL PILOT}
\part{The earlier two-model pilot: results and lessons}
The following tables describe the two API models' returned answers to the saved
MBA questions. They are observations of model output, not a ranking of business
schools. Read them with the measurement and review policies established in Part I.

\textbf{Collection limit:} EP recorded a 1,000-token output budget. Of Claude's
36 answers, 24 stopped at that limit; the other 12 ended normally. All 36 GPT-4o
answers ended normally. Rates describe the returned text, including those cutoffs.
This limits cross-model comparisons; Part II uses an adequate output budget in a
separate expanded study. The original answers are preserved as collected.

\section{Study design and coverage}
""",
        table(["Item", "Observed / configured"], [
            ["Run", run_id], ["Collection started (UTC)", run.started_at],
            ["Collection completed (UTC)", run.finished_at],
            ["Answers", f"{len(samples)} successful / 72 planned"],
            ["Automated judgments", f"{automated_count} / {len(samples)}"],
            ["Explicit review supplement", f"{len(observations)-automated_count} answer(s)"],
            ["Collection models", ", ".join(run.plan.engines)],
            ["Judge", f"{extraction.judge_model}; version {version}; {extraction.implementation}"],
            ["Repetitions", "3 per prompt per model"],
            ["Fresh collection / private EP results", "Enabled / enabled"],
            ["Identical-response groups", len(duplicate_groups)],
            ["EP-reported total cost, including recovery",
             f"USD {audit['total_reported_cost_usd']:.4f} (see ep-audit.json)"],
        ], "p{0.32\\linewidth}p{0.60\\linewidth}"),
        r"""Eight prompts never name HBS (48 answers). Four explicitly name HBS (24 answers).
The unbranded group is the primary visibility measure. The named group diagnoses
framing when the school is already under discussion. Prompts and models have equal
weight within each group; weights do not represent measured applicant search volumes.
Repetitions measure answer variation on this prompt library, not independent applicants.
University shorthand is mapped to its business school in this MBA context.
""",
    ]
    if review:
        chunks.append(
            "\\subsection*{Explicit review supplement}\n"
            "The canonical automated store has 71 valid observations and retains one unresolved "
            "extraction. For this report only, Codex reviewed that saved answer; its reviewed "
            "observation is stored separately in review.json with a source-text SHA-256 hash. "
            "Tables below use the 71 automated observations plus this one attributed supplement. "
            "No finalized sample or automated observation was overwritten. The canonical CLI "
            "report continues to withhold aggregate metrics affected by the missing judgment.\n\n"
            "Reviewed sample: \\texttt{" + tex(review["observation"]["sample_id"]) + "}. "
            + tex(review["reason"]) + "\n"
        )
    interpretation = output / "interpretation.tex"
    if interpretation.exists():
        chunks.append(interpretation.read_text())
    for scope, rows in scopes.items():
        chunks.append("\\clearpage\n\\section{" + tex(scope) + " results}\n")
        chunks.append(f"Answer denominator: {len(rows)}. All percentages use successful, judged answers.\n")
        brand_rows = []
        for b in scope_metrics[scope]:
            brand_rows.append([b["brand"], b["mention_pct"]["value"],
                               b["recommendation_pct"]["value"],
                               b["share_of_voice_pct"]["value"],
                               b["average_first_position"]["value"]])
        chunks.append(table(["School", "Mention %", "Rec. %", "SOV %", "Position"], brand_rows,
                            "p{0.46\\linewidth}rrrr"))
        chunks.append(r"""Mention and recommendation columns are percentages of answers.
SOV is the school's fraction of all tracked school--answer mentions, counting each
school at most once per answer. Position is mean first-appearance order among tracked
schools in answers that mention the school; it is not an explicit recommendation rank.
""")
        engine_rows = []
        for engine in run.plan.engines:
            subset = [s for s in rows if s.engine == engine]
            hbs = metrics(subset)[0]
            engine_rows.append([engine, len(subset), hbs["mention_pct"]["value"],
                                hbs["recommendation_pct"]["value"]])
        chunks.append(table(["Model", "Answers", "HBS mention ", "HBS rec. "], engine_rows,
                            "p{0.39\\linewidth}rrr"))
    chunks.append(r"\section{Historical pilot: prompt-level HBS results}")
    chunks.append("These are the earlier GPT-4o and Claude pilot answers only. "
                  "For the current eight-model prompt comparison, including Gemini, Llama, "
                  "and Qwen, see Section~\\ref{sec:eight-prompt-results}. "
                  "Each row has three answers and is directional. "
                  "Pilot prompt texts follow in the appendix.\n")
    prompt_rows = []
    for p in prompts:
        for engine in run.plan.engines:
            rows = [s for s in samples if s.prompt_id == p.prompt_id and s.engine == engine]
            outcomes = [obs[s.sample_id][focal] for s in rows]
            prompt_rows.append([labels[p.prompt_id], p.cluster, engine,
                                f"{sum(o.mentioned for o in outcomes)}/{len(rows)}",
                                f"{sum(o.framing == 'recommended' for o in outcomes)}/{len(rows)}"])
    chunks.append(table(["Prompt", "Cluster", "Model", "Mention", "Rec."], prompt_rows,
                        "llp{0.29\\linewidth}rr"))
    chunks.append(r"\section{Repeated competitive gaps}")
    chunks.append(r"""A gap is an answer where a competitor is recommended and HBS is absent or
negatively framed. This table includes only unbranded prompt--model cells with at
least two such answers for a competitor. Cells contain three repetitions; competitors
can share the same underlying answer. This is a descriptive screening rule, not a
significance test. Neutral HBS mentions do not count as gaps under this definition.
""")
    if gaps:
        chunks.append(table(["Prompt", "Model", "Competitor", "Gaps"], [
            [g["prompt"], g["engine"], g["competitor"], f"{g['gap_samples']}/{g['n']}"]
            for g in gaps], "lp{0.25\\linewidth}p{0.39\\linewidth}r"))
    else:
        chunks.append("No cells meet this screening rule.\n")
    chunks.append(r"\section{Limits and next measurement}")
    chunks.append(r"""This is one baseline, so it provides no evidence of improvement or decline.
The prompts are analyst selected and the eight tracked schools are not an exhaustive
market definition. API outputs differ from consumer ChatGPT and Claude products with
search, memory, personalization, or other system instructions. No live search was
requested. Model statements about costs, careers, admissions, or educational methods
have not been independently verified here.

The extraction judge can make mistakes, especially when an answer mixes endorsement
with caveats. Validate decision-critical examples against the saved response text.
Keep collection settings, prompts, aliases, and judge version fixed for a future
comparison. Use a new observation version if the extraction method changes. Extend
the prompt library in a separately identified study before generalizing to other
applicant populations or countries.

\appendix
\clearpage
\fancyhead[L]{aivis / shared prompts and historical pilot evidence}
\section{Exact prompt library}
""")
    for p in prompts:
        chunks.append("\\subsection*{" + labels[p.prompt_id] + " / " + tex(p.cluster) + "}\n"
                      + tex(p.text) + "\n\n{\\small Stable ID: \\texttt{" + tex(p.prompt_id) + "}}\n")
    chunks.append(r"\section{Selected saved evidence}")
    chunks.append("The following saved responses are selected for audit, not as a representative sample. "
                  "They are reproduced in full as received, including provider output cutoffs. "
                  "Priority is given to unbranded answers without HBS endorsement, followed by "
                  "one answer per remaining prompt, up to six total. Full evidence is in the local store.\n")
    selected = []
    for s in sorted(scopes["Unbranded"], key=lambda s: (
        obs[s.sample_id][focal].framing == "recommended", labels[s.prompt_id], s.engine,
        s.sample_index,
    )):
        if s.prompt_id not in {x.prompt_id for x in selected}:
            selected.append(s)
        if len(selected) == 6:
            break
    for s in selected:
        chunks.append("\\subsection*{" + labels[s.prompt_id] + " / " + tex(s.engine)
                      + " / repetition " + str(s.sample_index + 1) + "}\n")
        chunks.append("{\\small Sample: \\texttt{" + tex(s.sample_id) + "}; HBS framing: "
                      + tex(obs[s.sample_id][focal].framing) + "}\n\n")
        chunks.append("{\\small\n" + tex(s.response_text) + "\n}\n")
    chunks.append(r"\section{Audit and reproduction}")
    chunks.append("Run identifier: \\texttt{" + tex(run_id) + "}. "
                  "The local report-context.json contains the canonical report and evidence links. "
                  "study-summary.json contains separate scope metrics, gap evidence IDs, "
                  "prompt labels, and SHA-256 hashes of every run JSON source. "
                  "All provider responses and this report remain in ignored local directories.\n")
    chunks.append("Extraction method hash: \\url{" + extraction.method_hash + "}.\n")
    chunks.append("\\end{document}\n")
    syntax = (project.parents[1] / "docs/manual/aivis-listings.tex").read_text()
    document = "\n".join(chunks).replace("@@TUTORIAL@@", tutorial).replace("@@SYNTAX@@", syntax)
    broad_path = project / "broad/private/broad-results.tex"
    document = document.replace("@@BROAD_RESULTS@@", broad_path.read_text() if broad_path.exists() else "")
    (output / "hbs-mba-study.tex").write_text(document, encoding="utf-8")
    print(f"Wrote {output / 'hbs-mba-study.tex'}")
    print(f"Run {run_id}; {len(samples)} answers; judge v{version}; {len(gaps)} gap rows")


if __name__ == "__main__":
    main()
