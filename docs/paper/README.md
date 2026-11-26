# COE IEEE Access manuscript

The [manuscript PDF](manuscript.pdf) evaluates resource identification and recovery
timing after disruptive events in a flexible job shop. The evidence comprises
a [five-run mechanism pilot](machine_binding_results.json) and a [paired
replay](study_results.json.gz) crossing 96 cases with six policies. The
[summary](study_summary.json) supplies the counts, paired contrasts, and latency
measurements reported in the paper.

## Build the manuscript

Place `manuscript.tex`, `references.bib`, `figures/`, and `tables/` beside
the class, bibliography style, fonts, and images from the
[official IEEE Access LaTeX template](https://ieeeaccess.ieee.org/authors/preparing-your-article/).
Select `manuscript.tex` as the main document in Overleaf and use pdfLaTeX.
With a local LaTeX installation, run `latexmk -pdf manuscript.tex` from the
combined source directory. The included draft PDF was built with Tectonic
using an equivalent CMYK color and XeTeX font maps in a temporary copy of the
template. The working draft has placeholders for the byline and publication
metadata. It also needs author affiliations and biographies.

## Reproduce the evidence

Run from the repository root. The experiments write separate instances into
the dedicated TimescaleDB test service on port 5433. The test database needs
the repository's Alembic migrations. Each invocation creates new baselines
and clones, with no database reset. Run these commands separately from test
suites that truncate the test database. The pilot makes five clones. The
paired study adds eight baselines and one clone per trial, including
deferrals.

```bash
docker compose up -d
uv run python -m docs.paper.replay_machine_binding > /tmp/coe-machine-binding.json
uv run python -m docs.paper.study > /tmp/coe-paired-study.json
uv run python -m docs.paper.summarize_study /tmp/coe-paired-study.json docs/paper
```

The paired runner logs progress to standard error and writes JSON on
completion. `--shops s19` runs one layout for a smoke check. The reported
results use all eight layouts. The run logs include reference labels, model
responses as specified by the cases, terminal outcomes, and persisted
assignments. Timing depends on local hardware and bounded solver outcomes
may vary. The experiments use scripted model responses, real solver and
database operations, and zero requests to a model provider.

On macOS, run `swift docs/paper/render_figures.swift` from the repository root
to regenerate the vector PDFs from the checked-in pilot and paired summary.
