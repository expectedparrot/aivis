# Aivis usage manual

The book follows a fictional brand-visibility study from prompt design through
collection, reports, comparisons, and recovery. Like Green's worked manual, it
includes numerical results produced by the package rather than hand-copied output.

From the repository root, in a Python 3.11+ environment with aivis dependencies:

```bash
make -C docs/manual
```

The PDF is `docs/manual/build/aivis-manual.pdf`. PDF compilation uses `latexmk`
and `pdflatex` with shell escape disabled. Required TeX packages include Latin
Modern, booktabs, listings, PGFPlots, hyperref, and xurl.

To generate only the example and numerical inputs:

```bash
make -C docs/manual example
```

The build makes **no model calls**, reads no credentials, and uses fictional brands
and model IDs. Responses and judge labels are authored fixtures; the package's
actual CLI computes reports, diffs, gaps, evidence, and exports. Assertions check
the intended teaching results. The fixtures use the schema's `edsl` collector tag
for compatibility, not as a claim that EDSL collected them.

Each build creates a fresh `build/example-*` project so finalized sample files are
never replaced. `build/results.json`, `build/commands.json`, and
`build/build-manifest.json` record the current build's results, actual commands,
package version, source hashes, and fixture location. `build/inspect-example.txt`
contains a command for inspecting that project. Numeric results are deterministic;
paths and PDF metadata may differ between builds. `build/` is ignored by Git.

`manual.tex` is the entry point. Chapters are separate `.tex` files. This edition
documents the working checkout, including `diff`; check `aivis capabilities` when
using an older installed revision. The format was inspired by the Green manual's
worked-example structure; this book's text and synthetic study are specific to aivis.
