"""Quantum benchmark harness (Phase 4 §9, §11).

Orchestrates calibrate → full depth sweep → report writing.
Produces quantum_benchmark.json with stable schema.

Determinism: identical fixture + seed → identical determinism_hash
(environment section excluded from hash).
"""
from __future__ import annotations

import hashlib
import json
import platform
import time
from pathlib import Path

import numpy as np

from coe.config import get_settings
from coe.quantum.calibration import calibrate
from coe.quantum.decoder import decode_bitstring
from coe.quantum.extractor import load_micro_instance
from coe.quantum.qaoa_runner import exhaustive_minimize, run_qaoa
from coe.quantum.qubo_builder import build_qubo, evaluate_qubo
from coe.quantum.types import BenchmarkReport, MicroInstance, QAOADepthResult


def run_benchmark(
    fixture_path: Path | str | MicroInstance,
    *,
    max_p: int | None = None,
    shots: int | None = None,
    seed: int | None = None,
    max_iter: int | None = None,
    time_limit: float | None = None,
    var_ceiling: int | None = None,
    output_path: Path | None = None,
) -> BenchmarkReport:
    """Full quantum benchmark: calibrate + depth sweep + report.

    Consumed by Phase 5 for the comparative analysis. Accepts either a
    fixture Path/str or an existing in-memory MicroInstance.
    """
    s = get_settings()
    max_p = max_p or s.quantum_max_p
    shots = shots or s.quantum_shots
    seed = seed or s.quantum_seed
    max_iter = max_iter or s.quantum_optimizer_max_iter
    time_limit = time_limit or s.quantum_time_limit_seconds
    var_ceiling = var_ceiling or s.quantum_var_ceiling

    if isinstance(fixture_path, MicroInstance):
        instance = fixture_path
        fixture_p = "in_memory_instance"
        fixture_hash = instance.fixture_hash or hashlib.sha256(
            json.dumps(instance.to_dict(), sort_keys=True).encode()
        ).hexdigest()
    else:
        fpath = Path(fixture_path)
        instance = load_micro_instance(fpath)
        fixture_p = str(fpath)
        fixture_hash = hashlib.sha256(fpath.read_bytes()).hexdigest()

    # Get CP-SAT ground truth
    cpsat_result = _run_cpsat_on_fixture(instance)

    # Calibrate
    cal_start = time.monotonic()
    cal = calibrate(instance, var_ceiling=var_ceiling)
    cal_time = round(time.monotonic() - cal_start, 6)

    # Instance identity
    identity = {
        "source_instance": instance.source_instance,
        "fixture_path": fixture_p,
        "fixture_sha256": fixture_hash,
        "variable_count": 0,  # filled below
        "horizon": instance.horizon,
    }

    # Build QUBO with calibrated penalties
    qubo = build_qubo(
        instance, p_sum=cal.selected_p_sum, p_pair=cal.selected_p_pair,
        var_ceiling=var_ceiling,
    )
    identity["variable_count"] = qubo.num_variables

    # Depth sweep
    depth_rows: list[dict] = []
    for p in range(1, max_p + 1):
        t0 = time.monotonic()
        qaoa_run = run_qaoa(
            qubo, p=p, shots=shots, seed=seed,
            max_iter=max_iter, time_limit=time_limit,
        )
        build_seconds = round(time.monotonic() - t0 - qaoa_run.optimize_seconds
                              - qaoa_run.sample_seconds, 6)

        # Decode all unique samples
        feasible_count = 0
        best_feasible = None
        best_objective = None

        for bitstring, prob in qaoa_run.samples:
            decoded = decode_bitstring(bitstring, qubo.variables, instance)
            energy = evaluate_qubo(qubo.Q, bitstring)

            if decoded.feasible:
                feasible_count += 1
                if best_feasible is None or energy < best_objective:
                    best_feasible = decoded
                    best_objective = energy

        feasible_rate = feasible_count / len(qaoa_run.samples) if qaoa_run.samples else 0.0

        # Compute gaps against CP-SAT
        gap_tardiness = None
        gap_makespan = None
        decoded_makespan = None
        decoded_tardiness = None

        if best_feasible is not None:
            decoded_makespan = best_feasible.makespan
            decoded_tardiness = best_feasible.weighted_tardiness

            if cpsat_result["makespan"] > 0:
                gap_makespan = round(
                    (decoded_makespan - cpsat_result["makespan"])
                    / cpsat_result["makespan"], 6)

            if cpsat_result["tardiness"] > 0:
                gap_tardiness = round(
                    (decoded_tardiness - cpsat_result["tardiness"])
                    / cpsat_result["tardiness"], 6)
            elif decoded_tardiness == 0:
                gap_tardiness = 0.0
            else:
                gap_tardiness = None  # ∞-sentinel

        row = QAOADepthResult(
            p=p,
            qubits=qubo.num_variables,
            optimizer_status=qaoa_run.optimizer_status,
            feasible_rate=round(feasible_rate, 4),
            best_objective=round(best_objective, 6) if best_objective is not None else None,
            decoded_makespan=decoded_makespan,
            decoded_tardiness=round(decoded_tardiness, 6) if decoded_tardiness is not None else None,
            cp_sat_gap_tardiness=gap_tardiness,
            cp_sat_gap_makespan=gap_makespan,
            build_seconds=max(build_seconds, 0.0),
            optimize_seconds=qaoa_run.optimize_seconds,
            sample_seconds=qaoa_run.sample_seconds,
            best_bitstring="".join(str(b) for b in (qaoa_run.samples[0][0] if qaoa_run.samples else [])),
            best_params=qaoa_run.optimal_params,
        )
        depth_rows.append(_depth_to_dict(row))

    # Build results payload (deterministic)
    results_payload = {
        "instance_identity": identity,
        "calibration": {
            "grid": cal.grid,
            "selected_p_sum": cal.selected_p_sum,
            "selected_p_pair": cal.selected_p_pair,
            "separation_evidence": cal.separation_evidence,
            "method": cal.method,
            "calibration_seconds": cal_time,
        },
        "depth_rows": depth_rows,
        "seed": seed,
        "cpsat_ground_truth": cpsat_result,
    }

    # Determinism hash over results payload
    canonical = json.dumps(results_payload, sort_keys=True,
                           default=_json_default)
    det_hash = hashlib.sha256(canonical.encode()).hexdigest()

    # Environment (excluded from determinism)
    environment = {
        "seed": seed,
        "host_timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "packages": _get_package_versions(),
    }

    report = BenchmarkReport(
        instance_identity=identity,
        calibration=results_payload["calibration"],
        depth_rows=depth_rows,
        environment=environment,
        determinism_hash=det_hash,
    )

    # Write report
    full_report = {
        **results_payload,
        "determinism_hash": det_hash,
        "environment": environment,
    }

    if output_path is None:
        output_path = Path("quantum_benchmark.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(full_report, indent=2, sort_keys=True,
                   default=_json_default))

    return report


