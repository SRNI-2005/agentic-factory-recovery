# Phase 4 Quantum Formulation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal.** Produce a reproducible local benchmark that compares QAOA and CP-SAT on true weighted tardiness for the same versioned flexible job-shop fixture.

**Architecture.** Validate and hash the fixture, use the existing CP-SAT engine to prove its optimum and derive the horizon, build and calibrate a sparse QUBO, then run and independently score Aer samples. The harness writes the report consumed by Phase 5.

**Tech stack.** Python, uv, Pydantic settings, OR-Tools CP-SAT, Qiskit, Qiskit Aer, COBYLA, pytest.

## Global constraints

- Work from the repository root. Follow [AGENTS.md](../../../AGENTS.md) and the [revised Phase 4 spec](../specs/2026-08-22-phase4-quantum-formulation-design.md). The figure of merit is true weighted tardiness. Makespan is a separate comparison against the returned CP-SAT schedule.
- Use the versioned research fixture, one CP-SAT worker, the same objective weights in both solvers, and a CP-SAT `OPTIMAL` result. Phase 4 omits the database, production schedule commits, agents, physical hardware, and Phase 5 integration. Omit setup, worker, material, downtime and release-time constraints from the micro-study.
- Defaults are `QUANTUM_MAX_P=3`, `QUANTUM_SHOTS=1024`, `QUANTUM_SEED=42`, `QUANTUM_TIME_LIMIT_SECONDS=300` per depth, `QUANTUM_OPTIMIZER_MAX_ITER=1000`, and `QUANTUM_VAR_CEILING=24`. Validate counts, depth, and limits as positive and seed as nonnegative. Exact enumeration is the calibration method through 24 variables. A configured higher ceiling exercises exact branch-and-bound.
- Keep the quantum runtime opt-in and import it from the runner only. Fixture, oracle, formulation, calibration, decode and report tests run without the quantum dependency group. No Phase 4 test needs Docker. Use focused tests and review each task's diff before committing its files.
- Preserve the revised Phase 4 spec and existing local recovery edits when starting implementation. Include the revised spec in the implementation checkout before making changes.

## File map and interfaces

| File | Contract |
|---|---|
| `coe/quantum/fixture.py` | `load_fixture(path: Path) -> Fixture`. Strict fixture schema, raw-byte SHA-256, and typed jobs, operations and alternatives. |
| `coe/quantum/reference.py` | `to_payload(fixture: Fixture, *, seed: int) -> dict` and `solve_reference(fixture: Fixture, *, seed: int) -> Reference`. The reference carries `status`, `weighted_tardiness`, `makespan`, `solve_seconds`. |
| `coe/quantum/schedule.py` | `Placement(operation_id, machine_id, start)`, `score_schedule(fixture: Fixture, placements: Iterable[Placement], *, horizon: int) -> ScheduleScore`, and `enumerate_schedules(fixture: Fixture, *, horizon: int) -> Iterator[tuple[Placement, ...]]`. `ScheduleScore` carries integer `weighted_tardiness` and `makespan`. Use a specific `InvalidSchedule` exception so sampling can count invalid schedules and propagate unrelated errors. |
| `coe/quantum/qubo.py` | `build_qubo(fixture, *, horizon: int, ceiling: int) -> Qubo`. Indexed placements and three sparse coefficient sets. `Qubo.components(bits)` returns weighted tardiness, one-start violations and pair violations. |
| `coe/quantum/calibration.py` | `calibrate(qubo: Qubo) -> Calibration`. Exact grid scoring and selected pair. `Calibration` carries the base, method, immutable cell rows and selected weights. |
| `coe/quantum/qaoa.py` | `run_depth(qubo: Qubo, calibration: Calibration, *, depth: int, shots: int, seed: int, max_iter: int, seconds: float) -> DepthSamples`. `DepthSamples` carries `counts: dict[str, int]`, `optimizer_status: str`, `build_seconds: float`, `optimize_seconds: float`, and `sample_seconds: float`. |
| `coe/quantum/benchmark.py` | `prepare(path: Path, *, seed: int, ceiling: int) -> PreparedBenchmark`, `score_depth(prepared: PreparedBenchmark, depth: int, samples: DepthSamples) -> dict`, and `benchmark(path: Path, *, settings: Settings, depths: tuple[int, ...], output: Path | None) -> dict`. `output=None` returns the report for CLI display. Stable assembly for CLI and Phase 5. |
| `coe/cli.py`, `coe/config.py`, `pyproject.toml`, `uv.lock`, `README.md` | CLI routes, settings, opt-in runtime pins and reproducibility instructions. |
| `tests/fixtures/quantum/`, `tests/quantum/` | Versioned fixture files and focused acceptance tests. |

