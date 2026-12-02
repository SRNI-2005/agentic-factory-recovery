# Phase 5: Integration & Benchmarking

**Status:** Approved
**Date:** 2026-08-22
**Phase:** Integration & Benchmarking

## 1. Purpose

Phase 5 measures production recovery and assembles a publication bundle from separate experiments. The recovery benchmark replays disruptions against the factory demo. The standalone Phase 4 benchmark compares CP-SAT and QAOA on the same small research fixture.

**Research amendment 2026-12-03.** Phase 5 plans three research tracks. The independent replay study (§6.1) provides the evaluation foundation. The simulator study of solver-derived clarification deadlines (§6.2) is the primary method contribution under investigation. The offline QAOA repair study (§7.1) is a companion experiment and remains independent of core publication. These are research hypotheses and comparison protocols. Claims depend on the measured results and comparison with prior work.

The architectural principle, confirmed against current hybrid quantum-classical literature, is that the classical engine remains the sole scheduling authority; the quantum path exists exclusively for benchmarking and feasibility study.

## 2. Scope

### Included

- Per-node wall-clock instrumentation persisted with every run.
- An end-to-end benchmark harness replaying seeded disruption scenarios against isolated instance clones.
- The solver comparison table using the CP-SAT reference and QAOA depth rows from a saved `quantum_benchmark.json`.
- A `publication/` bundle: consolidated CSV tables plus a full reproducibility manifest.
- Final fidelity metric consolidation from Phase 3's benchmark output into the bundle.

### Excluded

- Changes to solver internals, agent prompts, or existing data contracts. An additive Alembic migration may store recovery timings.
- Real quantum hardware execution.
- Statistical claims beyond what the recorded runs support (no manufactured significance).
- LaTeX/figure generation; the bundle stops at clean tabular inputs.
- Live deployment hardening (auth, TLS, multi-tenant concerns).

## 3. Architecture

```text
LangGraph recovery flow
    ... → commit → verify → explain → record run
recovery_runs.node_timings_json          ← per-node wall-clock per run

separate benchmark inputs → benchmark publish
    benchmark e2e → recovery stage timings → latency_by_stage.csv
    phase3 report   → fidelity_metrics.csv
    quantum benchmark → quantum_benchmark.json → solver_comparison.csv
    everything      → manifest.json
```

The publication command is the only point where the experiment artifacts come together. Recovery and disruption replay have no dependency on the quantum runtime.

## 4. Standalone Quantum Experiment

- Run Phase 4's `quantum benchmark` command explicitly when fresh measurements are needed. It uses the versioned 3-job / 2-machine research fixture and writes `quantum_benchmark.json`.
- Retain the fixture SHA-256, canonical results, and `determinism_hash` from Phase 4. Keep measured timings separate from canonical results.
- Experiment failures belong to the standalone command. Publication requires a valid saved quantum artifact. Recovery results and database records are independent of experiment success.

## 5. Latency Instrumentation

- Each graph node invocation records `{node, started_at, ended_at}`, including repeated visits and invocations that raise. Use monotonic offsets from the start of that run.
- The recovery run recorder persists the timings as `recovery_runs.node_timings_json` when the run finishes. Cover both streaming and regular execution, including failure paths that record a run.
- Cover every executed graph node, including entry, translation, ingestion, all four investigation agents, strategy, compilation, solve, gate, commit, verification, and explanation.
- Overhead guarantee: instrumentation adds no LLM or solver calls and must measure under 10 ms cumulative per run (asserted in tests).

## 6. End-to-End Benchmark Harness

```bash
uv run python -m coe.cli benchmark e2e --corpus data/corpus/fidelity-seed42 --repeats 10 --seed 42
```

- Replays corpus disruptions against isolated clones of `factory_demo_01` (Phase 1 clone semantics), `--repeats` times each, all seeds derived deterministically from the base seed.
- Aggregates per-stage medians and p95s across runs, plus end-to-end totals, emitted to `latency_by_stage.csv`.
- Measure recovery only. The standalone quantum workload has its own timings in the Phase 4 report.
- Fake or cached LLM responses make replay inputs repeatable. Measured timings vary across runs. Mark live-provider replays in the CSV header comment.

### 6.1 Measuring Interpretation Errors in Committed Schedules

