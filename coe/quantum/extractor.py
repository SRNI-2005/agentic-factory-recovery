"""Deterministic micro-instance extractor (Phase 4 §4).

Selects the first 3 jobs (by job-name sort) whose full operation chains
all fit within a single common 2-machine set, with minimum durations ≤ 3
minutes each. Output is a JSON fixture; re-running with the same DB state
produces byte-identical output.

[Amendment 2026-09-11]: "fit 2 machines" = single-common-machine-set rule.
"""
from __future__ import annotations

import hashlib
import json
from itertools import combinations
from pathlib import Path

from coe.quantum.types import MicroInstance, MicroJob, MicroOperation


def extract_micro_instance(
    instance_name: str = "factory_demo_01",
    *,
    output_path: Path | None = None,
) -> MicroInstance:
    """Extract a deterministic ≤ QUANTUM_VAR_CEILING-binary micro-instance.

    Uses the DB to read jobs/operations/alternatives from the named instance,
    then selects 3 jobs fitting 2 machines per the spec §4 rule.
    """
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from coe.db.session import make_engine

    with Session(make_engine()) as session:
        inst_row = session.execute(
            text("SELECT id FROM instances WHERE name = :n"),
            {"n": instance_name},
        ).mappings().first()
        if inst_row is None:
            raise SystemExit(f"unknown instance '{instance_name}'")
        iid = inst_row["id"]

        # Load all jobs sorted by name
        jobs_raw = session.execute(text(
            "SELECT id, name FROM jobs WHERE instance_id = :iid ORDER BY name ASC"
        ), {"iid": iid}).mappings().all()

        # Load operations with alternatives
        job_ops: dict[int, list[dict]] = {}
        for j in jobs_raw:
            ops = session.execute(text(
                "SELECT o.id, o.sequence_number, o.name "
                "FROM operations o WHERE o.job_id = :jid "
                "ORDER BY o.sequence_number ASC"
            ), {"jid": j["id"]}).mappings().all()
            op_list = []
            for op in ops:
                alts = session.execute(text(
                    "SELECT oma.machine_id, m.name as machine_name, "
                    "       oma.processing_time "
                    "FROM operation_machine_alternatives oma "
                    "JOIN machines m ON m.id = oma.machine_id "
                    "WHERE oma.operation_id = :oid "
                    "ORDER BY m.name ASC"
                ), {"oid": op["id"]}).mappings().all()
                op_list.append({
                    "id": op["id"],
                    "sequence": op["sequence_number"],
                    "name": op["name"],
                    "alternatives": [dict(a) for a in alts],
                })
            job_ops[j["id"]] = op_list

        # Load machines
        machines = session.execute(text(
            "SELECT id, name FROM machines WHERE instance_id = :iid ORDER BY name ASC"
        ), {"iid": iid}).mappings().all()
        machine_names = {m["id"]: m["name"] for m in machines}

    # Find 3 jobs fitting a single common 2-machine set
    # Per spec: job-name sorted, single common machine set, min durations ≤ 3
    candidate_jobs = []
    for j in jobs_raw:
        ops = job_ops[j["id"]]
        # Check all ops have min duration ≤ 3
        all_short = True
        for op in ops:
            if not op["alternatives"]:
                all_short = False
                break
            min_dur = min(a["processing_time"] for a in op["alternatives"])
            if min_dur > 3:
                all_short = False
                break
        if all_short and ops:
            candidate_jobs.append(j)

    # Try all pairs of machines and find 3 jobs whose ops all fit
    selected_jobs = None
    selected_machines = None

    machine_ids = sorted(machine_names.keys())
    for m_pair in combinations(machine_ids, 2):
        m_set = set(m_pair)
        fitting = []
        for j in candidate_jobs:
            ops = job_ops[j["id"]]
            fits = True
            for op in ops:
                op_machines = {a["machine_id"] for a in op["alternatives"]}
                if not op_machines.issubset(m_set):
                    fits = False
                    break
            if fits:
                fitting.append(j)
                if len(fitting) == 3:
                    break
        if len(fitting) >= 3:
            selected_jobs = fitting[:3]
            selected_machines = [machine_names[m] for m in sorted(m_pair)]
            break

    if selected_jobs is None:
        raise SystemExit(
            f"no valid 3-job/2-machine triple found in '{instance_name}'")

    # Build micro-instance
    micro_jobs = []
    for j in selected_jobs:
        ops = job_ops[j["id"]]
        micro_ops = []
        for op in ops:
            alts = [
                {"machine_id": machine_names[a["machine_id"]],
                 "processing_time": a["processing_time"]}
                for a in op["alternatives"]
                if a["machine_id"] in {mid for mid in machine_ids
                                       if machine_names[mid] in selected_machines}
            ]
            micro_ops.append(MicroOperation(
                op_id=f"{j['name']}_op{op['sequence']}",
                job_id=j["name"],
                sequence=op["sequence"],
                alternatives=alts,
            ))
        micro_jobs.append(MicroJob(
            job_id=j["name"],
            job_name=j["name"],
            operations=micro_ops,
        ))

    # Get CP-SAT horizon for this micro-instance
    horizon = _compute_cpsat_horizon(micro_jobs)

    # Compute deadlines via TWK method
    micro_jobs = _add_deadlines(micro_jobs, horizon)

    micro = MicroInstance(
        source_instance=instance_name,
        machines=selected_machines,
        jobs=micro_jobs,
        horizon=horizon,
    )

    # Serialize and hash
    fixture = _to_json(micro)
    fixture_hash = hashlib.sha256(
        json.dumps(fixture, sort_keys=True).encode()
    ).hexdigest()
    micro = MicroInstance(
        source_instance=micro.source_instance,
        machines=micro.machines,
        jobs=micro.jobs,
        horizon=micro.horizon,
        fixture_hash=fixture_hash,
    )

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(_to_json(micro), indent=2, sort_keys=True))

    return micro


