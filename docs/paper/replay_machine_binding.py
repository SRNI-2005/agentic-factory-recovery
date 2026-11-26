"""Run the controlled machine-binding replay on the COE test database.

Run from the repository root with uv run python -m docs.paper.replay_machine_binding.
Each run creates a fresh baseline and isolated clones on port 5433.
"""
from __future__ import annotations

import json
import os
import subprocess
from importlib.metadata import version
from uuid import uuid4

TRUE_MACHINE = "M1"
EVENT_MINUTE = 1
DOWNTIME = 20
EXPLICIT = "Machine M1 failed at minute one."
ALIAS = "The primary station stopped at minute one."
CASES = (
    ("structured", None, "M1"),
    ("explicit_correct", EXPLICIT, "M1"),
    ("explicit_substitution", EXPLICIT, "M2"),
    ("alias_correct", ALIAS, "M1"),
    ("alias_substitution", ALIAS, "M2"),
)


def seed_baseline(session, name):
    from coe.db.models.fjsp import Job, Machine, Operation, OperationMachineAlternative
    from coe.db.models.provenance import Instance
    from coe.solver.committer import commit_solution
    from coe.solver.engine import solve
    from coe.solver.payload_builder import build_payload

    instance = Instance(name=name, source_name="paper-machine-binding")
    session.add(instance)
    session.flush()
    machines = [Machine(instance_id=instance.id, name=name) for name in ("M1", "M2")]
    session.add_all(machines)
    session.flush()
    for job_name in ("J-A", "J-B"):
        job = Job(instance_id=instance.id, name=job_name, deadline=30)
        session.add(job)
        session.flush()
        operation = Operation(instance_id=instance.id, job_id=job.id, sequence_number=1)
        session.add(operation)
        session.flush()
        for machine, duration in zip(machines, (4, 9)):
            session.add(OperationMachineAlternative(
                instance_id=instance.id, operation_id=operation.id,
                machine_id=machine.id, processing_time=duration,
            ))
    session.flush()
    payload = build_payload(session, instance_row=instance, alpha=1.0, beta=1.0,
                            time_limit_seconds=10, random_seed=42, num_search_workers=1)
    solution = solve(payload)
    if solution["status"] != "OPTIMAL" or solution["makespan"] != 8:
        raise RuntimeError(f"Unexpected baseline: {solution}")
    commit_solution(session, instance_row=instance, payload=payload, solution=solution)
    return instance


def read_schedule(session, instance_id):
    from coe.services.schedules import active

    schedule = active(session, instance_id)
    if schedule is None:
        raise RuntimeError("Expected an active schedule")
    entries = [
        {
            "operation": f"{row['job_name']}-O{row['sequence_number']}",
            "machine": row["machine_name"],
            "start": row["start_time"],
            "end": row["end_time"],
            "frozen": row["is_frozen"],
        }
        for row in schedule.entries
    ]
    return {
        "version": schedule.version.version_number,
        "makespan": schedule.version.makespan,
        "entries": sorted(entries, key=lambda row: (row["operation"], row["start"])),
    }


def replay(name, instance_id, label, narrative, proposed_machine):
    from coe.agents.graph import execute_recovery
    from coe.db.session import session_scope
    from coe.services.schedules import recovery_runs
    from tests.fixtures.llm.fake_client import FakeLLMClient

    record = {
        "kind": "MACHINE",
        "instance_id": name,
        "machine_id": proposed_machine,
        "event_type": "FAILURE",
        "occurred_at": EVENT_MINUTE,
        "estimated_downtime": DOWNTIME,
        "severity": "HIGH",
        "narrative_excerpt": narrative or "Structured machine failure",
    }
    response = json.dumps(record)
    answers = ['{"candidates": [], "final": true}', "Scripted explanation."]
    if narrative:
        translation_attempts = [response] * (2 if label == "explicit_substitution" else 1)
        args = {"trigger": "CLI", "narrative": narrative}
    else:
        translation_attempts = []
        args = {"trigger": "MQTT", "record": record, "source_message_id": f"{name}-failure"}
    outcome = execute_recovery(
        name, **args, client=FakeLLMClient(translation_attempts + answers),
        reference_clock=EVENT_MINUTE, lock_wait=5, max_retries=1,
    )
    state = outcome["state"]
    with session_scope() as session:
        schedule = read_schedule(session, instance_id)
        run = recovery_runs(session, instance_id)[0]
    if outcome["status"] not in ("COMMITTED", "TRANSLATION_FAILED"):
        raise RuntimeError(f"{label}: {outcome['status']} ({run['disruption_record_json']})")

    committed = outcome["status"] == "COMMITTED"
    conflicts = None
    if committed:
        conflicts = [
            row["operation"] for row in schedule["entries"]
            if row["machine"] == TRUE_MACHINE and not row["frozen"]
            and row["start"] < EVENT_MINUTE + DOWNTIME and EVENT_MINUTE < row["end"]
        ]
    return {
        "case": label,
        "narrative": narrative,
        "proposed_machine": proposed_machine,
        "recorded_machine": run["disruption_record_json"].get("machine_id"),
        "outcome": outcome["status"],
        "solver": (state.solution or {}).get("status"),
        "gate_passed": (state.gate_result or {}).get("passed"),
        "verify_passed": (state.verify_result or {}).get("passed"),
        "active_schedule": schedule,
        "new_work_overlapping_true_outage": conflicts,
    }


def main():
    os.environ.update({
        "DATABASE_URL": "postgresql+psycopg://coe:coe@127.0.0.1:5433/coe",
        "SOLVER_NUM_SEARCH_WORKERS": "1",
        "SOLVER_RANDOM_SEED": "42",
        "SOLVER_TIME_LIMIT_SECONDS": "10",
        "SOLVER_ALPHA_WEIGHT": "1",
        "SOLVER_BETA_WEIGHT": "1",
        "SOLVER_NORMALIZE_OBJECTIVES": "true",
        "QUANTUM_SHADOW_ENABLED": "false",
    })
    from coe.db.session import session_scope
    from coe.services.fork import fork_instance

    prefix = f"paper-binding-{uuid4().hex[:10]}"
    with session_scope() as session:
        baseline_instance = seed_baseline(session, prefix)
        baseline = read_schedule(session, baseline_instance.id)
        clones = []
        for label, narrative, proposed_machine in CASES:
            clone = fork_instance(session, baseline_instance, new_name=f"{prefix}-{label}")
            clones.append((clone.name, clone.id, label, narrative, proposed_machine))

    results = {
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "versions": {package: version(package) for package in ("ortools", "langgraph", "sqlalchemy")},
        "seed": 42,
        "solver_workers": 1,
        "actual_event": {"machine": TRUE_MACHINE, "start": EVENT_MINUTE,
                         "end": EVENT_MINUTE + DOWNTIME},
        "baseline": baseline,
        "cases": [replay(*clone) for clone in clones],
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
