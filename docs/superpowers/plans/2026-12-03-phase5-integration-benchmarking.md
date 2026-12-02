# Phase 5 Integration and Benchmarking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal.** Ship the Phase 5 publication pipeline and produce reproducible evidence for the independent replay, clarification deadline, and offline QAOA repair studies.

**Architecture.** Recovery records per-node timings. A separate replay harness pairs isolated factory runs and audits their committed schedules using an independent event history. Two offline studies reuse the versioned cases and the audit contract, and publication reads saved artifacts.

**Tech stack.** Python, uv, LangGraph, SQLAlchemy, TimescaleDB, OR-Tools CP-SAT, pinned Qiskit/Aer from Phase 4, pytest.

## Global constraints

- Follow [the approved Phase 5 spec](../specs/2026-08-22-phase5-integration-benchmarking-design.md) and [AGENTS.md](../../../AGENTS.md). Preserve existing local recovery changes and use an isolated branch when implementing. Stage only files for the active task.
- Use `uv`. For DB tests bring up Docker with `docker compose up -d` and use the dedicated test database. Run targeted verification. Quantum sampling uses `uv run --locked --python 3.14 --group quantum`. Other tasks use the normal project environment.
- CP-SAT retains production scheduling authority. Explicit research commands run the clarification and QAOA prototypes. Keep research imports out of live recovery, and protect the demo instance by replaying on isolated clones.
- Keep one row per attempted case and policy, including failures. Fix corpus versions, budgets, solver settings, and seeds before comparing policies. Use paired comparisons grouped by underlying case. Preserve raw timings separately from stable results.
- Each task follows the red/green checks stated below. Inspect the diff and commit the named files after the focused checks pass.

## Order and file map

A establishes instrumentation, data, and replay. B and C share A's case and audit interfaces but are independent studies. D consumes saved results. Deliver core Phase 5 with A and D. Complete both research studies on top of that baseline. Phase 4's 3×2 benchmark remains a separate correctness reference.

| Path | Responsibility |
|---|---|
| `coe/agents/graph.py`, `coe/agents/runs.py`, `coe/agents/timing.py` | Time graph invocations and persist them through the existing run lifecycle |
| `coe/research/cases.py`, `coe/research/audit.py`, `data/corpus/phase5-v1/` | Versioned cases and independent full-schedule checks |
| `coe/research/replay.py`, `coe/research/evidence.py` | Paired recovery policies and evidence-check experiment |
| `coe/research/clarification.py`, `coe/research/clarification_study.py` | Shared-prefix CP-SAT model and simulator comparison |
| `coe/research/repair.py`, `coe/research/repair_study.py` | Matched repair domains, exact reference and offline Aer study |
| `coe/research/publish.py`, `coe/cli.py`, `coe/config.py`, `README.md` | Study commands, input validation, publication outputs and regeneration instructions |

## A. Independent recovery replay

### A1. Persist complete node timings

**Files.** Add `coe/agents/timing.py` and `tests/agents/test_node_timings.py`. Modify `coe/agents/graph.py` and `coe/agents/runs.py`. The existing `recovery_runs.node_timings_json` column and dashboard reader already support this feature.

**Interface.** `NodeTimings(clock=monotonic_ns)` exposes `wrap(name, node)` and `rows()`. `record_run(..., node_timings_json=None)` persists the resulting list. `build_graph(..., timings=None)` accepts a request-owned collector.

- [ ] Start with a fake-clock test for a node that runs twice and a node that raises. Assert all three rows survive, the exception propagates, and offsets are monotonic. Add DB cases for regular and streaming recovery and assert persistence in a failure path that records a run. Run `uv run pytest -q tests/agents/test_node_timings.py`. Expect the collector or persisted rows to be missing.
- [ ] Wrap all registered nodes in the same helper. Record offsets in seconds and append in `finally`; keep the collector outside graph state so failure handling can read it. Pass it to the recorder for every recorded terminal path, including streaming errors. Test the existing exception behavior and the existing dashboard time formats. A minimal wrapper is:

