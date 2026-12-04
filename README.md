# COE — Agentic Factory Recovery System

LLM-agent middleware for event-driven FJSP (Flexible Job Shop Scheduling) recovery. Combines a deterministic CP-SAT optimization engine with an LLM-powered agent pipeline to recover factory schedules when disruptions occur — machine failures, worker absences, material shortages.

**Agents own semantics** (translate → propose → explain); **deterministic solvers own math** (CP-SAT production engine).

---

## Table of Contents

- [Quick Start](#quick-start)
- [Architecture](#architecture)
- [Setup](#setup)
- [Database](#database)
- [Solver](#solver)
- [LLM Integration](#llm-integration)
- [Streamlit Dashboard](#streamlit-dashboard)
- [Disruptions](#disruptions)
- [Demo Walkthrough](#demo-walkthrough)
- [CLI Reference](#cli-reference)
- [Testing](#testing)
- [Project Status](#project-status)

---

## Quick Start

```bash
# 1. Start infrastructure (TimescaleDB + Mosquitto)
docker compose up -d

# 2. Install dependencies
uv sync

# 3. Configure environment
cp .env.example .env  # or edit .env with your values

# 4. Reset database (runs all Alembic migrations)
uv run python -m coe.cli db reset

# 5. Import benchmark data sources
uv run python -m coe.cli import mk01
uv run python -m coe.cli import hutter --dir data/raw/nouri-fjspw/extracted/MFJW/
uv run python -m coe.cli import hutter --dir data/raw/nouri-fjspw/extracted/SFJW/
uv run python -m coe.cli import gass

# 6. Build demo scenario
uv run python -m coe.cli scenario build --name factory_demo_01 --seed 42

# 7. Run baseline solver
uv run python -m coe.cli solve baseline --instance factory_demo_01

# 8. Launch dashboard
uv run python -m coe.cli dashboard
# → http://127.0.0.1:8501
```

---

## Architecture

```
Disruption Event (MQTT / CLI / Dashboard)
    │
    ▼
┌─────────────────────────────────────────────────┐
│           LangGraph Agent Pipeline               │
│                                                  │
│  Translate (LLM) → Ingest → Investigate (×4)     │
│       ↓                                          │
│  Strategy (LLM) → [negotiation loop] → Compile   │
│       ↓                                          │
│  Solve (CP-SAT) → Gate → Commit → Verify         │
│       ↓                                          │
│  Explain (LLM)                                   │
└─────────────────────────────────────────────────┘
    │
    ▼
TimescaleDB (versioned schedules, telemetry)
```

### Component Map

| Layer | Module | Responsibility |
|-------|--------|---------------|
| CLI | `coe/cli.py` | ~20 subcommands for all operations |
| Config | `coe/config.py` | Pydantic Settings from `.env` |
| Database | `coe/db/` | SQLAlchemy 2.0 + 9 Alembic migrations |
| Parsers | `coe/parsers/` | MK01, Nouri (Hutter), GASS, Workbook import |
| Scenario | `coe/scenario/` | Seeded deterministic factory builder |
| MQTT | `coe/mqtt/` | Kind-routed event ingestion |
| Solver | `coe/solver/` | CP-SAT engine, payload builder, committer |
| Agents | `coe/agents/` | LangGraph pipeline with 3 LLM nodes |
| Simulator | `coe/simulator/` | Scripted-day timeline replay engine |
| Dashboard | `coe/dashboard/` | Streamlit cockpit (5 pages) |
| Services | `coe/services/` | Fork, recovery runs, schedule loaders |

---

## Setup

### Prerequisites

- Docker & Docker Compose
- Python 3.12+
- [uv](https://docs.astral.sh/uv/) package manager

> All commands run from the **repo root**.

### Infrastructure

```bash
docker compose up -d
```

| Service | Image | Port | Purpose |
|---------|-------|------|---------|
| timescaledb | `timescale/timescaledb:latest-pg16` | 127.0.0.1:5432 | Time-series DB with hypertables |
| mosquitto | `eclipse-mosquitto:2` | 127.0.0.1:1883 | MQTT broker (dev-only, anonymous) |

**Credentials:** `coe/coe/coe` (dev-only, never deploy as-is)

### Environment Configuration (`.env`)

```bash
# Database
DATABASE_URL=postgresql+psycopg://coe:coe@localhost:5432/coe

# MQTT
MQTT_HOST=localhost
MQTT_PORT=1883

# LLM (choose one provider)
LLM_PROVIDER=gemini          # or: openai
LLM_MODEL=gemini-3.5-flash   # or: gpt-4o-mini, gemini-2.5-flash
LLM_TEMPERATURE=0            # reproducibility default

# API Key (for Gemini — get one at https://aistudio.google.com/apikey)
GOOGLE_API_KEY=your-key-here
# Or for OpenAI:
# OPENAI_API_KEY=your-key-here

# Agent behavior
STRATEGY_MAX_ROUNDS=3
LLM_MAX_RETRIES=2
BENCHMARK_TRANSLATION_ACCURACY=0.90

# Solver knobs
SOLVER_TIME_LIMIT_SECONDS=60
SOLVER_ALPHA_WEIGHT=1.0
SOLVER_BETA_WEIGHT=1.0
SOLVER_NUM_SEARCH_WORKERS=8
```

### Data Import

```bash
# Brandimarte MK01 benchmark (10 jobs, 6 machines, proven OPTIMAL mk=40)
uv run python -m coe.cli import mk01

# Nouri FJSSP-W benchmark (worker flexibility layer)
uv run python -m coe.cli import hutter --dir data/raw/nouri-fjspw/extracted/SFJW/
uv run python -m coe.cli import hutter --dir data/raw/nouri-fjspw/extracted/MFJW/
# Note: MFJW-05/06/07 are author-corrupted — rejected loudly at import time

# GASS setup-time benchmarks (xlsx → instance_profiles)
uv run python -m coe.cli import gass --dir data/raw/gass/
```

### Scenario Builder

Builds a deterministic factory from all imported sources:

```bash
uv run python -m coe.cli scenario build --name factory_demo_01 --seed 42
```

Produces: 30 jobs / 8 machines / 168 operations with worker flexibility, setup times, and synthetic materials. Byte-reproducible for a given seed.

---

## Database

**9 Alembic migrations** (authoritative DDL — `create_all` is forbidden). All tables are instance-scoped (`instance_id` FK).

### Key Tables

| Category | Tables |
|----------|--------|
| Core | `instances`, `scenario_sources`, `instance_profiles` |
| FJSP | `machines`, `jobs`, `operations`, `operation_machine_alternatives`, `setup_times` |
| Workers | `workers`, `worker_roles`, `operation_machine_worker_times`, `worker_availability_windows`, `worker_absence_windows` |
| Materials | `materials`, `operation_bom`, `material_receipts`, `material_transactions` |
| Telemetry | `telemetry_events` (hypertable), `machine_downtime_windows` |
| Schedule | `schedule_versions`, `schedule_entries` |
| Recovery | `recovery_runs`, `recovery_proposals`, `schedule_explanations` |

### Commands

```bash
uv run python -m coe.cli db reset      # DESTRUCTIVE: drops user tables, re-runs migrations
uv run python -m coe.cli db migrate    # Alembic upgrade head
```

---

## Solver

### CP-SAT Engine (`coe/solver/engine.py`)

Pure function: payload JSON in → solution JSON out. No DB, no LLM, no side effects.

**Two-phase warm start:**
1. **Relaxation** — solves without setup circuit; solution replayed as hint
2. **Full model** — setup circuit enabled, warm-started from Phase A (or greedy fallback)

**Solver contract:** Statuses `OPTIMAL` / `FEASIBLE` / `INFEASIBLE` / `UNKNOWN` (UNKNOWN = budget starved — never material-conflict)

### Commands

```bash
# Baseline (no disruptions)
uv run python -m coe.cli solve baseline --instance factory_demo_01

# Recovery (with failed machine)
uv run python -m coe.cli solve recovery --instance factory_demo_01 --failed-machine M1 [--at 512]

# View active schedule
uv run python -m coe.cli schedule show --instance factory_demo_01

# Rollback last schedule
uv run python -m coe.cli schedule rollback --instance factory_demo_01

# Restore a failed machine
uv run python -m coe.cli machine restore --instance factory_demo_01 --machine M1
```

### Engine Limits

- **MK01**: proven OPTIMAL mk=40 (~1.5s)
- **Factory-scale**: FEASIBLE-at-cap (hint-quality, not proven optimal)
- Recovery solves: 180s floor by default

---

## LLM Integration

### 3 LLM Nodes

| Node | Role | Output |
|------|------|--------|
| **Translate** | Natural language → structured DisruptionRecord | `{kind, machine/worker/material, event_type, occurred_at, severity}` |
| **Strategy** | Propose recovery candidates from closed catalog | `{candidates: [...], final: bool}` |
| **Explain** | Generate human-readable rationale | Plain-text prose (≤150 words) |

Everything else in the pipeline is deterministic. LLM usage is confined to these 3 nodes behind a `LLMClient` Protocol — tests inject `FakeLLMClient` with canned responses.

### Natural Language Identifier Mapping

The translate node accepts natural-language names ("machine one", "press 01") and maps them to valid instance identifiers. An **explicit identifier that does not exist** (e.g. `MC-999`) is never silently rewritten — the record is retried with corrective feedback and the run aborts `TRANSLATION_FAILED`; identifier-shaped tokens bind by trailing digits (`MC-04` → `M4`).

### Closed Strategy Catalog

| Candidate | Effect |
|-----------|--------|
| `TARDINESS_WEIGHT` | Per-job solver weight (0..10) |
| `DEFER_JOB` | Delay job release by offset |
| `SUSPEND_JOB` | Block all pending ops of a job |
| `EXPEDITE_MATERIAL` | Add a material receipt |
| `WEIGHT_PRESET` | Override alpha/beta objective weights |

---

## Streamlit Dashboard

```bash
uv run python -m coe.cli dashboard              # default port 8501
uv run python -m coe.cli dashboard --port 9000  # custom port
```

### Sidebar

- **Instance selector** (defaults to `factory_demo_01`)
- **Fork lineage** caption (for workbook-derived instances)
- **Live events rail** — passive MQTT mirror showing last 10 events

### Pages

#### 1. Cockpit — Recovery Chat

The main interface for agentic recovery:

1. Type a disruption description in natural language
2. Watch the live decision feed (node-by-node progress)
3. View outcome metrics (makespan, tardiness, solver status)
4. See before/after Gantt diff animation
5. Read LLM-generated explanation

**Example prompts:**
```
Machine M3 failed, estimate 2 hours to repair
Worker W5 called in sick today
Material MAT-002 is running low — won't last the shift
M1 went down hard — looks like 4 hours downtime
```

#### 2. Configure — Instance Inspector

Five read-only tabs with action buttons:

| Tab | Shows | Actions |
|-----|-------|---------|
| Schedule | Active Gantt + version history | — |
| Materials | Stock, reorder points, receipts | Report SHORTAGE |
| Machines | Status table | Mark DOWN / Restore |
| Workers | Availability table | Mark ABSENT / Return |
| Jobs/day | Job overview + deadline chart | Suspend / Resume |

Also: **Workbook** section for downloading/uploading xlsx workbooks (upload creates forked instances).

#### 3. Runs — Recovery History

- Recovery run history with expandable cards
- Disruption record JSON, per-node wall-clock bar charts
- Quantum shadow data

#### 4. Simulate — Live Day & Scripted Replay

Two modes over one controller:

- **Live day (default)**: select the instance (Needs a committed
  baseline), press Resume once. The day plays itself — the clock advances
  at the chosen speed (instant / 10× / 30× / 60×), jobs complete per the
  committed schedule, stock drains on the board. Type a disruption
  narrative mid-flight: the clock freezes at the current minute, the full
  recovery re-plans (DegradedLLMClient unless the LLM toggle is on), and
  the new board resumes from that exact minute. Pause freezes; a solve
  in flight completes before Pause takes effect.
- **Scripted replay**: an authored JSON timeline (unchanged; byte-
  reproducible benchmark lane; `auto_recover` default true decides
  whether structured events self-solve).

The Simulate page now also plays the board itself: a machines × time
Gantt of the actually-committed schedule sits under the day clock —
completed work dims behind the moving marker, in-progress ops draw an
amber border, jobs keep their per-job colours, and after every recovery
the schedule ahead of the frozen clock re-lays from the new version. At
day end the final board stays and the schedule-transition diff
(baseline → final) appears below it.
Scripted replay carries the same live-day pacing (clock sweeps to the
board horizon at your speed; events pause and re-lay the board) and the
same log schema (done/running numbers on every line).

> Live-day runs are demo-grade (typed interruptions drive t — non-
> deterministic by design); the publication benchmark uses the scripted
> lane.

#### 5. Benchmarks — Fidelity Report

- Corpus pass rate, exact match rate, threshold MET/MISS
- Per-case translation data table
- Strategy comparison metrics

---

## Disruptions

### Supported Disruption Types

| Resource | Event | Effect |
|----------|-------|--------|
| **Machine** | `FAILURE` | Creates downtime window, sets status=FAILED |
| **Machine** | `MAINTENANCE` | Creates downtime window |
| **Worker** | `WORKER_ABSENT` | Creates absence window, sets status=UNAVAILABLE |
| **Worker** | `WORKER_RETURN` | Closes absence windows, sets status=AVAILABLE |
| **Material** | `MATERIAL_SHORTAGE` | Telemetry only (blocking happens at solve time) |
| **Material** | `MATERIAL_RESTOCK` | Telemetry only (the simulator creates receipts for scripted restocks) |

### Triggering Disruptions

#### Via CLI

```bash
# Machine failure
uv run python -m coe.cli mqtt test-failure --instance factory_demo_01 --machine M3 --at 512

# Worker absence
uv run python -m coe.cli mqtt test-absence --instance factory_demo_01 --worker W3 --at 480

# Material shortage
uv run python -m coe.cli mqtt test-shortage --instance factory_demo_01 --sku MAT-001 --at 300

# Worker return (closes an open absence)
uv run python -m coe.cli mqtt test-return --instance factory_demo_01 --worker W3 --at 530

# Material restock (telemetry; scripted-day simulators also create receipts)
uv run python -m coe.cli mqtt test-restock --instance factory_demo_01 --sku MAT-001 --at 300

# Scripted-day simulation
uv run python -m coe.cli simulate timeline --file data/timelines/demo_day_01.json --speed 30            # default: --no-llm (deterministic auto-fix, no LLM)
uv run python -m coe.cli simulate timeline --file data/timelines/demo_day_01.json --speed 30 --llm     # live LLM narration
```

#### Via Streamlit Dashboard

Use the action buttons on the **Configure** page:
- Machines tab → "Mark DOWN" / "Restore"
- Workers tab → "Mark ABSENT" / "Return"
- Materials tab → "Report SHORTAGE"
- Jobs → "Suspend" / "Resume"

#### Via MQTT

Publish to topic `factory/{instance}/{resource}/{id}/events`:

```json
{
  "message_id": "unique-id-123",
  "instance_id": "factory_demo_01",
  "resource_kind": "MACHINE",
  "machine_id": "M3",
  "event_type": "FAILURE",
  "occurred_at": 512,
  "severity": "HIGH"
}
```

### Expected Results

**Before disruption:**
- Baseline schedule: FEASIBLE, makespan=406 (tardiness varies run-to-run — the operational default searches with 8 workers; set `SOLVER_NUM_SEARCH_WORKERS=1` when comparing numbers)
- All machines ACTIVE, workers AVAILABLE

**After machine failure (e.g., M3 at t=512):**
- M3 status → FAILED with downtime window
- Recovery pipeline triggers automatically (via MQTT listener) or manually (via Cockpit)
- New schedule committed: operations on M3 reassigned to other machines
- Makespan may increase (or stay same if slack exists)
- LLM explains the changes made

**After worker absence:**
- Worker status → UNAVAILABLE with absence window
- Operations requiring that worker reassigned to eligible alternatives

**After material shortage:**
- Three-layer check: absolute supply → aggregate shortfall → time-phased
- Recovery may defer/suspend consuming jobs or expedite delivery
- Material-reactive back-edges trigger deterministic re-planning

---

## Demo Walkthrough (~5 minutes)

### 1. Configure Tour
- Open dashboard at http://127.0.0.1:8501
- Browse the **Configure** page tabs: Schedule (Gantt), Machines, Workers, Materials, Jobs
- Note the baseline metrics: makespan=406 (tardiness varies per run — see the workers-knob note in Disruptions section)

### 2. Trigger a Disruption
```bash
uv run python -m coe.cli mqtt test-failure --instance factory_demo_01 --machine M3 --at 512
```
- Watch the live events rail appear in the sidebar
- Machines tab now shows M3 as FAILED

### 3. Recover via Cockpit
- Go to **Cockpit** page
- Type: `Machine M3 has failed at minute 512. Recover.`
- Watch the decision feed: translate → ingest → investigate → strategy → compile → solve → gate → commit → verify → explain
- View the before/after Gantt diff
- Read the LLM explanation

### 4. Verify Recovery
- **Configure** → Schedule tab: new version committed
- Metrics updated (makespan may differ)
- M3 operations reassigned to other machines

### 5. Restore Machine
```bash
uv run python -m coe.cli machine restore --instance factory_demo_01 --machine M3
```
- M3 status → ACTIVE
- Downtime window closed

### 6. Workbook Fork (Optional)
- **Configure** → Download workbook
- Modify the xlsx (e.g., change a processing time)
- Upload → creates new forked instance
- Select it in the sidebar to view

---

## CLI Reference

```bash
# Data Import
uv run python -m coe.cli import mk01
uv run python -m coe.cli import hutter --path FILE | --dir DIR
uv run python -m coe.cli import gass --dir data/raw/gass
uv run python -m coe.cli import workbook --path FILE

# Scenario + Template
uv run python -m coe.cli scenario build --name factory_demo_01 --seed 42
uv run python -m coe.cli template export --instance I --out FILE.xlsx

# Database
uv run python -m coe.cli db reset
uv run python -m coe.cli db migrate

# Solver
uv run python -m coe.cli solve baseline --instance I
uv run python -m coe.cli solve recovery --instance I --failed-machine M1 [--at MIN]
uv run python -m coe.cli schedule show --instance I
uv run python -m coe.cli schedule rollback --instance I
uv run python -m coe.cli machine restore --instance I --machine M1

# Agentic Recovery
uv run python -m coe.cli recover --instance I --narrative "..." [--at MIN]
uv run python -m coe.cli recover --instance I --narrative-file FILE
uv run python -m coe.cli explain --instance I
uv run python -m coe.cli benchmark fidelity --corpus data/corpus/fidelity-seed42 --seed 42
uv run python -m coe.cli benchmark e2e --corpus data/corpus/phase5-v1 --repeats 10 --seed 42 --client-mode scripted --output recovery_replay.json
uv run python -m coe.cli benchmark clarification --corpus data/corpus/clarification-v1 --split evaluation --seed 42 --out .
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json --out quantum_benchmark.json
uv run python -m coe.cli benchmark publish --replay recovery_replay.json --fidelity benchmark_report.json --quantum quantum_benchmark.json --out publication/

# MQTT
uv run python -m coe.cli mqtt listen
uv run python -m coe.cli mqtt test-failure --instance I --machine M3 --at 512
uv run python -m coe.cli mqtt test-absence --instance I --worker W3 --at 480 [--duration N]
uv run python -m coe.cli mqtt test-shortage --instance I --sku MAT-001 --at 300
uv run python -m coe.cli mqtt test-return --instance I --worker W3 --at 530
uv run python -m coe.cli mqtt test-restock --instance I --sku MAT-001 --at 300

# Day Simulator
uv run python -m coe.cli simulate timeline --file data/timelines/demo_day_01.json [--speed instant|10|30|60] [--from N] [--on-clone] [--llm|--no-llm]   # default --no-llm: solver-only auto-fix

# Dashboard
uv run python -m coe.cli dashboard [--port 8501]
```

---

## Testing

### Phase 4 Quantum Research Benchmark

The opt-in local QAOA study uses the versioned micro-instance at
`tests/fixtures/quantum/micro_instance.json`. CP-SAT proves the same fixture's
weighted-tardiness reference that the QUBO and independent sample decoder use.
The Qiskit/Aer runtime is confined to local simulation; it is not part of the
production recovery path. Fixture validation, CP-SAT proof, and calibration
work without Aer. Sampling requires Python 3.14 and the `quantum` dependency
group.

The artifact separates CP-SAT time, shared QUBO build/calibration time, and
per-depth build, optimization, and sampling time. `cp_sat_gap_tardiness` is the
relative gap for true weighted tardiness. It is `null` when no feasible sample
exists; `cp_sat_relative_makespan` is a separate comparison to the returned
CP-SAT makespan. The results hash excludes timing and environment metadata.

```bash
uv run pytest -q tests/quantum -m "not slow"
uv run --locked --python 3.14 --group quantum pytest -q tests/quantum
uv run python -m coe.cli quantum calibrate --fixture tests/fixtures/quantum/micro_instance.json
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum solve --fixture tests/fixtures/quantum/micro_instance.json --p 2
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json --out /tmp/coe-quantum-benchmark.json
```

The benchmark command writes one JSON report with the fixture SHA-256 and a
determinism hash. Reproduce it with the same fixture, seed, settings, and
runtime; optimizer wall-time limits can affect a depth result.

### Phase 5 publication

Publication consumes saved artifacts; it does not invoke a solver or LLM.
Start TimescaleDB and apply migrations before database-backed replays. The
authored Phase 5 corpus materializes each saved case and runs on isolated
clones. The factory fidelity corpus instead requires `factory_demo_01` with an
active baseline schedule; its replay uses isolated clones, leaving the named
source instance intact. Use the pinned single-worker baseline and deterministic
work limit below for the clean-checkout factory experiment. The publisher emits
a factory producer recipe for the verified canonical starting state. Other
factory states remain usable for publication from saved inputs.

Use `--evidence-check both` for the authored replay to
produce the paired evidence comparison.

Use `benchmark fidelity --client-mode scripted` for clean-checkout
reproduction. The named `corpus-truth-v1` client uses the corpus's authored
answers and exercises the translation schema and resource validation. Its
scores describe the harness with supplied responses. The default live mode
uses the provider configured by `LLM_PROVIDER`, `LLM_MODEL`, and the provider
key. Both modes prepare each case's resources in an isolated validation
transaction that rolls back afterward. Strategy non-degradation remains
unmeasured. Set `PUBLISH_OUTPUT_DIR` to change the default `publication/`
destination.

```bash
docker compose up -d
uv run --locked --python 3.14 python -m coe.cli db migrate
uv run --locked --python 3.14 python -m coe.cli import mk01
uv run --locked --python 3.14 python -m coe.cli import hutter --path data/raw/nouri-fjspw/extracted/SFJW/SFJW-01.txt
uv run --locked --python 3.14 python -m coe.cli import gass
uv run --locked --python 3.14 python -m coe.cli scenario build --name factory_demo_01 --seed 42
env SOLVER_NORMALIZE_OBJECTIVES=true uv run --locked --python 3.14 python -m coe.cli solve baseline --instance factory_demo_01 --alpha 1.0 --beta 1.0 --time-limit 120 --seed 42 --workers 1 --deterministic-time-limit 10
uv run --locked --python 3.14 python -m coe.cli benchmark fidelity --corpus data/corpus/fidelity-seed42 --seed 42 --client-mode scripted
uv run --locked --python 3.14 python -m coe.cli benchmark e2e --corpus data/corpus/phase5-v1 --split evaluation --repeats 10 --seed 42 --client-mode scripted --evidence-check both --output recovery_replay_authored.json
uv run --locked --python 3.14 python -m coe.cli benchmark e2e --corpus data/corpus/fidelity-seed42 --repeats 1 --seed 17 --client-mode scripted --evidence-check off --case-limit 1 --solve-budget 20 --deterministic-time-limit 0.5 --output recovery_replay_factory.json
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json --out quantum_benchmark.json
uv run --locked --python 3.14 python -m coe.cli benchmark publish --replay recovery_replay_authored.json --replay recovery_replay_factory.json --fidelity benchmark_report.json --quantum quantum_benchmark.json --out publication/
```

Run the optional studies when their evidence is needed.

```bash
uv run python -m coe.cli benchmark clarification --corpus data/corpus/clarification-v1 --split evaluation --seed 42 --out .
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum repair-benchmark --corpus tests/fixtures/research/repair_study_v1.json --seed 42 --out repair_study.json
```

Pass `--replay` more than once to retain separate replay scopes in one bundle.
Add `--clarification clarification_study.json` or `--repair repair_study.json`
to include the corresponding saved tables. Publication validates and renders
the full bundle before replacing files. A subsequent publish removes obsolete
study tables and retains other destination files.

The manifest records source SHA-256 hashes, measurement environments, and
regeneration commands for artifacts with recorded producer inputs. For legacy
reports, `--provenance FILE` accepts a JSON object keyed by the saved report's
SHA-256. Each value can supply verified producer fields such as `corpus_path`,
`split`, `case_limit`, `solve_budget_seconds`, and `evidence_note`. Fields
recorded by the producer take precedence. Missing legacy source timestamps
appear as null, and `regeneration_provenance_missing` identifies reports whose
producer command could not be recovered. The manifest's `saved_input_command`
republishes the whole bundle using the same saved artifacts.

```bash
# Full suite (incl. slow pins, ~10 min)
uv run pytest -q

# Quick gate — skip MQTT + slow (~510 tests, ~8 min)
uv run pytest -m "not mqtt and not slow"

# Skip only MQTT-dependent tests
uv run pytest -m "not mqtt"

# Live LLM tests (opt-in, requires API key)
uv run pytest -m llm
```

### Test Markers

| Marker | Requires |
|--------|----------|
| `db` | TimescaleDB running |
| `mqtt` | Mosquitto broker running |
| `benchmark` | MK01 optimality pins |
| `slow` | Long-running tests |
| `llm` | Live LLM provider (opt-in) |

### Key Fixtures (`tests/conftest.py`)

- `clean_db` — resets database per test
- `demo_scenario` — imports all sources + builds `factory_demo_01`
- `fake_llm` — factory for `FakeLLMClient` with canned responses

---

## Project Status

| Phase | Status | Notes |
|-------|--------|-------|
| 1. Infrastructure & Data Ingestion | **COMPLETE** | All 11 acceptance criteria green |
| 2. Classical CP-SAT Engine | **COMPLETE** | MK01 OPTIMAL; factory FEASIBLE via two-phase warm start |
| 3. Agentic Middleware | **COMPLETE** | Full LangGraph pipeline + CLI + Streamlit cockpit |
| — Day Simulator (scripted-day replay) | **COMPLETE** (on `day-simulator` branch, pending merge) | Timeline engine, materials ledger, Simulate page |
| 4. Quantum Formulation | Spec approved | QAOA research benchmark (see specs/) |
| 5. Integration Benchmarking | Spec approved | — |

---

## Conventions

- **Determinism:** Every query feeding RNG/float summation has explicit `ORDER BY`. Same inputs + seed ⇒ byte-identical scenarios.
- **Alembic is authoritative DDL** — `create_all` is forbidden.
- **Instance scoping:** All table rows have `instance_id` FK — no cross-instance joins.
- **Time convention:** All times are integer minutes (shift=480, day=1440). Half-open intervals `[start, end)`.
- **Workers knob:** Default 8 (speed-first); set `workers=1` for determinism consumers.
- **psycopg3 raises CHECK violations at `execute()`, not `commit()`.**

---

## Gotchas

- `db reset` is **destructive** — wipes all instances/scenarios.
- Scenario builds refuse duplicate names; rebuild requires reset first.
- Ports are loopback-bound (127.0.0.1) — dev-only anonymous Mosquitto + coe/coe/coe DB creds.
- MFJW-05/06/07 are author-corrupted (rejected loudly at import).
- GASS process codes include lettered variants (`P2b`) — handled by `_fam_num()`.
- Gemini 3.5 returns content as list of dicts — normalized to string in `LLMClient.complete()`.