- Version a dataset of underlying factory states, disruption sequences, operator reports, and adjudicated event histories. Include machine outages and restoration, worker absence and return, material shortage and restock, and overlapping events. Label whether each report provides enough information to act and which missing field needs resolution. Split development and evaluation by underlying case and scenario seed. Keep paraphrases of a case in the same split.
- Store the adjudicated events independently of the agent and the solver payload. The evaluator reconstructs resource availability and time-phased inventory from that record and scores actual committed assignments. Specify clock boundaries for outages, absence, and receipts, and check them on hand-derived cases. The agent receives only the report and the observations available to its policy. The structured-event reference receives the correct event when it is revealed in replay.
- Replay matched clones with four policies: correct structured input and default CP-SAT recovery, deterministic text translation and the same recovery policy, LLM translation and the same recovery policy, and the full LLM agent with strategy enabled. Fix initial state, event order, and solver limits within each comparison. Record actual solver work, LLM calls, and whether responses were scripted, saved, or live.
- Record translation, internal gate verdict, commit outcome, and independent audit verdict separately. The primary error is a committed schedule that passes the internal gate but violates the adjudicated resource state. Report counts per attempted recovery and per commit, with abstentions, failed solves, correct clarifications, unnecessary clarifications, and missing inputs shown separately. Also record weighted tardiness, deferred work, operations moved, and time to commit. Report paired differences and uncertainty grouped by underlying case rather than by paraphrase.
- Evaluate a field evidence check on versus off with the same replay inputs. Track the source of critical identifiers, time windows, and quantities. Ask a targeted question when a required field lacks sufficient evidence or available sources conflict. Keep the research evaluator separate from the evidence visible to this policy. Report incorrect commits prevented alongside new clarifications, lost productive time, and extra latency.

### 6.2 Solver-Derived Clarification Deadlines

**Research question.** Can the scheduler preserve productive work during an ambiguous outage report while it waits for clarification, and compute the latest reply time compatible with a defined recovery target? The prototype runs in the simulator. Start with ambiguous machine identity or outage duration and a small finite set of plausible interpretations supported by the case evidence.

- Each case specifies an integer-minute reply-time range, a fixed planning horizon, and a maximum whole-schedule weighted tardiness. At a candidate reply time, use one common set of actions begun before the reply, including their assigned resources and start times, and allow a separate continuation for each interpretation after the reply. Any common action already in progress at the reply continues with its original assignment. Every branch must respect completed and in-progress work, satisfy resource constraints, and meet the tardiness bound. A policy may require a predeclared minimum amount of productive work during the wait. Report cases fulfilled by idling separately.
- With the case inputs fixed, the clarification deadline is the latest candidate reply time with a verified common plan and feasible continuations. Start with an exact scan of candidate times on small fixtures. Use a faster search only after showing that the particular predicate used is monotone. Treat a timeout or untested later time as uncertainty. A verified feasible time is a lower bound unless all later times are excluded by proof. If a validated prefix can't be found within the solve budget, ask immediately and hold affected work.
- Execute only the validated common actions in the simulator until the answer arrives. Use the corresponding continuation after confirmation. If the answer is late, a new event invalidates the plan, or the confirmed event falls outside the modeled interpretations, stop issuing affected actions and re-evaluate with the updated state. A feasibility claim is conditional on the modeled interpretations and on timely information. Measure coverage of the true interpretation independently.
- Compare guessing the top interpretation, asking immediately and holding affected work, using one conservative schedule across interpretations, and using the common plan with a deadline. Use the same initial state, disruption, observations, reply-delay draws, and objective bounds. Measure invalid starts against ground truth, productive machine minutes before clarification, weighted tardiness, deadline misses, questions asked, and solve time. Include cases with no common productive plan, an achievable deadline, and a missing true interpretation. Check the deadline and both sides of its boundary against exhaustive enumeration on small cases.

