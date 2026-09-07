PYTHON ?= python
LATEXMK ?= latexmk

.PHONY: all example pdf
all: pdf

example:
	PYTHONPATH="$(abspath ../../src)" $(PYTHON) build_example.py --out build

pdf: example
	$(LATEXMK) -silent -pdf -pdflatex='pdflatex -no-shell-escape %O %S' -interaction=nonstopmode -halt-on-error -outdir=build -jobname=aivis-manual manual.tex
