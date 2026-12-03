"""Offline, paired QAOA and classical sampling study for saved repair cases."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
import random
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .audit import audit_schedule
from .cases import load_cases, state_at
from .repair import build_neighborhood, decode_candidate, encode_qubo, solve_exact

POLICIES = ("direct_impact", "dependency_aware")
DEPTHS = (1,)
SHOTS = 128
SOLVE_BUDGET = 10.0
QAOA_MAX_ITER = 5
QAOA_SECONDS = 60.0


@dataclass(frozen=True)
class _SavedState:
    case_id: str
    snapshot_sha256: str
    source_sha256: str
    state: object


def _canonical(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sampling_failure_status(exc: Exception) -> str:
    message = f"{type(exc).__name__}: {exc}".lower()
    return "TIMEOUT" if isinstance(exc, TimeoutError) or "time limit" in message else "SAMPLER_FAILED"


def _jsonable(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _sample_classical(neighborhood, shots: int, seed: int):
    """Paired baseline: choose one placement independently per operation."""
    rng = random.Random(seed)
    indexes = {}
    for i, row in enumerate(neighborhood.index_to_assignment):
        indexes.setdefault(row.operation_id, []).append(i)
    counts = {}
    for _ in range(shots):
        chosen = {rng.choice(choices) for choices in indexes.values()}
        bits = "".join("1" if i in chosen else "0" for i in range(neighborhood.actual_variables))
        counts[bits] = counts.get(bits, 0) + 1
    return counts


def _score_samples(neighborhood, counts, reference, qubo=None):
    tally = {"shots": sum(counts.values()), "invalid_bits": 0, "audit_rejects": 0,
             "encoded_feasible_shots": 0, "encoded_feasible_rate": 0.0,
             "feasible_shots": 0, "optimal_hits": 0, "best_weighted_tardiness": None,
             "feasible_rate": 0.0, "optimal_hit_rate": 0.0,
             "qualified_gap": None, "operations_moved": None,
             "total_absolute_start_shift": None, "machine_reassignments": None}
    incumbent = {row.operation_id: row for row in neighborhood.state.snapshot.assignments}
    best_metrics = None
    for bits, count in counts.items():
        try:
            assignments = decode_candidate(neighborhood, bits)
        except ValueError:
            tally["invalid_bits"] += count
            continue
        if qubo is None or qubo.components(bits)[1:] == (0, 0):
            tally["encoded_feasible_shots"] += count
        audit = audit_schedule(neighborhood.state, assignments)
        if not audit.valid:
            tally["audit_rejects"] += count
            continue
        tally["feasible_shots"] += count
        if reference.status == "OPTIMAL" and audit.weighted_tardiness == reference.weighted_tardiness:
            tally["optimal_hits"] += count
        if best_metrics is None or audit.weighted_tardiness < best_metrics[0]:
            selected = [row for row in assignments if row.operation_id in neighborhood.selected_operations]
            best_metrics = (audit.weighted_tardiness, audit.operations_moved,
                            sum(abs(row.start - incumbent[row.operation_id].start) for row in selected),
                            sum(row.machine_id != incumbent[row.operation_id].machine_id for row in selected))
    tally["feasible_rate"] = tally["feasible_shots"] / tally["shots"] if tally["shots"] else 0.0
    tally["encoded_feasible_rate"] = tally["encoded_feasible_shots"] / tally["shots"] if tally["shots"] else 0.0
    tally["optimal_hit_rate"] = tally["optimal_hits"] / tally["shots"] if tally["shots"] else 0.0
    if best_metrics:
        tardiness, tally["operations_moved"], tally["total_absolute_start_shift"], tally["machine_reassignments"] = best_metrics
        tally["best_weighted_tardiness"] = tardiness
        if reference.status == "OPTIMAL":
            tally["qualified_gap"] = (0.0 if reference.weighted_tardiness == tardiness else
                                      (tardiness - reference.weighted_tardiness) / reference.weighted_tardiness
                                      if reference.weighted_tardiness else None)
    return tally


def run_repair_study(cases, *, ceilings: tuple[int, ...], seeds: tuple[int, ...], output: Path) -> Path:
    if not ceilings or any(type(x) is not int or x < 1 for x in ceilings) or len(set(ceilings)) != len(ceilings):
        raise ValueError("ceilings must be unique positive integers")
    if not seeds or any(type(x) is not int or x < 0 for x in seeds) or len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be unique nonnegative integers")

    rows, timings, references = [], [], {}
    for case in cases:
        if isinstance(case, _SavedState):
            state = case.state
        else:
            event = next((event for event in case.events if event.kind == "machine_down"), None)
            if event is None:
                continue
            state = state_at(case, event.announcement, truth_through=event.at)
        started = time.monotonic()
        full = build_neighborhood(state, policy="full_recovery", ceiling=10**9)
        full_ref = solve_exact(full, seconds=SOLVE_BUDGET)
        timings.append({"case_id": case.case_id, "kind": "full_reference",
                        "preparation_seconds": full_ref.preparation_seconds,
                        "solve_seconds": full_ref.solve_seconds, "validation_seconds": full_ref.validation_seconds,
                        "neighborhood_seconds": time.monotonic() - started})
        references[case.case_id] = _jsonable(asdict(full_ref))
        rows.append({"case_id": case.case_id, "snapshot_sha256": case.snapshot_sha256,
                     "source_fixture_sha256": getattr(case, "source_sha256", None),
                     "policy": "full_recovery", "ceiling": None, "method": "full_cp_sat",
                     "seed": None, "depth": None, "status": full_ref.status,
                     "weighted_tardiness": full_ref.weighted_tardiness,
                     "operations_moved": full_ref.operations_moved,
                     "total_absolute_start_shift": full_ref.total_absolute_start_shift,
                     "machine_reassignments": full_ref.machine_reassignments})
        for policy in POLICIES:
            for ceiling in ceilings:
                started = time.monotonic()
                neighborhood = build_neighborhood(state, policy=policy, ceiling=ceiling)
                neighborhood_seconds = time.monotonic() - started
                ref_started = time.monotonic()
                restricted = solve_exact(neighborhood, seconds=SOLVE_BUDGET)
                reference_seconds = time.monotonic() - ref_started
                timings.append({"case_id": case.case_id, "policy": policy, "ceiling": ceiling,
                                "kind": "restricted_reference", "neighborhood_seconds": neighborhood_seconds,
                                "reference_wall_seconds": reference_seconds,
                                "preparation_seconds": restricted.preparation_seconds,
                                "solve_seconds": restricted.solve_seconds,
                                "validation_seconds": restricted.validation_seconds})
                rows.append({"case_id": case.case_id, "snapshot_sha256": case.snapshot_sha256,
                             "source_fixture_sha256": getattr(case, "source_sha256", None),
                             "policy": policy, "ceiling": ceiling, "method": "restricted_cp_sat",
                             "seed": None, "depth": None, "status": restricted.status,
                             "weighted_tardiness": restricted.weighted_tardiness,
                             "operations_moved": restricted.operations_moved,
                             "total_absolute_start_shift": restricted.total_absolute_start_shift,
                             "machine_reassignments": restricted.machine_reassignments})
                actual = neighborhood.actual_variables
                setup = {"case_id": case.case_id, "snapshot_sha256": case.snapshot_sha256,
                         "source_fixture_sha256": getattr(case, "source_sha256", None),
                         "policy": policy, "ceiling": ceiling, "actual_qubits": actual,
                         "selected_operations": list(neighborhood.selected_operations),
                         "allowed_placement_count": actual,
                         "allowed_placements": [
                             {"operation_id": row.operation_id, "machine_id": row.machine_id,
                              "worker_id": row.worker_id, "start": row.start, "end": row.end,
                              "processing_time": row.processing_time}
                             for row in neighborhood.index_to_assignment
                         ],
                         "omitted_qubo_constraints": list(neighborhood.omitted_qubo_constraints),
                         "status": neighborhood.status, "full_reference_status": full_ref.status,
                         "full_reference_tardiness": full_ref.weighted_tardiness,
                         "restricted_reference_status": restricted.status,
                         "restricted_reference_tardiness": restricted.weighted_tardiness,
                         "restricted_to_full_gap": (
                             (restricted.weighted_tardiness - full_ref.weighted_tardiness) /
                             full_ref.weighted_tardiness
                             if full_ref.status == restricted.status == "OPTIMAL"
                             and full_ref.weighted_tardiness else
                             (0.0 if full_ref.status == restricted.status == "OPTIMAL"
                              and restricted.weighted_tardiness == 0 else None))}
                if neighborhood.status != "READY":
                    rows.append({**setup, "method": "all", "seed": None, "depth": None,
                                 "status": neighborhood.status, "shots": 0, "invalid_bits": 0,
                                 "audit_rejects": 0, "feasible_shots": 0, "optimal_hits": 0})
                    continue
                calibration_error = None
                calibration_start = time.monotonic()
                try:
                    qubo = encode_qubo(neighborhood)
                    from coe.quantum.calibration import calibrate
                    calibration = calibrate(qubo)
                except Exception as exc:
                    calibration_error = str(exc)
                    calibration = None
                    rows.append({**setup, "method": "qaoa", "seed": None, "depth": None,
                                 "status": "CALIBRATION_FAILED", "failure": str(exc), "shots": 0,
                                 "invalid_bits": 0, "audit_rejects": 0, "feasible_shots": 0, "optimal_hits": 0})
                timings.append({"case_id": case.case_id, "policy": policy, "ceiling": ceiling,
                                "kind": "qubo_calibration", "preparation_seconds": time.monotonic() - calibration_start})
                # Width-zero READY domains have no QAOA feasible/infeasible vectors to calibrate.
                if actual == 0:
                    rows.append({**setup, "method": "qaoa", "seed": None, "depth": None,
                                 "status": "DEGENERATE_ZERO_WIDTH", "shots": 0, "invalid_bits": 0,
                                 "audit_rejects": 0, "feasible_shots": 0, "optimal_hits": 0})
                for seed in seeds:
                    classical_start = time.monotonic()
                    classical_counts = _sample_classical(neighborhood, SHOTS, seed)
                    classical_sampling_seconds = time.monotonic() - classical_start
                    audit_start = time.monotonic()
                    classical = _score_samples(neighborhood, classical_counts, restricted, qubo)
                    audit_seconds = time.monotonic() - audit_start
                    rows.append({**setup, "method": "classical", "seed": seed, "depth": None,
                                 "status": "OK", **classical})
                    timings.append({"case_id": case.case_id, "policy": policy, "ceiling": ceiling,
                                    "method": "classical", "seed": seed,
                                    "sampling_seconds": classical_sampling_seconds,
                                    "audit_seconds": audit_seconds})
                    if actual == 0 or calibration is None:
                        if calibration is None:
                            for depth in DEPTHS:
                                rows.append({**setup, "method": "qaoa", "seed": seed, "depth": depth,
                                             "status": "CALIBRATION_FAILED", "failure": calibration_error,
                                             "shots": 0, "invalid_bits": 0, "audit_rejects": 0,
                                             "feasible_shots": 0, "optimal_hits": 0})
                        continue
                    from coe.quantum.qaoa import run_depth
                    for depth in DEPTHS:
                        start = time.monotonic()
                        try:
                            samples = run_depth(qubo, calibration, depth=depth, shots=SHOTS,
                                                seed=seed, max_iter=QAOA_MAX_ITER, seconds=QAOA_SECONDS)
                            audit_start = time.monotonic()
                            metrics = _score_samples(neighborhood, samples.counts, restricted, qubo)
                            audit_seconds = time.monotonic() - audit_start
                            rows.append({**setup, "method": "qaoa", "seed": seed, "depth": depth,
                                         "status": samples.optimizer_status, **metrics})
                            timings.append({"case_id": case.case_id, "policy": policy, "ceiling": ceiling,
                                            "method": "qaoa", "seed": seed, "depth": depth,
                                            "build_seconds": samples.build_seconds,
                                            "solve_seconds": samples.optimize_seconds,
                                            "sampling_seconds": samples.sample_seconds,
                                            "audit_seconds": audit_seconds,
                                            "method_wall_seconds": time.monotonic() - start})
                        except Exception as exc:
                            rows.append({**setup, "method": "qaoa", "seed": seed, "depth": depth,
                                         "status": _sampling_failure_status(exc),
                                         "failure": str(exc), "shots": 0, "invalid_bits": 0,
                                         "audit_rejects": 0, "feasible_shots": 0, "optimal_hits": 0})

    versions = {}
    for name in ("qiskit", "qiskit-aer", "qiskit-algorithms", "ortools"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    payload = {"schema_version": 1, "results": rows, "references": references,
               "timings": timings, "environment": {"python": platform.python_version(), "packages": versions},
               "provenance": {"shots": SHOTS, "depths": DEPTHS, "policies": POLICIES,
                              "qaoa_max_iter": QAOA_MAX_ITER, "qaoa_seconds": QAOA_SECONDS,
                              "solve_budget_seconds": SOLVE_BUDGET,
                              "ceilings": ceilings, "seeds": seeds}}
    payload["determinism_hash"] = hashlib.sha256(_canonical(rows).encode()).hexdigest()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n")
    return output


def run_corpus(corpus: Path, *, seed: int, output: Path):
    corpus = Path(corpus)
    if corpus.is_file():
        # C1's saved outage fixture is a supported offline input for focused runs.
        from .cases import ResourceState
        fixture_bytes = corpus.read_bytes()
        fixture_sha = hashlib.sha256(fixture_bytes).hexdigest()
        fixture = json.loads(fixture_bytes)
        cases = []
        for name in ("outage_repair",):
            raw = fixture[name]
            raw = dict(raw)
            snapshot = dict(raw["snapshot"])
            snapshot["assignments"] = [
                ({**row, "start": 4, "end": 5, "setup_start": 4, "setup_end": 4}
                 if row["operation_id"] == "b" else row)
                for row in snapshot["assignments"]
            ] if name == "outage_repair" else snapshot["assignments"]
            raw["snapshot"] = snapshot
            raw["unavailable_machines"] = {key: tuple(value) for key, value in raw["unavailable_machines"].items()}
            raw["unavailable_workers"] = {key: tuple(value) for key, value in raw["unavailable_workers"].items()}
            raw["material_events"] = tuple(raw["material_events"])
            raw["deferred_starts"] = frozenset(raw["deferred_starts"])
            raw["committed_omissions"] = frozenset(raw["committed_omissions"])
            state = ResourceState.model_validate(raw)
            snapshot_bytes = json.dumps(state.snapshot.model_dump(mode="json"), sort_keys=True,
                                        separators=(",", ":")).encode()
            cases.append(_SavedState(name, hashlib.sha256(snapshot_bytes).hexdigest(), fixture_sha, state))
        ceilings = (1, 32)
    else:
        cases = load_cases(corpus, split="development")
        ceilings = (1, 32, 64, 128)
    # Corpus seed defines paired sample streams reproducibly.
    return run_repair_study(cases, ceilings=ceilings, seeds=(seed,), output=output)