The methodological claim to test is computing a reply deadline for an executable common plan with later recovery choices in dynamic factory replay. Related work already studies [clarification before optimization](https://arxiv.org/abs/2609.05258), [deciding when an ambiguous request supports action](https://arxiv.org/abs/2610.03102), and [adjustable robust optimization](https://arxiv.org/abs/2007.00247).

## 7. Solver Comparison Methodology

- Read the CP-SAT baseline from the same Phase 4 report as the QAOA rows. Phase 4 runs the Phase 2 engine on `tests/fixtures/quantum/micro_instance.json` with tardiness-only settings. Require an `OPTIMAL` reference and a matching fixture SHA-256 before comparing results.
- Import the QAOA result and timing rows from `quantum_benchmark.json`, joined by depth.
- Use `timings.cp_sat_seconds` for the single CP-SAT solve observation. Preserve `timings.shared_build_calibration_seconds` as a separate observation in the manifest. The per-depth columns report their own build, optimization, and sampling times.
- Use independently scored weighted tardiness for the optimality gap. Report makespan as a relative difference from the CP-SAT reference schedule. Carry through null metrics for depths with zero feasible samples. See Phase 4 §§8 and 9.
- Emit `solver_comparison.csv` with one row per depth and a CP-SAT baseline row. Use columns `{engine, p_or_null, seconds_build, seconds_optimize, seconds_sample_or_solve, feasible_rate, makespan, weighted_tardiness, cp_sat_gap_tardiness, cp_sat_relative_makespan, optimizer_status}`.
- Hardware/environment provenance copied into the manifest so the comparison is auditable.

### 7.1 Optional Offline Repair Study

**Amendment 2026-12-03.** The publication may include an offline experiment on saved factory disruptions. It runs only on explicit request, outside the recovery graph and disruption replay. The Phase 4 micro-instance remains the correctness benchmark. This study has separate inputs, outputs, and acceptance checks from core Phase 5.

**Research question.** Under the same logical qubit ceiling, does considering dependencies when choosing which operations may move improve the chance of retaining a feasible, low-tardiness repair? How much of the observed quality loss comes from restricting the allowed moves, and how much comes from QAOA sampling within those moves?

**Inputs and experimental controls**

- Begin with machine outages only. Save versioned cases with the incumbent schedule, event time and outage interval, operation and resource constraints, and a common repair horizon. Freeze completed and in-progress operations. The initial corpus uses outages that do not interrupt work already in progress. The saved state contains the independently specified outage and the worker, material, and setup constraints needed to check published candidates.
- Pair **direct impact** selection, which releases future operations on the unavailable machine whose incumbent slots overlap the outage, with **dependency aware** selection, which prioritizes those operations and can also release downstream operations or operations competing for an eligible alternative machine. Fix candidate generation, horizon, priority rules, and tie-breaking before measuring. Retain the incumbent placement of every operation outside the selected set.
- Sweep the same predeclared logical qubit ceilings for both policies. Count every QUBO variable after valid pruning, including any auxiliary variables. Record the actual variable count, the selected operations, and their allowed placements. Use the same corpus and seeds at each ceiling. Retain rows where required moves do not fit or a repair cannot be found.

**Comparisons and validation**

- Compare full CP-SAT recovery, exact CP-SAT restricted to each selected neighborhood, standard Phase 4 QAOA on that same neighborhood, and a seeded classical sampler choosing one allowed placement per released operation. Match the sampling budget for the sampling methods and record their total work separately. Both CP-SAT comparisons use the same scheduling objective and post-outage resource state.
- Reconstruct the complete schedule before independently validating each distinct candidate, including frozen entries, precedence, machine and worker availability, setups, and material balances. Apply the same feasibility criteria to the classical controls. If the QUBO omits a constraint, report both encoded feasibility and full-schedule feasibility. Reject candidates that fail full validation.
- Record full-schedule weighted tardiness, number of operations moved, total absolute start-time shift, machine reassignments, feasible and optimal sample rates, and separate preparation, solver, and validation times. Compare the restricted optimum to the full optimum only when both are proven. Compare QAOA to the restricted optimum only when it is proven. Report unknown solver status, proven infeasibility, over-budget encoding, and zero feasible samples separately.
- Save one result row per case, policy, ceiling, method, and applicable seed or depth. Preserve snapshot hashes, settings, software versions, and timings in the saved artifact. Repeat qualifying runs to check stable results. If included, publication reads the saved repair artifact and carries its provenance into the manifest.

**Interpretation.** Treat this as a controlled empirical comparison. Quantum scheduling under machine unavailability and selective schedule repair have published precedents. A simulator run can show how well the sampled repairs perform under this protocol. It provides no evidence of a hardware speedup. See [quantum scheduling under machine unavailability](https://link.springer.com/article/10.1007/s10732-026-09594-5) and [classical selective repair](https://www.sciencedirect.com/science/article/pii/S0360835226005000).

## 8. Publication Bundle

Generated by one command (`benchmark publish`) into `publication/`:

- `latency_by_stage.csv` — stage-level median/p95 from Section 6.
- `fidelity_metrics.csv` — translation exact-match rates, strategy validity, and non-degradation (including `baseline_infeasible` exclusions) from Phase 3's `benchmark_report.json`. Preserve the distinction between measured and unmeasured strategy comparisons.
- `solver_comparison.csv` — Section 7 table.
- `interpretation_recovery.csv` and `clarification_deadlines.csv` — saved research results from Sections 6.1 and 6.2 when included.
- `quantum_repair_comparison.csv` — optional Section 7.1 results when a saved repair artifact is explicitly provided.
- `manifest.json` — package versions (ortools, qiskit, aer, langgraph, sqlalchemy…), every random seed used, fixture SHA-256 hashes, instance checksums, host/timestamp, and the ordered CLI command sequence that regenerates all artifacts from a clean checkout.

Publication is idempotent for identical saved inputs and provenance. Use timestamps from those saved inputs. Fresh measurements have fresh timings and timestamps.

## 9. Configuration

Extends the pydantic-settings stack:

- `E2E_REPEATS` (default 10)
- `PUBLISH_OUTPUT_DIR` (default `publication/`)

All other knobs are inherited unchanged from Phases 1–4.

## 10. Command Interface

```bash
uv run python -m coe.cli benchmark e2e --corpus data/corpus/fidelity-seed42 --repeats 10 --seed 42
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json
uv run python -m coe.cli benchmark publish --out publication/
```

`publish` reads existing artifacts (phase 3 report, quantum benchmark, e2e CSV) and assembles the bundle; it never executes solvers itself.

## 11. Validation and Testing Strategy

### Tier 1: Experiment Isolation

- Verify that regular recovery, streaming recovery, and the disruption replay run with the optional quantum runtime unavailable.
- Verify that the standalone Phase 4 command writes the solver comparison input independently of recovery.

### Tier 2: Instrumentation Correctness

- Node timings present for every executed node; monotonic; sum-consistent within tolerance.
- Instrumentation overhead assertion (<10 ms cumulative).

### Tier 3: Harness Reproducibility

- With a fixed corpus, seed and fake LLM, verify reproducible case selection and aggregation rules. Check timing values for valid ranges and ordering.

### Tier 4: Bundle Integrity

- `publish` regenerates byte-identical outputs from unchanged artifacts.
- The manifest command sequence on a clean checkout regenerates all three CSVs in fake-LLM mode. Compare stable fields across runs and treat timings as fresh observations.

### Independent Replay and Clarification

- Demonstrate a schedule that passes the internal gate and fails the independent event audit, plus a correctly translated control. Verify that the comparison counts failed runs and clarifications as well as commits.
- Check a known deadline by enumeration and independently verify the executed common actions before the reply. Exercise missing interpretations, late replies, no productive common plan, and solver timeouts. Keep estimated bounds distinct from proven deadlines.

### Optional Repair Study

- Use an enumerable outage case to verify matched placement domains and distinguish a proven infeasible neighborhood from a feasible neighborhood missed by sampling.
- Include cases that exercise the qubit ceiling and a candidate rejected only by full-state validation. Check budget accounting, immutable operations, and the corresponding report rows.
- Run a paired comparison across the saved outage corpus. Retain every predeclared case and ceiling in the artifact. A valid study can report zero improvement or zero feasible QAOA samples.

## 12. Acceptance Criteria

Phase 5 is complete when:

1. The standalone Phase 4 benchmark writes a valid `quantum_benchmark.json` on demand.
2. Both recovery entry points and the disruption replay work with the quantum runtime unavailable. CP-SAT remains the sole scheduling authority.
3. Every run persists complete `node_timings_json`; overhead stays under the asserted bound.
4. `benchmark e2e` replays the corpus deterministically and emits `latency_by_stage.csv` with per-stage median/p95 and end-to-end totals.
5. `solver_comparison.csv` contains real CP-SAT and QAOA rows for the identical fixture, with a weighted-tardiness optimality gap and a separate relative makespan difference.
6. `fidelity_metrics.csv` faithfully consolidates Phase 3 metrics including `baseline_infeasible` handling.
7. `manifest.json` lists versions, seeds, hashes, and the regeneration command sequence.
8. Republishing the same saved artifacts reproduces the bundle byte-for-byte. The manifest commands on a clean checkout reproduce stable results in fake-LLM mode and record fresh timings and timestamps.

The research tracks have separate completion criteria. Section 6.1 produces a held-out paired replay and an evidence-check comparison. Section 6.2 produces an enumerated correctness check and a paired simulator comparison against the three baselines. Section 7.1 produces the paired offline repair artifact, including infeasible and zero-feasible cases. Null or negative experimental results satisfy the research deliverable when the protocol and evidence are complete.

## 13. Phase Boundary

Phase 5 delivers the integrated, instrumented, measured system and its publication-ready data bundle. It does not:

- Alter any frozen interface from Phases 1–4.
- Grant the quantum path any scheduling authority.
- Author manuscript text or figures.
- Draw performance conclusions beyond the recorded evidence.
