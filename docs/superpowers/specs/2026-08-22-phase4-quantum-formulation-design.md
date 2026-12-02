# Phase 4: Quantum Formulation

**Status:** Draft
**Date:** 2026-08-22
**Phase:** Quantum Formulation

## 1. Purpose

Phase 4 implements the research-pipeline quantum benchmark: a manually encoded time-indexed QUBO of a strict 3-job / 2-machine FJSP micro-instance, solved by QAOA on local statevector simulators. It is the academic hook of the project — a comparative latency and feasibility study against the classical engine — not a production scheduler.

The formulation uses time-indexed one-hot encoding with head/tail pruning (Venturelli et al. 2015), the core JSSP constraint triad as penalty terms, true weighted tardiness using a cost per completion slot (§5.3), and a horizon seeded from the Phase 2 CP-SAT engine (Carugno et al. 2022).

**2026-12-02 design decision.** Phase 4 uses a dedicated research fixture and both solvers optimize true weighted tardiness on that fixture. Phase 5 uses the same versioned fixture.

## 2. Scope

### Included

- A dedicated, versioned 3-job / 2-machine research fixture.
- A pure `quantum` module: micro-instance JSON in, benchmark results JSON out; no database access, no agents.
- Hand-derived penalty terms for the core JSSP triad: one-start-per-operation, intra-job precedence, machine no-overlap.
- Weighted-tardiness linear objective over last operations.
- Head/tail variable pruning with an asserted ceiling of `QUANTUM_VAR_CEILING` binaries after pruning (default 24; see §5.1).
- A systematic `(p_sum, p_pair)` penalty-weight sweep with automatic selection and provenance recording.
- QAOA execution over depth sweep `p ∈ {1, 2, 3}` on Aer statevector simulation, seed-pinned.
- Symbolic decoding and independent feasibility validation of every sampled solution.
- Optimality-gap computation against CP-SAT ground truth on the identical instance.
- A reproducible `quantum_benchmark.json` report consumed by Phase 5.

### Excluded

- LangGraph integration (Phase 5 wires the module into orchestration).
- Real quantum hardware execution.
- Variational alternatives beyond standard QAOA (VarQITE, Iterative-QAOA).
- Setups, workers, materials, downtime, or release-time constraints in the polynomial — the micro-study isolates the core triad.
- Any production scheduling role: Phase 2 remains the sole committing authority.

## 3. Architecture

```text
micro_instance.json (versioned 3-job/2-machine fixture)
        → qubo_builder (JSON → sparse QUBO matrix, pruned variables)
            → qaoa_runner (Qiskit/Aer, seed-pinned, depth sweep)
                → decoder + feasibility validator (bitstrings → schedule → triad re-check)
                    → benchmark report writer (quantum_benchmark.json)

Phase 2 CP-SAT engine (same fixture) → optimal weighted tardiness + reference makespan + horizon T
```

Strict one-way data flow; each stage is independently testable. The quantum pipeline never writes to production tables.

Adapt `micro_instance.json` to the existing pure Phase 2 payload (§5 of the Phase 2 spec) and call the engine directly. Require `OPTIMAL` before building the QUBO. Set `num_search_workers=1`, use the benchmark seed, set `alpha=0` and `beta=1`, and supply the fixture's weights in `job_tardiness_weights`. Use zero release times. Record the returned schedule's makespan as `T`, and independently score its weighted tardiness. This horizon admits at least one schedule attaining the global tardiness optimum because that schedule supplied the horizon.

## 4. Micro-Instance Sourcing

- Commit `tests/fixtures/quantum/micro_instance.json` with a fixture ID and schema version. Define exactly three ordered job chains on two machines, positive integer durations, integer deadlines, and positive integer job weights. Include at least one operation eligible on both machines to exercise flexible assignment.
- Design the fixture to produce at most 24 post-pruning binaries and to include feasible schedules with different weighted tardiness values. Verify its optimum independently by enumerating legal schedules within `T` and comparing their minimum weighted tardiness to CP-SAT.
- Hash the fixture bytes with SHA-256. Carry the hash into the benchmark report and require a matching hash when comparing artifacts. Fixture changes are explicit repository changes.

