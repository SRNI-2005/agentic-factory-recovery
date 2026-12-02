"""CP-SAT reference result for the small research fixture."""

from dataclasses import dataclass

from coe.solver.engine import solve

from .fixture import Fixture
from .schedule import Placement, score_schedule


@dataclass(frozen=True)
class Reference:
    status: str
    weighted_tardiness: int
    makespan: int
    solve_seconds: float


def to_payload(fixture: Fixture, *, seed: int) -> dict:
    return {
        "instance_id": fixture.fixture_id, "schedule_type": "BASELINE",
        "parent_version_id": None,
        "config": {"alpha": 0.0, "beta": 1.0, "normalize_objectives": False,
                   "time_limit_seconds": 60, "random_seed": seed, "num_search_workers": 1},
        "machines": list(fixture.machines),
        "job_tardiness_weights": {j.job_id: j.weight for j in fixture.jobs},
        "jobs": [{
            "job_id": job.job_id, "family_id": None, "release_time": 0,
            "deadline": job.deadline, "priority": 1,
            "operations": [{
                "operation_id": op.operation_id, "sequence": seq,
                "status": "PENDING", "materials": [], "frozen": None,
                "alternatives": [{"machine_id": machine, "processing_time": duration, "workers": {}}
                                 for machine, duration in sorted(op.alternatives.items())],
            } for seq, op in enumerate(job.operations, 1)],
        } for job in fixture.jobs],
        "machine_initial_families": {}, "failed_machines": [], "setup_times": [], "warnings": [],
        "machine_downtime": [], "materials": [], "material_receipts": [],
        "worker_unavailability": [], "blocked_operations": [], "suspended_jobs": [],
    }


def solve_reference(fixture: Fixture, *, seed: int) -> Reference:
    result = solve(to_payload(fixture, seed=seed))
    status = result["status"]
    if status != "OPTIMAL":
        raise RuntimeError(f"CP-SAT reference requires OPTIMAL proof; returned {status}")
    placements = [Placement(a["operation_id"], a["machine_id"], a["start"])
                  for a in result["assignments"]]
    score = score_schedule(fixture, placements, horizon=result["makespan"])
    if score.weighted_tardiness != result["objective_value"]:
        raise RuntimeError("CP-SAT objective disagrees with independent weighted tardiness")
    return Reference(status, score.weighted_tardiness, score.makespan,
                     result["solve_duration_seconds"])
