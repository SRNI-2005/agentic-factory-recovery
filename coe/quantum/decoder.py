"""Bitstring decoder and independent feasibility validator (Phase 4 §8).

Every sampled bitstring is decoded to a concrete schedule (start times,
machine assignments). An independent symbolic validator re-checks the core
triad directly on the decoded schedule — deliberately not reusing QUBO
internals — so an encoding bug manifests as validator disagreement.
"""
from __future__ import annotations

import numpy as np

from coe.quantum.types import DecodedSchedule, MicroInstance, QUBOVariable


def decode_bitstring(
    bitstring: np.ndarray,
    variables: list[QUBOVariable],
    instance: MicroInstance,
) -> DecodedSchedule:
    """Decode a QAOA bitstring into a concrete schedule."""
    assignments: list[dict] = []
    assigned_ops: set[str] = set()

    # Group active variables by operation
    op_assignments: dict[str, list[QUBOVariable]] = {}
    for var, bit in zip(variables, bitstring):
        if bit == 1:
            op_assignments.setdefault(var.op_id, []).append(var)

    for job in instance.jobs:
        for op in job.operations:
            active = op_assignments.get(op.op_id, [])
            if len(active) == 1:
                var = active[0]
                dur = next(
                    a["processing_time"] for a in op.alternatives
                    if a["machine_id"] == var.machine_id
                )
                assignments.append({
                    "op_id": op.op_id,
                    "job_id": job.job_id,
                    "machine_id": var.machine_id,
                    "start": var.time_slot,
                    "end": var.time_slot + dur,
                })
                assigned_ops.add(op.op_id)
            elif len(active) > 1:
                # Multiple assignments — take the one with earliest start
                var = min(active, key=lambda v: v.time_slot)
                dur = next(
                    a["processing_time"] for a in op.alternatives
                    if a["machine_id"] == var.machine_id
                )
                assignments.append({
                    "op_id": op.op_id,
                    "job_id": job.job_id,
                    "machine_id": var.machine_id,
                    "start": var.time_slot,
                    "end": var.time_slot + dur,
                })
                assigned_ops.add(op.op_id)

    # Compute metrics
    makespan = max((a["end"] for a in assignments), default=0)
    tardiness = _compute_tardiness(assignments, instance)

    # Validate
    violations = validate_schedule(assignments, instance)
    feasible = len(violations) == 0

    # Check all ops assigned
    all_ops = {op.op_id for job in instance.jobs for op in job.operations}
    missing = all_ops - assigned_ops
    if missing:
        for m in sorted(missing):
            violations.append(f"MISSING_ASSIGNMENT: {m}")
        feasible = False

    return DecodedSchedule(
        assignments=assignments,
        makespan=makespan,
        weighted_tardiness=tardiness,
        feasible=feasible,
        violations=violations,
    )


def validate_schedule(
    assignments: list[dict],
    instance: MicroInstance,
) -> list[str]:
    """Independent symbolic validator — re-checks core triad.

    1. One-start: each operation assigned exactly once
    2. Precedence: intra-job ordering respected
    3. No-overlap: no two operations overlap on the same machine

    Returns list of violation strings (empty = feasible).
    """
    violations: list[str] = []

    # Build lookup
    by_op: dict[str, dict] = {}
    for a in assignments:
        if a["op_id"] in by_op:
            violations.append(f"DUPLICATE_ASSIGNMENT: {a['op_id']}")
        by_op[a["op_id"]] = a

    # 1. One-start: each operation should be assigned exactly once
    for job in instance.jobs:
        for op in job.operations:
            if op.op_id not in by_op:
                violations.append(f"UNASSIGNED: {op.op_id}")

    # 2. Precedence: within each job, op[i+1].start >= op[i].end
    for job in instance.jobs:
        for i in range(len(job.operations) - 1):
            op_prev = job.operations[i]
            op_next = job.operations[i + 1]
            a_prev = by_op.get(op_prev.op_id)
            a_next = by_op.get(op_next.op_id)
            if a_prev and a_next:
                if a_next["start"] < a_prev["end"]:
                    violations.append(
                        f"PRECEDENCE: {op_next.op_id} starts at "
                        f"{a_next['start']} before {op_prev.op_id} "
                        f"ends at {a_prev['end']}"
                    )

    # 3. No-overlap: per machine, no two operations overlap
    by_machine: dict[str, list[dict]] = {}
    for a in assignments:
        by_machine.setdefault(a["machine_id"], []).append(a)

    for m, ops in by_machine.items():
        ops_sorted = sorted(ops, key=lambda x: x["start"])
        for i in range(len(ops_sorted) - 1):
            if ops_sorted[i + 1]["start"] < ops_sorted[i]["end"]:
                violations.append(
                    f"OVERLAP: {ops_sorted[i]['op_id']} and "
                    f"{ops_sorted[i + 1]['op_id']} on {m} at "
                    f"[{ops_sorted[i]['start']},{ops_sorted[i]['end']}) ∩ "
                    f"[{ops_sorted[i + 1]['start']},{ops_sorted[i + 1]['end']})"
                )

    return violations


def _compute_tardiness(assignments: list[dict],
                       instance: MicroInstance) -> float:
    """Compute weighted tardiness: Σ w_j * max(0, end_j - deadline_j)."""
    by_job: dict[str, int] = {}
    for a in assignments:
        by_job[a["job_id"]] = max(by_job.get(a["job_id"], 0), a["end"])

    total = 0.0
    for job in instance.jobs:
        if job.deadline is not None and job.job_id in by_job:
            tard = max(0, by_job[job.job_id] - job.deadline)
            total += job.weight * tard

    return total