## Task 1 — Establish the fixture and classical reference

**Files**
Create `coe/quantum/__init__.py`, `coe/quantum/fixture.py`, `coe/quantum/reference.py`, `coe/quantum/schedule.py`, `tests/fixtures/quantum/micro_instance.json`, `tests/fixtures/quantum/brute_force.json`, and `tests/quantum/test_reference.py`.

- [ ] **Write the fixture and failing tests.** Use this exact canonical case.

```json
{
  "schema_version": 1,
  "fixture_id": "coe-research-v1",
  "machines": ["M1", "M2"],
  "jobs": [
    {
      "job_id": "A", "deadline": 2, "weight": 2,
      "operations": [
        {"operation_id": "A-1", "alternatives": {"M1": 1}},
        {"operation_id": "A-2", "alternatives": {"M1": 1, "M2": 1}}
      ]
    },
    {
      "job_id": "B", "deadline": 1, "weight": 1,
      "operations": [
        {"operation_id": "B-1", "alternatives": {"M1": 1, "M2": 1}}
      ]
    },
    {
      "job_id": "C", "deadline": 1, "weight": 3,
      "operations": [
        {"operation_id": "C-1", "alternatives": {"M2": 1}}
      ]
    }
  ]
}
```

  Use jobs A and B with ID `coe-brute-force-v1` for the smaller fixture. Test `test_canonical_reference` with seed 42 and assert `("OPTIMAL", 1, 2)` for status, weighted tardiness and makespan. Test `test_reference_requires_proof` with fake engine statuses `FEASIBLE`, `UNKNOWN` and `INFEASIBLE`, all raising a message containing the returned status. Test `test_fixture_rejects_invalid_input` with duplicate job/operation/machine IDs, empty alternatives, unknown machine, zero duration, zero weight and an unsupported schema version. Test `test_canonical_enumeration` and assert exactly three feasible schedules with sorted scores `[1, 1, 3]` at horizon 2.

```python
def test_canonical_enumeration():
    fixture = load_fixture(Path("tests/fixtures/quantum/micro_instance.json"))
    reference = solve_reference(fixture, seed=42)
    assert (reference.status, reference.weighted_tardiness, reference.makespan) == ("OPTIMAL", 1, 2)
    scores = [score_schedule(fixture, row, horizon=2).weighted_tardiness
              for row in enumerate_schedules(fixture, horizon=2)]
    assert sorted(scores) == [1, 1, 3]
```

- [ ] **Run the red check.** `uv run pytest -q tests/quantum/test_reference.py` should fail on the missing module or interface.
- [ ] **Implement fixture loading.** Use frozen Pydantic models with strict integers and forbidden extra fields. Read bytes once, hash via `sha256(raw).hexdigest()`, parse the same bytes and validate cross references. Keep job chain order and sort machine choices lexically when constructing a payload. Require two machines and two or three jobs so the same loader accepts both fixtures. Assert the canonical 3×2 shape and the presence of a flexible operation in its acceptance test.
- [ ] **Implement the adapter and oracle.** Match the current `coe.solver.engine.solve(payload)` entry point. Use the shape below with the pinned seed and the existing engine. The returned `total_tardiness` is unweighted, so convert `assignments` to placements, call `score_schedule`, and verify its weighted value equals the unnormalized `objective_value`. Require `OPTIMAL` before scoring. Preserve `solve_duration_seconds` for timings only.