def _run_cpsat_on_fixture(instance) -> dict:
    """Run CP-SAT on the micro-instance fixture for ground truth.

    Builds a minimal Phase 2 solver payload from the micro-instance
    and solves with num_search_workers=1 for determinism.
    """
    from coe.solver.engine import solve

    # Build minimal payload
    jobs = []
    for job in instance.jobs:
        operations = []
        for op in job.operations:
            alternatives = [
                {"machine_id": a["machine_id"],
                 "processing_time": a["processing_time"]}
                for a in op.alternatives
            ]
            operations.append({
                "operation_id": op.op_id,
                "sequence": op.sequence,
                "status": "PENDING",
                "alternatives": alternatives,
                "materials": [],
            })
        jobs.append({
            "job_id": job.job_id,
            "release_time": 0,
            "deadline": job.deadline,
            "family_id": None,
            "operations": operations,
        })

    payload = {
        "config": {
            "alpha": 1.0,
            "beta": 1.0,
            "time_limit_seconds": 30,
            "random_seed": 42,
            "num_search_workers": 1,
            "normalize_objectives": False,
        },
        "jobs": jobs,
        "machine_downtime": [],
        "worker_unavailability": [],
        "setup_times": [],
        "materials": [],
        "material_receipts": [],
    }

    try:
        solution = solve(payload)
        return {
            "status": solution["status"],
            "makespan": solution["makespan"],
            "tardiness": solution["total_tardiness"],
            "solve_seconds": solution["solve_duration_seconds"],
        }
    except Exception as exc:
        return {
            "status": "ERROR",
            "makespan": 0,
            "tardiness": 0,
            "solve_seconds": 0,
            "error": str(exc),
        }


def _depth_to_dict(row: QAOADepthResult) -> dict:
    return {
        "p": row.p,
        "qubits": row.qubits,
        "optimizer_status": row.optimizer_status,
        "feasible_rate": row.feasible_rate,
        "best_objective": row.best_objective,
        "decoded_makespan": row.decoded_makespan,
        "decoded_tardiness": row.decoded_tardiness,
        "cp_sat_gap_tardiness": row.cp_sat_gap_tardiness,
        "cp_sat_gap_makespan": row.cp_sat_gap_makespan,
        "build_seconds": row.build_seconds,
        "optimize_seconds": row.optimize_seconds,
        "sample_seconds": row.sample_seconds,
    }


def _get_package_versions() -> dict:
    versions = {}
    for pkg in ["ortools", "numpy", "scipy", "langgraph", "sqlalchemy"]:
        try:
            from importlib.metadata import version
            versions[pkg] = version(pkg)
        except Exception:
            versions[pkg] = "unknown"
    return versions


def _json_default(obj):
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    return str(obj)