def load_micro_instance(path: Path) -> MicroInstance:
    """Load a micro-instance from a JSON fixture file."""
    data = json.loads(path.read_text())
    return _from_json(data)


def _compute_cpsat_horizon(jobs: list[MicroJob]) -> int:
    """Sum of max durations across all operations (upper bound)."""
    total = 0
    for job in jobs:
        for op in job.operations:
            if op.alternatives:
                total += max(a["processing_time"] for a in op.alternatives)
    return max(total, 1)


def _add_deadlines(jobs: list[MicroJob], horizon: int) -> list[MicroJob]:
    """TWK (Total Work Content) deadlines, weight = 1.0."""
    result = []
    for job in jobs:
        total_work = sum(
            min(a["processing_time"] for a in op.alternatives)
            for op in job.operations if op.alternatives
        )
        # TWK: deadline = allowance_factor * total_work
        deadline = max(int(1.5 * total_work), total_work + 1)
        result.append(MicroJob(
            job_id=job.job_id,
            job_name=job.job_name,
            operations=job.operations,
            deadline=min(deadline, horizon),
            weight=1.0,
        ))
    return result


def _to_json(micro: MicroInstance) -> dict:
    """Canonical JSON serialization."""
    return {
        "source_instance": micro.source_instance,
        "machines": micro.machines,
        "horizon": micro.horizon,
        "fixture_hash": micro.fixture_hash,
        "jobs": [
            {
                "job_id": j.job_id,
                "job_name": j.job_name,
                "deadline": j.deadline,
                "weight": j.weight,
                "operations": [
                    {
                        "op_id": op.op_id,
                        "job_id": op.job_id,
                        "sequence": op.sequence,
                        "alternatives": op.alternatives,
                    }
                    for op in j.operations
                ],
            }
            for j in micro.jobs
        ],
    }


def _from_json(data: dict) -> MicroInstance:
    """Deserialize from canonical JSON."""
    jobs = []
    for jd in data["jobs"]:
        ops = []
        for od in jd["operations"]:
            ops.append(MicroOperation(
                op_id=od["op_id"],
                job_id=od["job_id"],
                sequence=od["sequence"],
                alternatives=od["alternatives"],
            ))
        jobs.append(MicroJob(
            job_id=jd["job_id"],
            job_name=jd["job_name"],
            operations=ops,
            deadline=jd.get("deadline"),
            weight=jd.get("weight", 1.0),
        ))
    return MicroInstance(
        source_instance=data["source_instance"],
        machines=data["machines"],
        jobs=jobs,
        horizon=data["horizon"],
        fixture_hash=data.get("fixture_hash", ""),
    )