```python
def timed(state):
    started = self.clock()
    try:
        return node(state)
    finally:
        self.visits.append({
            "node": name,
            "started_at": (started - self.origin) / 1e9,
            "ended_at": (self.clock() - self.origin) / 1e9,
        })
```

- [ ] Measure cumulative overhead with a fixed mock graph and paired timed/untimed repetitions on the same host. Pin the test graph and invocation count and assert instrumentation overhead under 10 ms without provider or solver calls. Run `uv run pytest -q tests/agents/test_node_timings.py tests/agents/test_graph_streaming_error.py tests/dashboard/test_runs_page.py`. Commit as `feat: record recovery node timings`.

### A2. Version case inputs and audit the whole schedule

**Files.** Add `coe/research/__init__.py`, `coe/research/cases.py`, `coe/research/audit.py`, `data/corpus/phase5-v1/manifest.json`, `data/corpus/phase5-v1/cases.jsonl`, and `tests/research/test_cases.py`, `tests/research/test_audit.py`.

**Interfaces.** `load_cases(corpus: Path, *, split: str) -> tuple[ReplayCase, ...]`, `state_at(case: ReplayCase, minute: int) -> ResourceState`, `audit_schedule(state: ResourceState, assignments: Sequence[Assignment]) -> AuditResult`. Use immutable typed inputs. A case carries a stable case ID, scenario seed and checksum, underlying case ID and split, a saved instance snapshot and incumbent assignments or a hash-verified path to them, canonical ordered truth events, public observations with reveal times, operator text variants, and adjudicated missing fields. Store snapshots at `data/corpus/phase5-v1/snapshots/<case_id>.json`. Research labels are separate from the object passed to policy code. Assignment rows carry operation, job, machine, worker, processing and setup intervals. Audit results carry validity, structured violations, independently scored weighted tardiness and deferred operations.

- [ ] Add small fixtures covering the M3/M2 misread, a return at a boundary, machine/worker contention, precedence, and same-minute receipt and consumption. In the first fixture the internal check accepts work on M3 using the wrong payload. Assert that the independent audit rejects it against the true M3 outage. Also test invalid checksum, duplicate case ID, and leakage of variants or scenario seeds across splits. Run `uv run pytest -q tests/research/test_cases.py tests/research/test_audit.py`. Expect imports to fail.
- [ ] Load the corpus strictly and validate hashes. Reconstruct uptime and stock from the initial state and adjudicated events, using half-open intervals and the solver's documented same-minute receipt semantics. Check completeness, immutable assignments, precedence, eligibility, machine and worker overlap and availability, setup occupancy/sequence, and time-phased inventory. Use the incumbent and full persisted assignments as inputs. The checker must not import `coe.agents.safety` or read the solver payload from the run being evaluated. Preserve future facts as hidden from the policy until reveal. Score stability from operation IDs and the original assignments.
- [ ] Seed the corpus with reviewed single-resource, combined, restoration/return/restock, and ambiguity cases across at least two workload sizes. Separate hand-authored smoke fixtures from held-out evaluation cases. Record counts by underlying case and split. Run both focused test files again. Commit as `feat: add independent recovery audit`.

### A3. Run paired recovery policies and test the evidence check

**Files.** Add `coe/research/replay.py`, `coe/research/evidence.py`, and `tests/research/test_replay.py`, `tests/research/test_replay_db.py`. Modify the benchmark parser in `coe/cli.py` and add `E2E_REPEATS` default 10 to `coe/config.py`.

**Interfaces.** `run_replay(cases, *, repeats: int, seed: int, client_mode: str, output: Path) -> Path`. (Implementation property: one full trajectory per case, repeat and policy, starting with a fresh clone.) `check_evidence(draft, observations) -> EvidenceDecision` returns accepted field sources or a targeted question with conflicting or missing fields.