```python
payload = {
    "instance_id": fixture.fixture_id, "schedule_type": "BASELINE",
    "parent_version_id": None,
    "config": {
        "alpha": 0.0, "beta": 1.0, "normalize_objectives": False,
        "time_limit_seconds": 60, "random_seed": seed, "num_search_workers": 1,
    },
    "machines": list(fixture.machines),
    "job_tardiness_weights": {j.job_id: j.weight for j in fixture.jobs},
    "jobs": [
        {
            "job_id": job.job_id, "family_id": None, "release_time": 0,
            "deadline": job.deadline, "priority": 1,
            "operations": [
                {
                    "operation_id": op.operation_id, "sequence": seq,
                    "status": "PENDING", "materials": [], "frozen": None,
                    "alternatives": [
                        {"machine_id": machine, "processing_time": duration, "workers": {}}
                        for machine, duration in sorted(op.alternatives.items())
                    ],
                }
                for seq, op in enumerate(job.operations, 1)
            ],
        }
        for job in fixture.jobs
    ],
    "machine_initial_families": {},
    "failed_machines": [], "setup_times": [], "warnings": [],
    "machine_downtime": [], "materials": [], "material_receipts": [],
    "worker_unavailability": [], "blocked_operations": [], "suspended_jobs": [],
}
```

- [ ] **Implement independent schedule scoring.** Reject unknown, missing or duplicate operations, ineligible machines, starts before zero, ends past the horizon, precedence violations, and machine overlap. Derive ends as `start + fixture_duration`. For machine overlap, sort intervals by start and require each end to be at most the next start. Sum `weight * max(0, last_end - deadline)` and take the maximum end for makespan. Enumerate the small test instances by constructing each operation's complete Cartesian domain `(machine, start)` over `range(horizon - duration + 1)` and yielding assignments accepted by the independent scorer. The enumeration starts from the fixture and horizon and does not import the QUBO builder.
- [ ] **Run the green check and commit.** The Task 1 test file should pass. Stage its files and commit as `feat: add quantum research fixture and oracle`.

## Task 2 — Encode and cross-check the sparse QUBO

**Files**
Create `coe/quantum/qubo.py` and `tests/quantum/test_qubo.py`. Consume the Task 1 fixture, placements and scorer. Emit the matrix and bit order used by Tasks 3–5.

- [ ] **Write symbolic red tests.** In `test_penalty_components`, use separate bitstrings with a missing start, two starts for one operation, reversed consecutive operations and two distinct operations on overlapping intervals. Assert the expected integer components, including a legal schedule where both penalty components are zero. In `test_tardiness_uses_selected_machine_duration`, compare two placements with the same start and durations 1 and 2 at a deadline of 2. At start 1 and weight 2, expect costs 0 and 2. In `test_canonical_pruning`, assert nine variables at horizon 2, that setting ceiling 8 raises, and that touching interval endpoints are legal. In `test_sparse_energy_matches_legal_schedule`, map the independent schedules to QUBO bits and compare every weighted tardiness against `Qubo.components`.
- [ ] **Run the red check.** `uv run pytest -q tests/quantum/test_qubo.py` should fail on missing builder code.
- [ ] **Implement stable placement indices.** Walk jobs by job ID and operations in chain order. Within an operation visit sorted machines and ascending integer starts. For machine duration `d`, emit starts from `head` through `horizon - d - successor_tail` inclusive. Head and successor tail sum minimum durations on their respective sides of the chain. Reject an empty operation domain and reject overflow while building the placement list.
- [ ] **Implement separate additive integer polynomials.** Use one upper triangle and a constant per component. With `x_i² = x_i`, store a linear term as `(i, i)`. Add contributions when a pair violates two different constraints.