## 5. QUBO Formulation

### 5.1 Variables

Time-indexed one-hot binaries:

```
x[o, m, t] = 1  iff operation o starts on machine m at slot t
```

For each eligible machine `m`, keep integer starts in `[head(o), T − duration(o,m) − successor_tail(o)]`. `head(o)` sums minimum durations of the preceding operations. `successor_tail(o)` sums minimum durations of the succeeding operations. The selected machine's actual duration accounts for operation `o` itself. Use the CP-SAT reference makespan from §3 as `T`.

The builder asserts the post-pruning variable count is ≤ `QUANTUM_VAR_CEILING` and fails if exceeded.

> **[Amendment 2026-09-11]:** the ceiling constant is lowered from 32 to **24**. At exactly 32 simulated qubits an Aer statevector needs ~68 GB RAM (2³² × 16 B), which pushes the guard above what `statevector_simulator` can practically run; 24 keeps the guard comfortably inside simulator limits. The micro-instance's true post-pruning count is expected well below 24 — the ceiling is a fail-loud guard, not a target.

### 5.2 Penalty Terms (Core Triad)

1. **One-start:** for each operation, `p_sum · (Σ_{m,t} x[o,m,t] − 1)²`
2. **Precedence:** for each consecutive pair within a job and every pair of slots violating order, additive quadratic terms scaled by `p_pair`
3. **No-overlap:** for each machine, pairwise penalties for two operations overlapping in time, scaled by `p_pair`

Every term is hand-derived in the module source with its algebraic expansion (`x² = x` reduction applied) and covered by symbolic unit tests against hand-computed schedules.

### 5.3 Objective

For each candidate placement of job `j`'s final operation `o_j`, precompute weighted tardiness from its completion time:

```
c[j,m,t] = w[j] · max(0, t + duration(o_j,m) − deadline[j])
C_obj(x) = Σ_(j,m,t) c[j,m,t] · x[o_j,m,t]
```

Early and on-time placements have zero cost. The `max` is evaluated when building the coefficients, so the expression is linear in the existing bits and adds zero variables. López-Ruiz et al. (arXiv:2510.26859, Eq. 15) inspire the per-slot approach. Their delivery objective charges for earliness as well as lateness. This benchmark uses lateness only and supports machine-dependent durations.

## 6. Penalty Calibration Sweep

Penalty weights are never guessed constants:

- Sweep grid: multipliers ×{1, 2, 4, 8}, crossed for `(p_sum, p_pair)`. Use the larger of 1 and the maximum absolute objective coefficient as the common base so an all-zero objective still yields positive penalties.
- Exact method boundary: for fixtures with ≤ 24 binaries the matrix minimum is found by exhaustive enumeration; above that, by deterministic depth-first branch-and-bound over the QUBO (2³² enumeration is infeasible). The method used is recorded in the calibration section. `QUANTUM_VAR_CEILING` (24) keeps every conforming fixture within exhaustive reach, but the B&B path remains reachable via configuration and is exercised in tests.
- For each cell: solve exactly (classical exhaustive/QAOA-free minimization on the small matrix), record ground-state feasibility rate and best feasible objective.
- Selection rule: require strictly lower energy for the best feasible schedule than for any infeasible one (the separation criterion of Doucet et al., arXiv:2601.04402). Choose the qualifying pair with the smallest sum of multipliers, then the smallest `p_sum` multiplier on ties.
- No qualifying cell ⇒ calibration fails loudly; the sweep is never silently relaxed. The only permitted response is widening the grid (documented multiplier extensions) in a code-change commit, never an in-run relaxation.

> **[Amendment 2026-09-11]:** fallback behavior added — previously unspecified.

- Selected values are recorded in the benchmark report alongside the grid, becoming the defaults for all QAOA runs.

## 7. QAOA Runtime