- [ ] Build a fake adapter test with one wrong commit, one failed solve, and one clarification. Assert these produce three attempt rows, one commit, and one independent violation. Add a DB replay test verifying clone isolation, remapped IDs, streaming and regular timing coverage, and unchanged source schedule and resources. Run `uv run pytest -q tests/research/test_replay.py tests/research/test_replay_db.py`. Expect missing routing and replay entry point.
- [ ] Use `coe.services.fork.fork_instance` and an instance-scoped cleanup in `finally`. Feed events at the authored clock, keep timeline order and event IDs stable, and preserve true-state IDs through clone normalization. Run structured input with default recovery, deterministic text translation with the same recovery, LLM translation with the same recovery, and the full LLM graph. Use the same strategy behavior for the first three arms and record actual solver calls in all arms. Bind evidence checks at the point where the draft is produced, before applying the event. Initially scope the check to replay. Keep the comparison policies isolated using injected dependencies; expose neither truth labels nor future reveals to non-reference policies.
- [ ] Save `recovery_replay.json` with attempts, stable IDs and settings, per-node timings, gate and independent verdicts, and evidence decisions. Generate `latency_by_stage.csv` with instance-level wall time from the run record, visit durations and counts, median, and nearest-rank p95. Report absent node timings as absent rather than zero. Add paired comparisons by underlying case and both denominators for incorrect commits. CLI default is scripted mode; record live mode explicitly and keep its timings apart. Check corpus limits, deterministic seed derivation, and zero Aer imports. Run the two targeted files and commit as `feat: benchmark paired recovery policies`.

## B. Clarification deadline method

### B1. Model common work and verify the deadline

**Files.** Add `coe/research/clarification.py`, `tests/research/test_clarification.py`, and `tests/fixtures/research/clarification_cases.json`.

**Interfaces.** `solve_at(case: ClarificationCase, reply_minute: int, *, seconds: float) -> PrefixProof`, `latest_reply(case: ClarificationCase, *, seconds: float) -> DeadlineResult`. A clarification case uses A2's resource snapshot plus public hypotheses, event time, inclusive integer-minute reply range, horizon, max whole-schedule weighted tardiness, and optional minimum productive minutes. A proof carries status, common assignments, one continuation per hypothesis, tardiness values, and validation evidence. The deadline result carries `PROVEN`, `LOWER_BOUND`, `NO_FEASIBLE_TIME`, or `UNKNOWN`, plus a minute and proof when available.

- [ ] Write an exhaustive oracle for named tiny fixtures. Include a useful common prefix, an operation crossing the reply boundary, a machine unavailable in just one world, a zero-work prefix, and an unknown solve after a verified feasible reply time. Assert the event and reply boundary convention. Run `uv run pytest -q tests/research/test_clarification.py`. Expect the model interface to be absent.
- [ ] For each fixed reply minute, build one CP-SAT model with a full feasible schedule per hypothesis. Reify the shared-versus-contingent decision using the earliest physical action for that assignment, including setup. If that action starts before reply in any branch, its timing, machine, worker, and remaining processing must match in every branch. Otherwise setup and processing both begin at or after reply. Fix completed and already-running work. Compute productive minutes as overlap of newly scheduled processing with the wait interval. Apply the predeclared minimum if any. Use true weighted tardiness and the same horizon and target in each branch. Validate each full branch with A2. Admit only cases whose constraints the prototype can faithfully model. Mark excluded cases explicitly.
- [ ] Search candidate times in descending order with one shared budget. After a verified feasible time, return `PROVEN` only if every later minute is proven infeasible. Without a feasible result, return `NO_FEASIBLE_TIME` only if every minute is proven infeasible. Otherwise return `UNKNOWN`. Do not infer monotonicity in the presence of productivity requirements. Check each branch and compare the result against enumeration, including both sides of known boundaries. Rerun the focused file and commit as `feat: prove clarification reply bounds`.

### B2. Compare clarification policies in simulated replay

**Files.** Add `coe/research/clarification_study.py` and `tests/research/test_clarification_study.py`. Modify `coe/cli.py` to expose `benchmark clarification --corpus PATH --seed N --out PATH`.

