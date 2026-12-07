# COE IEEE Access manuscript

The [editable manuscript](manuscript.tex) covers end-to-end factory recovery
and a standalone quantum repair study. The original machine-binding evidence
comprises a [five-run mechanism pilot](machine_binding_results.json) and a
[paired replay](study_results.json.gz) crossing 96 cases with six policies.
The [summary](study_summary.json) supplies the counts, paired contrasts, and
latency measurements for that experiment. The [benchmark archive](artifacts/README.md)
indexes the recovery, clarification, quantum, and live translation measurements
added in the expansion.

## Build the manuscript

Place `manuscript.tex`, `references.bib`, `figures/`, `tables/`, and `sections/` beside
the class, bibliography style, fonts, and images from the
[official IEEE Access LaTeX template](https://ieeeaccess.ieee.org/authors/preparing-your-article/).
Select `manuscript.tex` as the main document in Overleaf and use pdfLaTeX.
With a local LaTeX installation, run `latexmk -pdf manuscript.tex` from the
combined source directory. The [draft PDF](manuscript.pdf) was built with
pdfLaTeX and BibTeX using the May 2026 IEEE Access template. The draft
needs the confirmed byline, affiliations, and biographies.

## Rebuild tables and figures from saved results

From the repository root, regenerate the summary and tables without a database
or model provider:

```bash
uv run --locked python -m docs.paper.summarize_study docs/paper/study_results.json.gz docs/paper
```

On macOS, run `swift docs/paper/render_figures.swift` from the repository root
to regenerate the vector PDFs from the saved pilot and paired summary.

## Repeat the original replay protocol

Both saved replays record COE revision `60fe62d`. Commit `7533228`, the
original `v3` paper commit, adds the experiment scripts and paper files on
top of that exact solver and recovery code. Use that snapshot when repeating
the original protocol. The current `working` branch has a different timing
interface and recovery policy. Porting the runner to that branch is a new
experiment, especially for the clock-off control.

In a disposable checkout of `7533228`, run these commands from the repository
root. The experiments write separate instances into
the dedicated TimescaleDB test service on port 5433. The test database needs
the repository's Alembic migrations. Each invocation creates new baselines
and clones, with no database reset. Run these commands separately from test
suites that truncate the test database. The pilot makes five clones. The
paired study adds eight baselines and one clone per trial, including
deferrals.

```bash
docker compose up -d
DATABASE_URL=postgresql+psycopg://coe:coe@127.0.0.1:5433/coe uv run --locked python -m coe.cli db migrate
uv run --locked python -m docs.paper.replay_machine_binding > /tmp/coe-machine-binding.json
uv run --locked python -m docs.paper.study > /tmp/coe-paired-study.json
mkdir -p /tmp/coe-paper-repeat/tables
uv run --locked python -m docs.paper.summarize_study /tmp/coe-paired-study.json /tmp/coe-paper-repeat
```

The paired runner logs progress to standard error and writes JSON on
completion. `--shops s19` runs one layout for a smoke check. The reported
results use all eight layouts. The run logs include reference labels, model
responses as specified by the cases, terminal outcomes, and persisted
assignments. Timing depends on local hardware and bounded solver outcomes
may vary. The experiments use scripted model responses, real solver and
database operations, and zero requests to a model provider.