- Mapping: QUBO → Ising Hamiltonian via Qiskit's standard transformation.
- Algorithm: `qiskit_algorithms.QAOA` with COBYLA capped at `QUANTUM_OPTIMIZER_MAX_ITER` iterations; Aer `statevector_simulator`, shots = 1024, fixed random seed.

> **[Amendment 2026-09-11]:** dependency-risk note (normative for implementation): `qiskit-algorithms` is community-maintained upstream and deprecated on the main Qiskit line. pyproject must pin exact versions of `qiskit`, `qiskit-aer`, and `qiskit-algorithms` together (an incompatible header of e.g. Qiskit 2.x breaks imports). If `qiskit_algorithms.QAOA` cannot be installed against the pinned Qiskit, the sanctioned fallback is a hand-rolled QAOA ansatz (cost-unitary from the Ising mapping + mixer) optimized by `scipy.optimize.COBYLA` — it reproduces the same circuit semantics with zero extra dependencies. The determinism contract below applies identically to either path.

- Termination honesty: each depth row records the optimizer outcome as `CONVERGED`, `ITERATION_LIMIT`, or `TIME_LIMIT`. A run that hits either limit keeps its best-so-far parameters and proceeds to sampling rather than erroring out; the status travels into the benchmark report so Phase 5 can interpret solution quality honestly.
- Depth sweep `p ∈ {1, 2, 3}` (configurable upper bound); each depth runs end-to-end with wall-clock decomposition recorded separately: QUBO build, circuit optimization, sampling.
- Determinism contract: identical fixture, seed, settings, and pinned runtime produce identical canonical results under the deterministic iteration budget. A depth stopped by the wall-clock guard retains its incumbent and status. Such runs are excluded from the reproducibility acceptance check.

## 8. Decoding and Feasibility Validation

Every sampled bitstring is decoded to a concrete schedule (start times, machine assignments). An independent symbolic validator re-checks the core triad directly on the decoded schedule — deliberately not reusing QUBO internals — so an encoding bug manifests as validator disagreement instead of silent corruption.

Compute weighted tardiness from the decoded completion times and fixture weights. Select the feasible sample with the lowest weighted tardiness, then the lowest makespan on ties, then the lexicographically smallest bitstring in canonical variable order. Report the rates, objective and makespan from that selection, and the timings. If a depth samples zero feasible schedules, report `feasible_rate=0` and `null` for its best objective, decoded metrics and comparisons.

## 9. Benchmark Deliverable

`quantum_benchmark.json`, written once per harness invocation:

- Instance identity: fixture ID, schema version, fixture SHA-256, variable count, horizon T. Record the verified CP-SAT status, weighted tardiness and reference makespan.
- Calibration section: sweep grid, selected `p_sum`/`p_pair`, separation evidence.
- Per-depth result rows: `{p, qubits, optimizer_status, feasible_rate, best_objective, decoded_makespan, decoded_tardiness, cp_sat_gap_tardiness, cp_sat_relative_makespan}`. `best_objective` is QUBO energy evaluated on the selected feasible bitstring. `decoded_tardiness` is the independently scored weighted tardiness. These two values must agree on that bitstring.
- Timings: `{p, build_seconds, optimize_seconds, sample_seconds}` rows linked by depth. Include CP-SAT solve time separately.
- Environment: package versions (qiskit, aer, ortools) and host timestamp. Record seed and benchmark settings in the results.

Compute `determinism_hash` over the **results payload** (instance identity, CP-SAT reference metrics, calibration, per-depth result rows, seed and settings) using canonical JSON with sorted keys and fixed float formatting. Timings, environment and local filesystem paths sit outside the hash.

Compute both comparisons on independently scored schedules:

- `cp_sat_gap_tardiness = (quantum_weighted_tardiness − cp_sat_weighted_tardiness) / cp_sat_weighted_tardiness` (0 if CP-SAT tardiness is 0 and quantum ties it; ∞-sentinel recorded as `null` when CP-SAT tardiness is 0 and quantum does not).
- `cp_sat_relative_makespan = (quantum_makespan − cp_sat_reference_makespan) / cp_sat_reference_makespan`. This is a relative difference and may be negative. The CP-SAT reference schedule is optimal for weighted tardiness and can share that optimum with schedules of different makespans.