**Interface.** `run_clarification_study(cases, *, seed: int, output: Path) -> Path`. Save `clarification_study.json` with one row per policy, case and reply-delay draw.

- [ ] Test a late reply and an omitted true hypothesis. Assert only verified common starts are issued before the reply, late/new information stops future affected starts, and unsafe actions are independently counted even if the true interpretation was absent. Test a parameterized paired case where all policies see the same answer and reveal time. Run `uv run pytest -q tests/research/test_clarification_study.py`. Expect the runner to be absent.
- [ ] Implement four simulator policies: top interpretation, immediate question with affected work held, one robust schedule, and shared work plus continuation. Separate simulated reply time and measured solve time. If no validated common plan is available, ask immediately and hold affected work. If time expires or the observed state leaves the validated case, stop issuing affected work and re-evaluate with current evidence. Only the evaluator sees hidden truth. Record invalid starts, productive machine minutes, tardiness, deadlines and misses, hypothesis coverage, questions, no-plan cases, and compute time. Include extrapolation limits for synthetic cases.
- [ ] Re-run the focused files, execute the CLI on a held-out corpus subset, and verify repeatable stable rows and unchanged saved input. Commit as `feat: compare clarification policies`.

## C. Offline QAOA repair study

### C1. Build matched repair neighborhoods and exact controls

**Files.** Add `coe/research/repair.py`, `tests/research/test_repair_domain.py`, and `tests/fixtures/research/repair_cases.json`.

**Interfaces.** `build_neighborhood(case, *, policy: str, ceiling: int) -> RepairNeighborhood`, `solve_exact(neighborhood, *, seconds: float) -> RepairReference`, `decode_candidate(neighborhood, bits: str) -> tuple[Assignment, ...]`, `encode_qubo(neighborhood) -> Qubo`. The neighborhood contains frozen assignments and a canonical index of allowed placements. Each placement uniquely maps to a machine, worker, interval and duration. Keep a private index-to-assignment table where the Phase 4 placement type cannot carry worker data.

- [ ] Assert on an enumerable case that restricted CP-SAT and exhaustive enumeration agree on the optimum and permitted assignments. Test a dependency-aware improvement, immutable completed work, an encoding over the ceiling, and a QUBO-legal candidate that fails full-state audit. Run `uv run pytest -q tests/research/test_repair_domain.py`. Expect imports to fail.
- [ ] Freeze all operations outside the neighborhood. Enumerate common placement domains within the predeclared horizon and post-outage state. Prioritize outage-overlap operations in both policies. The dependency-aware policy may then release successors and operations competing on alternative machines. Use deterministic ranking and add only complete domains that fit. Report mandatory placements that exceed budget as `OVER_BUDGET`, with actual and allowed counts. Use the same outage boundary and domain pruning for both policies.
- [ ] Build both solver models from the same indexed domains and pinned operations. Score true weighted tardiness and report schedule drift separately. Restricted exact CP-SAT must enforce the full stated feasibility contract. If using candidate rejection to enforce audit-only constraints, add a no-good for each rejected candidate and retain exact status only after an optimal validated candidate or proof of exhaustion. Use a single total time budget. Full CP-SAT reference also uses the original resource state, horizon and objective; compare to its optimum only when proven. Build the constrained QUBO with exact one-start and encoded pair conflicts and report any omitted constraints explicitly.
- [ ] Check slot, worker, and frozen boundaries and rerun the enumeration tests. Commit as `feat: build matched quantum repair domains`.

### C2. Sample and report offline repairs

**Files.** Add `coe/research/repair_study.py` and `tests/research/test_repair_study.py`. Modify `coe/cli.py` to expose `quantum repair-benchmark --corpus PATH --seed N --out PATH`.

**Interface.** `run_repair_study(cases, *, ceilings: tuple[int, ...], seeds: tuple[int, ...], output: Path) -> Path`. Save `quantum_repair_study.json` with ordered result rows and separate timing and environment records.