```python
for ids in indices_by_operation.values():
    one_start.add_constant(1)
    for i in ids:
        one_start.add(i, i, -1)
    for i, j in combinations(ids, 2):
        one_start.add(i, j, 2)

for job in fixture.jobs:
    for i in indices_by_operation[job.operations[-1].operation_id]:
        objective.add(i, i, job.weight * max(0, end[i] - job.deadline))
    for prior, following in pairwise(job.operations):
        for i, j in product(indices_by_operation[prior.operation_id],
                            indices_by_operation[following.operation_id]):
            if end[i] > placements[j].start:
                pair_penalty.add(i, j, 1)

for i, j in combinations(range(len(placements)), 2):
    a, b = placements[i], placements[j]
    if (a.operation_id != b.operation_id and a.machine_id == b.machine_id
            and a.start < end[j] and b.start < end[i]):
        pair_penalty.add(i, j, 1)
```

  Normalize each pair as `(min(i, j), max(i, j))` at insertion. Provide `Qubo.energy(bits, p_sum, p_pair)` using the three components. Reject bit vectors of the wrong width or containing values outside 0/1.

- [ ] **Run the green check and commit.** `uv run pytest -q tests/quantum/test_reference.py tests/quantum/test_qubo.py` should pass. Stage Task 2 files and commit as `feat: encode sparse scheduling QUBO`.

## Task 3 — Calibrate penalties exactly

**Files**
Create `coe/quantum/calibration.py` and `tests/quantum/test_calibration.py`. Consume `Qubo`. Emit chosen weights, the full grid and exact separation evidence.

- [ ] **Write red tests.** `test_grid_strict_separation` verifies all 16 cells, the chosen pair's strict feasible/infeasible separation, and deterministic ordering. `test_grid_matches_independent_exhaustion` computes every cell's minima and minimum-energy counts by straightforward evaluation on the small brute-force fixture. `test_grid_no_separation` uses a synthetic matrix with a constant violation of one, so every assignment is infeasible and calibration fails. `test_branch_and_bound_matches_exhaustion` forces the same exact branch-and-bound function on a small matrix and verifies energies and counts including ties. Also test dispatch at dimensions 24 and 25 with spies, and test the all-zero objective base of one.
- [ ] **Run the red check.** `uv run pytest -q tests/quantum/test_calibration.py` should fail on missing calibration.
- [ ] **Implement one pass over the default grid.** Set the base to `max(1, max((abs(c) for c in objective.coefficients.values()), default=0))`. For each complete assignment compute `(obj, one, pair)`. A vector is feasible iff both violations are zero. Update each cell's best feasible and infeasible energy and count of states at each minimum, using `obj + p_sum * one + p_pair * pair`. At small widths compare with direct evaluation. At larger enumeration widths use Gray order, with sparse incidence lists and delta updates so each state flips one bit. Derive the share of ground states that are feasible from the two minima and counts. Keep the default calibration search independent of the QAOA runtime.
- [ ] **Implement exact branch-and-bound for widths above 24.** For each grid cell traverse bits in index order, 0 then 1. At a partial assignment, add exact terms whose values are fixed, zero for terms containing a fixed zero, and `min(0, coefficient)` for every undecided term to bound energy below. Prune only when both class incumbents exist and the bound is strictly above **both** incumbent energies. Ties must still be visited so counts stay exact. Record method `enumeration` or `branch_and_bound`.
- [ ] **Implement selection and failure.** Sort qualifying cells by `(sum_multiplier + pair_multiplier, sum_multiplier)`. Qualify only if `best_feasible < best_infeasible`. Produce the first cell or raise with the checked grid dimensions and failure reason. Do not change the grid during a run. Test that the independent solver's optimum matches the calibrated energy minimum and that minimizing bitstrings pass `score_schedule`.
- [ ] **Run the green check and commit.** `uv run pytest -q tests/quantum/test_calibration.py` should pass. Stage Task 3 files and commit as `feat: calibrate scheduling QUBO penalties`.

## Task 4 — Run QAOA locally with explicit optimizer limits

**Files**
Modify `pyproject.toml` and `uv.lock`. Create `coe/quantum/qaoa.py` and `tests/quantum/test_qaoa.py`.

- [ ] **Add the opt-in dependency group and probe it.** Start with the exact pins below. They are published versions and a candidate lock set. The probe is the compatibility gate on Python 3.14, including the target demo machine. Retain the established general Python floor in the main project.