Phase 5 consumes this file for the comparative latency and feasibility analysis; its schema is therefore stable across runs.

## 10. Configuration

Extends the pydantic-settings stack:

- `QUANTUM_MAX_P` (default 3)
- `QUANTUM_SHOTS` (default 1024)
- `QUANTUM_SEED` (default 42)
- `QUANTUM_TIME_LIMIT_SECONDS` (default 300 per depth)
- `QUANTUM_OPTIMIZER_MAX_ITER` (default 1000)
- `QUANTUM_VAR_CEILING` (default 24)

## 11. Command Interface

```bash
uv run python -m coe.cli quantum calibrate --fixture tests/fixtures/quantum/micro_instance.json
uv run python -m coe.cli quantum solve --fixture tests/fixtures/quantum/micro_instance.json --p 2
uv run python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json
```

`calibrate` runs the penalty sweep only. `solve` executes a single-depth QAOA run. `benchmark` orchestrates calibrate + full depth sweep + report writing.

## 12. Validation and Testing Strategy

### Tier 1: Symbolic Correctness

- Each penalty term evaluated by hand on crafted schedules: legal schedule ⇒ zero; specific violations ⇒ exact expected cost.
- Objective term checked against known weighted tardiness values for early, on-time and late completion, including unequal machine durations.

### Tier 2: Brute-Force Cross-Validation

- On a hand-crafted brute-force fixture (`tests/fixtures/quantum/brute_force.json`, 2 jobs / 2 machines, short horizon, ≤ 20 binaries), exhaustive enumeration of legal schedules must agree with the calibrated QUBO minimum, and the decoded optimum must pass the symbolic validator.

### Tier 3: Pipeline Properties

- Verify the canonical fixture's shape, CP-SAT and enumerated optimum agreement, and binary count. Exercise the variable-ceiling assertion with adversarial input.
- QAOA determinism: identical inputs and seed produce identical canonical results and `determinism_hash` in qualifying runs under §7.
- Decoder/validator independence: mutated bitstrings (flipped bits) are caught as infeasible at the expected rate.

### Tier 4: Benchmark Smoke

- Full `quantum benchmark` exercises the configured per-depth optimization budget and emits a schema-valid `quantum_benchmark.json` with a result row for each requested depth.

## 13. Acceptance Criteria

Phase 4 is complete when:

1. The versioned 3-job / 2-machine fixture yields at most `QUANTUM_VAR_CEILING` binaries (default 24) and passes the CP-SAT and enumeration checks in §4.
2. All three penalty terms and the objective pass symbolic tests against hand-computed cases.
3. Brute-force enumeration agrees with the QUBO minimum on the hand-crafted brute-force fixture.
4. The calibration sweep automatically selects `(p_sum, p_pair)` meeting the separation criterion and records the grid.
5. QAOA at some swept depth decodes a fully feasible schedule on the canonical fixture. A zero-feasible sweep is a valid report and leaves this criterion unmet. Record it as observed and document any subsequent change to the benchmark configuration.
6. The report contains the weighted-tardiness optimality gap and the relative difference from the CP-SAT reference makespan as defined in §9.
7. Identical inputs reproduce the canonical results payload and `determinism_hash` in qualifying runs as defined in §§7 and 9.
8. `quantum_benchmark.json` is emitted with the stable schema Section 9 defines.

## 14. Phase Boundary

Phase 4 produces a validated, reproducible quantum benchmark artifact for the micro-instance. It does not:

- Integrate with LangGraph or respond to disruptions (Phase 5 wires it).
- Commit or influence any production schedule (Phase 2 remains sole authority).
- Run on physical quantum hardware.
- Claim speedup: the deliverable measures and reports comparative behavior honestly.