- [ ] Test a matched feasible case, proven infeasible neighborhood, exact timeout, qubit ceiling breach, and zero feasible samples. Check that the no-good audit rejection appears separately from invalid encoded bits and contributes zero feasible shots. Run `uv run pytest -q tests/research/test_repair_study.py`. Expect the runner to be absent.
- [ ] Reuse Phase 4 `calibrate` and `run_depth` by explicit import in the research runner. Compare QAOA with a seeded sampler choosing one allowed placement per released operation. Match shots and tally hits by sample multiplicity. Use the same independent reconstruction and audit for both. Record feasibility and optimal-hit rates, qualified gaps to exact references, stability metrics, varied qubit ceilings, actual qubits, depth, seed, and preparation/solve/audit time. Record calibration failure and unsupported cases instead of dropping rows. Full reference rows are once per case and shared by joins, with no per-depth solve duplication.
- [ ] Run `uv run --locked --python 3.14 --group quantum pytest -q tests/research/test_repair_domain.py tests/research/test_repair_study.py tests/quantum/test_acceptance.py`. Run the CLI on the saved outage fixtures twice and compare canonical rows excluding measured time. Retain zero-hit and failure cases. Commit as `feat: benchmark offline QAOA repairs`.

## D. Assemble the publication bundle

### D1. Artifact validation and regeneration

**Files.** Add `coe/research/publish.py` and `tests/research/test_publish.py`. Modify `coe/cli.py`, `coe/config.py`, and `README.md`.

**Interface.** `publish(*, replay: Path, fidelity: Path, quantum: Path, output: Path, clarification: Path | None = None, repair: Path | None = None) -> Path`. Use `PUBLISH_OUTPUT_DIR` default `publication/`. Support explicit input paths in the CLI.

- [ ] Add a golden test using saved Phase 3, Phase 4 and replay artifacts. Reject missing, duplicate or mismatched depth rows and incorrect fixture identity/hash before creating output. Test unmeasured fidelity stays unmeasured, zero-feasible metrics stay empty, optional inputs add only their documented tables, and two runs from the same inputs have identical bytes. Run `uv run pytest -q tests/research/test_publish.py`. Expect missing publisher.
- [ ] Join Phase 4 result and timing rows by depth and require its CP-SAT reference to be `OPTIMAL`. Write `solver_comparison.csv` using the sole CP-SAT solve observation and hold the shared preparation time in the manifest. Include `latency_by_stage.csv`, `fidelity_metrics.csv`, `interpretation_recovery.csv` when replay has those study rows, and optional `clarification_deadlines.csv` and `quantum_repair_comparison.csv`. Preserve null metric semantics and `baseline_infeasible` exclusions. Validate all inputs before writing. Use stable row ordering and source timestamps. Record artifact hashes, versions, seeds, commands, captured environment, and result/timing boundaries in `manifest.json`. The publisher imports neither a solver nor a provider client.
- [ ] Document clean-checkout setup, clone preparation, how fidelity reports are produced, and all experiment and publication CLI commands. Rehearse the manifest commands in scripted mode against isolated instances. Check stable results across fresh runs and byte identity when republishing a single saved set. Run the focused publication test and commit as `feat: publish Phase 5 research artifacts`.

## Acceptance and handoff

| Spec | Evidence |
|---|---|
| Core timing and isolation | A1 persists measured visits for successful and failed runs; A3 replays with Aer unavailable |
| Core comparison and reproducibility | Existing Phase 4 acceptance, D1 golden publication and manifest rehearsal |
| §6.1 independent replay | A2 hand-checked audit, A3 matched held-out runs and evidence-check comparison |
| §6.2 clarification deadline | B1 exact small oracle and B2 paired simulator experiment |
| §7.1 offline repair | C1 matched exact domains and C2 paired results including over-limit, unknown and zero-feasible cases |

Store the commands, input hashes, and test output with each run. Report null and negative findings and distinguish unresolved statuses from proven infeasibility. Make claims about the behavior measured on these cases. Treat the simulator comparison as evidence about the tested algorithm and settings.
