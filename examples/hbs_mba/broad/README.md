# Discovery-first, eight-model HBS study

This extension starts with HBS and no preset competitors. It uses the eight
unbranded category/use-case prompts from `../prompts.csv` across GPT-4.1,
GPT-4.1-mini, Claude Sonnet 4.6, Claude Haiku 4.5, Gemini 2.5 Flash, Gemini 2.5 Pro,
Llama 3.3 70B, and Qwen3 235B. The open models run through EP's DeepInfra service.
EP's text model catalog was checked before collection.

1. Collect one answer per prompt/model (64 planned discovery answers).
2. Discover named MBA schools from complete unbranded answers, with verbatim name
   spans verified against saved text. Review canonical names, aliases, and evidence.
3. Freeze candidates appearing in at least two source answers after resolving
   duplicate names. Do not use this frequency as a market share or ranking.
4. Collect a separate set of three fresh repetitions per prompt/model (192 planned
   measurement answers) using the frozen vocabulary. Keep discovery answers out of
   the measurement denominator.
5. Report each model and prompt, collection completion and truncation, extraction
   coverage, and evidence. Equal model weights do not represent consumer usage.

Collection explicitly sets an 8,192-token output budget and saves finish reasons
when the provider supplies them. The earlier two-model pilot used different
collection settings and a predetermined vocabulary; it is historical context, not
a directly comparable before/after baseline.

From the repository root, use `PYTHONPATH=src python -m aivis.cli` in place of
`aivis` if the local checkout is not installed. `setup.py` initializes the project
only if absent. `.aivis/` and `private/` remain ignored; no provider answers are
published by this workflow.

```sh
PYTHONPATH=src python examples/hbs_mba/broad/setup.py
aivis --project examples/hbs_mba/broad doctor
aivis --project examples/hbs_mba/broad run \
  --cluster category,use_case --no-extract --dry-run
# Paid, after authorization:
aivis --project examples/hbs_mba/broad run \
  --cluster category,use_case --no-extract
aivis --project examples/hbs_mba/broad competitors discover \
  --run DISCOVERY_RUN --category 'full-time U.S. MBA' --estimate
# Paid discovery extraction:
aivis --project examples/hbs_mba/broad competitors discover \
  --run DISCOVERY_RUN --category 'full-time U.S. MBA'
# First consolidate categories and duplicate names (one paid judge call):
aivis --project examples/hbs_mba/broad competitors discover \
  --run DISCOVERY_RUN --category 'full-time U.S. MBA' --saved --review
# Inspect the consolidated candidates, then freeze them without inference:
aivis --project examples/hbs_mba/broad competitors discover \
  --run DISCOVERY_RUN --category 'full-time U.S. MBA' \
  --saved --apply --min-samples 2

# Separate measurement with the frozen vocabulary:
aivis --project examples/hbs_mba/broad config set sampling.runs_per_prompt 3
aivis --project examples/hbs_mba/broad run --cluster category,use_case --dry-run
aivis --project examples/hbs_mba/broad doctor
# Paid, after authorization:
aivis --project examples/hbs_mba/broad run --cluster category,use_case
```

Rebuild the private worked manual from saved results without inference:

```sh
PYTHONPATH=src python examples/hbs_mba/broad/build_results.py
PYTHONPATH=src python examples/hbs_mba/build_report.py \
  --review examples/hbs_mba/private/review.json
latexmk -pdf -pdflatex='pdflatex -no-shell-escape %O %S' \
  -interaction=nonstopmode -halt-on-error \
  -outdir=examples/hbs_mba/private examples/hbs_mba/private/hbs-mba-study.tex
```

The review argument applies to the historical pilot appendix. The expanded study
uses canonical automated observations and discloses a separate label audit in the
PDF; its saved answers and audit artifacts remain private.
