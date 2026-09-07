# HBS / elite MBA visibility study

Initial scope: prospective full-time MBA applicants considering elite U.S. programs.
The focal brand is Harvard Business School (HBS). Tracked competitors are Stanford
GSB, Wharton, MIT Sloan, Kellogg, Chicago Booth, Columbia, and Berkeley Haas.
This is an analyst-selected comparison set, not a claim that it exhausts elite
programs or constitutes an official ranking.

The user explicitly requested real Expected Parrot inference. The initial plan is
12 prompts × 2 models × 3 repetitions = 72 collected answers, with a GPT-4o-mini
judge. Collection models: GPT-4o and Claude Sonnet 4.6. Collection requests fresh
answers; judge caching is enabled. EP results remain private.

Eight unbranded prompts (`category` and `use_case`, 48 planned answers) are the primary
visibility instrument. Two branded and two comparison prompts (24 planned answers)
diagnose framing and relative fit when HBS is named. Report those groups separately;
the pooled figure is not spontaneous HBS visibility. Each prompt has equal weight
within its selected group; the library does not represent measured search volumes.

Canonical school names and contextual MBA aliases are saved in the project
configuration. University shorthand (for example Harvard and Stanford) is treated
as referring to the respective business school in this MBA-focused instrument;
ambiguous evidence should be checked manually. The product excludes executive MBA,
part-time, certificate, and undergraduate programs.

Scope references, checked September 7, 2026:
- [HBS MBA](https://www.hbs.edu/mba)
- [Stanford graduate business programs](https://www.gsb.stanford.edu/programs/degree)
- [Wharton MBA](https://mba.wharton.upenn.edu/)
- [Berkeley full-time MBA](https://mba.haas.berkeley.edu/)

These program pages establish scope; they do not supply the visibility outcomes.
Results measure model answers, not verified admissions, employment, or program-quality
facts. One baseline supports cross-sectional comparisons, not changes over time.

The measurement store and provider-response artifacts stay in ignored `.aivis/`
and `private/` directories. Do not publish them without authorization. Prompt text
and this protocol may be reviewed independently of the responses.

## Running the baseline

From the repository root, with valid EP credentials configured locally:

```sh
PYTHONPATH=src python -m aivis.cli --project examples/hbs_mba doctor
PYTHONPATH=src python -m aivis.cli --project examples/hbs_mba run --dry-run
PYTHONPATH=src python -m aivis.cli --project examples/hbs_mba run \
  --notes 'HBS full-time US MBA baseline; 8 unbranded and 4 HBS-named prompts'
PYTHONPATH=src python -m aivis.cli --project examples/hbs_mba report --run last-complete
```

The September 7 initial submission returned no model answers: EP rejected the
configured credential as invalid. The failed attempt is retained in the local
store, and no visibility findings can be drawn from it. `doctor` detects credential
presence but does not establish that EP accepts the credential. A subsequent
authenticated collection returned all 72 planned answers. The private case study
documents findings, output-length limitations, extraction recovery, and a separately
attributed Codex review supplement for one unresolved answer. The automated store
retains that unresolved observation; its affected aggregate metrics remain withheld
by the normal CLI report.

## Private case-study report

The PDF is an operator's manual for a technical person assigned an AI visibility
study at a company. `tutorial.tex` covers the stakeholder brief, package workflow,
commands, a traced real answer, metric arithmetic, quality checks, and business
handoff. `build_report.py` fills its worked example from saved records and appends
the HBS results and evidence. The report distinguishes built-in aivis behavior
from this study's analysis and review supplement.

The final automated extraction uses GPT-4o, observation version 3, and the
`strict-v2` implementation. Earlier observations coexist. The report explicitly
combines the automated observations with `private/review.json`; this supplement
checks its source-response hash and never overwrites the measurement store.

```sh
PYTHONPATH=src python examples/hbs_mba/build_report.py \
  --review examples/hbs_mba/private/review.json
latexmk -silent -pdf -pdflatex='pdflatex -no-shell-escape %O %S' \
  -interaction=nonstopmode -halt-on-error -outdir=examples/hbs_mba/private \
  examples/hbs_mba/private/hbs-mba-study.tex
```

The PDF, TeX, review supplement, EP audit, summary, and canonical report context
are private local artifacts. Rebuilding requires these artifacts and the study
store. It does not make model calls. Fresh judge responses were used for the final
small recovery attempts; the initial extraction used caching.