```toml
[dependency-groups]
dev = ["pytest>=8.0"]
quantum = [
    "qiskit==2.6.2", "qiskit-aer==0.18.4", "qiskit-algorithms==0.4.0",
    "scipy==1.16.3", "numpy>=1.25.2,<2.6",
]

[tool.uv.dependency-groups]
quantum = { requires-python = ">=3.14,<3.15" }
```

  Run `uv lock` and `uv run --locked --python 3.14 --group quantum python -c "from qiskit_algorithms import QAOA; from qiskit_aer.primitives import SamplerV2; print(QAOA.__name__, SamplerV2.__name__)"`. Expect `QAOA SamplerV2`. Check the pinned [QAOA source](https://github.com/qiskit-community/qiskit-algorithms/blob/0.4.0/qiskit_algorithms/minimum_eigensolvers/qaoa.py), [SamplingVQE source](https://github.com/qiskit-community/qiskit-algorithms/blob/0.4.0/qiskit_algorithms/minimum_eigensolvers/sampling_vqe.py) and [Aer sampler API](https://qiskit.github.io/qiskit-aer/stubs/qiskit_aer.primitives.SamplerV2.html). If the combination fails, first verify against supported Python and published wheels. If the algorithm package cannot be paired with the supported runtime, apply the §7 fallback below and record the selected backend and package versions.
- [ ] **Write red tests.** `test_ising_matches_every_classical_bitstring` checks the diagonal and constant offset on an asymmetric two-bit matrix. `test_count_bit_order` maps Qiskit string `"10"` to index-order string `"01"`. `test_optimizer_wall_timeout_keeps_incumbent` and `test_optimizer_iteration_limit_keeps_incumbent` inject fake clocks/objectives and assert that final sampling uses the best evaluated parameters. `test_aer_fixed_seed` runs twice on a two-bit problem with the same parameters and verifies 64 shots and identical counts. Mark the Aer-dependent tests opt-in when the runtime group is absent.
- [ ] **Run the red check.** `uv run --locked --python 3.14 --group quantum pytest -q tests/quantum/test_qaoa.py` should fail on missing runner code.
- [ ] **Implement the Ising conversion.** Construct a `SparsePauliOp` from sorted nonzero Z/ZZ terms and return its constant separately. For diagonal coefficient `a_i`, add `a_i/2` to the constant and `-a_i/2` to Z at index i. For off-diagonal coefficient `a_ij`, add `a_ij/4` to the constant, `-a_ij/4` to each Z and `a_ij/4` to ZZ. The QUBO's existing constant also enters the offset. Use `SparsePauliOp.from_sparse_list` to identify qubits by index. QAOA can omit the global energy offset from the circuit.
- [ ] **Implement COBYLA and sampling.** Use a fresh `numpy.random.default_rng(seed)` for the initial point, an Aer `SamplerV2(default_shots=shots, seed=seed, options={"backend_options": {"method": "statevector", "max_parallel_threads": 1}})`, and a seeded pass manager targeting Aer. Give QAOA the pinned depth and a callable optimizer using the verified `(fun, x0, jac, bounds)` signature. Wrap its objective with an evaluation count and `time.monotonic` deadline. Measure the first evaluation before enforcing the wall guard so there is an incumbent. Before each following evaluation, raise a private stop signal on the deadline or evaluation cap. After every completed call save the incumbent when energy strictly improves. A simulator evaluation in progress is allowed to finish. Catch the private signal inside the optimizer and return an `OptimizerResult` with copied incumbent parameters, best energy and evaluation count. Record `TIME_LIMIT` or `ITERATION_LIMIT` for a guard, `CONVERGED` for a successful COBYLA return, and surface unexpected optimization errors. Set SciPy's own max-evaluation limit above the wrapper cap so the wrapper determines the budget consistently. A wall timeout can overshoot by one evaluation and still proceeds to the final sample.
- [ ] **Capture sample counts and timings.** Time optimization inside the callable and time final sampling from the optimizer's return to receipt of the QAOA result. Take only that result's final eigenstate distribution, convert each mass to the nearest integer shot count, verify the total matches `shots`, and reverse each bitstring once to index order. Keep the optimizer status with the result. Time any final assembly outside that step consistently. For the sanctioned fallback, build the same depth of `qaoa_ansatz(operator, reps=depth)`, bind parameters, use seeded Aer to estimate energy from shot counts and sample once at the incumbent, using the same wrapped COBYLA and result type. Add SciPy as a direct locked dependency when calling it directly.
- [ ] **Run the green check and commit.** Rerun the Task 4 test file with the quantum group. Require the Aer test to execute and pass. Stage the runtime, tests and dependency files and commit as `feat: run seeded QAOA on Aer`.

## Task 5 — Score samples and publish the stable benchmark JSON

**Files**
Create `coe/quantum/benchmark.py` and `tests/quantum/test_benchmark.py`. Consume all prior interfaces. Expose one preparation path for calibrate, solve and benchmark commands.

- [ ] **Write red tests.** `test_samples_weight_feasibility_by_counts` feeds legal and illegal strings with a 3:1 shot ratio and expects feasible rate 0.75. `test_scoring_tie_break` verifies selection by weighted tardiness, then makespan, then canonical bit order. `test_no_feasible_samples` checks rate zero and all five quality fields null. `test_zero_reference_gap` checks baseline zero cases for tie and positive quantum cost. `test_hash_ignores_timings_and_environment` changes durations, timestamp and fixture path and expects identical results/hash. Change fixture hash, settings or sample-derived results and assert the hash changes.
- [ ] **Run the red check.** `uv run pytest -q tests/quantum/test_benchmark.py` should fail on missing report code. Use stub counts for this test file so it does not need Aer.
- [ ] **Implement preparation and scoring.** `PreparedBenchmark` holds the fixture, reference, QUBO and calibration. Run reference, build, calibration once per harness invocation. Per depth, record build time separately from optimization and sampling. If timing a shared build, report that build time once in a separate timing field and record per-depth preparation time for Ising/circuit construction in the depth rows. For each distinct sampled bitstring construct its chosen placements, validate through the independent scorer and accumulate weighted counts. A valid decoded schedule must agree with QUBO energy evaluated at the selected penalties. Choose `min(valid, key=lambda row: (row.weighted_tardiness, row.makespan, row.bits))`. Reject malformed counts or wrong-width bitstrings. A well-formed infeasible vector contributes zero feasible shots.
- [ ] **Implement schema, hash and write semantics.** Include the exact §9 keys. Set `cp_sat_gap_tardiness = (value - reference) / reference` for positive reference, zero for a zero-reference tie, and null for a positive value with zero reference. Set `cp_sat_relative_makespan = (value - reference) / reference` using the positive reference makespan. For zero feasible shots, set `best_objective`, `decoded_makespan`, `decoded_tardiness` and both comparisons to null. Keep optimizer status and rate in every result row. Use the following top-level layout.

```python
report = {
    "schema_version": 1,
    "results": results,     # fixture identity, reference, calibration, settings, depth rows
    "timings": timings,     # CP-SAT, shared calibration/build, and depth rows keyed by p
    "environment": environment,  # fixture path, UTC timestamp, Python and package versions
    "determinism_hash": sha256(canonical_bytes(results)).hexdigest(),
}
```

  For `canonical_bytes`, recursively round finite floats to 12 decimal places, map signed zero to zero, then use sorted keys and compact separators with `allow_nan=False`. Use the same normalized results object in the report. Serialize once after the full sweep to a temp file next to the destination, then replace the destination atomically and clean up the temp file on failure. An all-infeasible sweep returns ordinary report data. Time-limited depths retain their results/status and are outside the §7 repeatability acceptance check.

- [ ] **Run the green check and commit.** `uv run pytest -q tests/quantum/test_benchmark.py` should pass. Stage Task 5 files and commit as `feat: report validated quantum benchmark results`.

## Task 6 — Expose CLI and exercise the full benchmark

**Files**
Modify `coe/config.py`, `coe/cli.py`, and `README.md`. Create `tests/quantum/test_cli.py` and `tests/quantum/test_acceptance.py`.

- [ ] **Write red tests.** `test_quantum_cli_routes` calls `coe.cli.main` for calibrate, solve and benchmark with patched runner boundaries and checks valid argument forwarding and JSON output. `test_quantum_cli_rejects_invalid_depth` expects a usage error for zero and a clear diagnostic for depth above the configured maximum. `test_calibrate_needs_no_aer` runs with a blocked Qiskit import and exercises the real small fixture. `test_canonical_benchmark` runs default depths/seed with Aer to a temporary output, checks CP-SAT status and values `(OPTIMAL, 1, 2)`, nine binaries, three depth rows and at least one feasible sample. Repeat to a second output and compare results/hash under the §7 condition. A wall timeout in the reproducibility fixture leaves that validation unmet. Run under an adequate time budget and retain any measured timeout result.
- [ ] **Run the red check.** `uv run pytest -q tests/quantum/test_cli.py` should fail on unregistered CLI/settings.
- [ ] **Implement settings and command dispatch.** Add the six spec defaults to `Settings` using validated field bounds. Register a `quantum` group with required `calibrate`, `solve` and `benchmark` subcommands in `build_parser()`. Each takes `--fixture`; `solve` requires `--p`; `benchmark` adds `--out` with default `quantum_benchmark.json`. Route through a lazy `_run_quantum(args)` dispatched by `main`. `calibrate` prints the calibration object and proof, `solve` prints the single-depth report without writing a default artifact, and `benchmark` writes the full report once and prints its path. Use a targeted missing-quantum-runtime diagnostic pointing to `uv run --python 3.14 --group quantum`. Return a nonzero exit for invalid settings/fixture, unproved CP-SAT, failed calibration or unexpected backend errors. A completed zero-feasible sweep still writes the report and the acceptance test reports the failed criterion separately.
- [ ] **Document and run the smoke commands.** Keep results in a temporary directory during development. In `README.md`, explain the shared fixture, local-only runtime, timing scopes, how to interpret a null gap, and how to reproduce the artifact. Use the following commands.

```bash
uv run pytest -q tests/quantum -m "not slow"
uv run --locked --python 3.14 --group quantum pytest -q tests/quantum
uv run python -m coe.cli quantum calibrate --fixture tests/fixtures/quantum/micro_instance.json
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum solve --fixture tests/fixtures/quantum/micro_instance.json --p 2
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json --out /tmp/coe-quantum-benchmark.json
git diff --check
```

  Expect the first suite to exercise the pure paths and skip Aer-only cases if the group is absent. Expect the second suite to execute the repeated canonical acceptance run. Expect the CLI to emit calibration proof, one depth result and a three-depth artifact respectively. If the pinned canonical sweep yields zero feasibility, retain the artifact and keep Phase 4 acceptance open. Document any reviewed grid extension as a separate change and repeat acceptance with the new recorded config.

- [ ] **Commit and hand off.** Stage only Task 6 files and commit as `feat: expose Phase 4 quantum benchmark CLI`. Record the benchmark fixture hash and the measured artifact location with the verification results. Phase 5 consumes `results` and `timings` joined by `p`, validates fixture SHA-256, and uses the separate weighted-tardiness gap and relative makespan fields.

## Spec coverage check

| Acceptance criterion | Verification |
|---|---|
| 1. Versioned micro-instance and variable ceiling | Tasks 1–2 prove and enumerate the candidate optimum and pin the nine-variable count. |
| 2. Correct penalties and objective | Task 2 checks symbolic legal and violated cases plus unequal-duration tardiness. |
| 3. Independent optimum agreement | Tasks 1–3 enumerate legal placements and compare the calibrated minimum. |
| 4. Exact penalty separation | Task 3 checks all grid cells, deterministic selection and exact search fallback. |
| 5. A feasible quantum sample | Task 6 runs real Aer sampling on the canonical fixture and requires a feasible schedule. |
| 6. Comparable research metrics | Tasks 1 and 5 independently score both solvers and check relative gaps and null cases. |
| 7. Reproducibility | Tasks 4–6 verify the seed, result hash and boundary around wall-clock timeouts. |
| 8. Stable benchmark artifact | Tasks 5–6 assert schema, atomic output, CLI behavior and Phase 5 field mapping. |
