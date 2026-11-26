"""Paired machine-failure study using COE's actual recovery graph and test DB."""
from __future__ import annotations

import argparse
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
from random import Random
import re
import subprocess
import sys
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from docs.paper.replay_machine_binding import read_schedule

SEED = 42
SOLVE_CAP = 1
SHOPS = ("s19", "s41", "s67", "s113", "mk01", "mk02", "mk04", "mk05")
CONDITIONS = (
    "explicit_correct", "explicit_substitution", "alias_substitution",
    "telemetry_substitution", "conflicting_evidence", "unresolved_report",
)
POLICIES = {
    "current": (False, False, "narrative"),
    "clock": (False, True, "narrative"),
    "evidence": (True, False, "narrative"),
    "both": (True, True, "narrative"),
    "rules": (True, True, "rules"),
    "reference": (False, True, "reference"),
}


def resolve_machine(report, machines, aliases, telemetry):
    """Select a uniquely supported machine or return the reason to defer."""
    from coe.agents.records import resource_id_tokens

    evidence = {telemetry} if telemetry else set()
    for token in resource_id_tokens(report.upper()):
        if token.startswith("MAT") or not token.startswith("M"):
            continue
        digits = int(re.search(r"\d+$", token).group())
        matches = {name for name in machines if int(name[1:]) == digits}
        if len(matches) != 1:
            return None, "unrecognized"
        evidence.update(matches)
    for alias, machine in aliases.items():
        if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", report, re.IGNORECASE):
            evidence.add(machine)
    if evidence.difference(machines):
        return None, "unrecognized"
    if len(evidence) > 1:
        return None, "conflicting"
    if not evidence:
        return None, "unsupported"
    return evidence.pop(), "supported"


def audit_schedule(entries, real_machine, outage_start, outage_end, decision_clock):
    """Score persisted assignments against the reference, including frozen exposure."""
    outage_conflicts, preclock_starts, frozen_outage_conflicts = [], [], []
    for row in entries:
        overlaps = (row["machine"] == real_machine and row["start"] < outage_end
                    and row["end"] > outage_start)
        if row["frozen"]:
            if overlaps:
                frozen_outage_conflicts.append(row["operation"])
        else:
            if overlaps:
                outage_conflicts.append(row["operation"])
            if row["start"] < decision_clock:
                preclock_starts.append(row["operation"])
    return {
        "outage_conflicts": outage_conflicts,
        "preclock_starts": preclock_starts,
        "frozen_outage_conflicts": frozen_outage_conflicts,
    }


def configure_study():
    os.environ.update({
        "DATABASE_URL": "postgresql+psycopg://coe:coe@127.0.0.1:5433/coe",
        "SOLVER_NUM_SEARCH_WORKERS": "1",
        "SOLVER_RANDOM_SEED": str(SEED),
        "SOLVER_TIME_LIMIT_SECONDS": str(SOLVE_CAP),
        "SOLVER_ALPHA_WEIGHT": "1",
        "SOLVER_BETA_WEIGHT": "1",
        "SOLVER_NORMALIZE_OBJECTIVES": "true",
        "QUANTUM_SHADOW_ENABLED": "false",
    })
    from coe.config import get_settings

    get_settings.cache_clear()


def add_synthetic_shop(session, name, seed):
    from coe.db.models.fjsp import Job, Machine, Operation, OperationMachineAlternative
    from coe.db.models.provenance import Instance

    rng = Random(seed)
    count = 4 if seed < 60 else 6
    instance = Instance(name=name, source_name="paper-synthetic")
    session.add(instance)
    session.flush()
    machines = [
        Machine(instance_id=instance.id, name=f"M{number + 1}")
        for number in range(3 if count == 4 else 4)
    ]
    session.add_all(machines)
    session.flush()
    for number in range(count):
        job = Job(instance_id=instance.id, name=f"J{number + 1}",
                  deadline=12 + number * 3, priority=1 + number % 3)
        session.add(job)
        session.flush()
        for sequence in (1, 2):
            op = Operation(instance_id=instance.id, job_id=job.id, sequence_number=sequence)
            session.add(op)
            session.flush()
            eligible = rng.sample(machines, 2 + (number + sequence) % (len(machines) - 1))
            for machine in sorted(eligible, key=lambda row: row.name):
                session.add(OperationMachineAlternative(
                    instance_id=instance.id, operation_id=op.id, machine_id=machine.id,
                    processing_time=rng.randrange(3, 11),
                ))
    session.flush()
    return instance


def prepare_shop(label, instance_name):
    from coe.db.models.fjsp import Job, Machine
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope
    from coe.parsers.mk01 import import_mk01
    from coe.solver.committer import commit_solution
    from coe.solver.engine import solve
    from coe.solver.payload_builder import build_payload

    source = None
    if label.startswith("mk"):
        path = Path("data/raw") / label / f"{label}.txt"
        source = {"file": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}
        imported_id = import_mk01(path, instance_name=instance_name)
    with session_scope() as session:
        instance = (session.get(Instance, imported_id) if source
                    else add_synthetic_shop(session, instance_name, int(label[1:])))
        payload = build_payload(session, instance_row=instance, alpha=1, beta=1,
                                time_limit_seconds=10, random_seed=SEED, num_search_workers=1)
        solution = solve(payload)
        if solution["status"] not in ("OPTIMAL", "FEASIBLE"):
            raise RuntimeError(f"{label} initial solve returned {solution['status']}")
        commit_solution(session, instance_row=instance, payload=payload, solution=solution)
        machines = [row[0] for row in (
            session.query(Machine.name).filter_by(instance_id=instance.id)
            .order_by(Machine.name).all()
        )]
        deadlines = dict(
            session.query(Job.name, Job.deadline).filter_by(instance_id=instance.id).all()
        )
        return {
            "label": label, "source": source, "baseline_status": solution["status"],
            "instance_id": instance.id, "baseline": read_schedule(session, instance.id),
            "machines": machines, "deadlines": deadlines,
        }


def build_cases(shop):
    baseline = shop["baseline"]
    machine_names = shop["machines"]
    aliases = {f"{word} workstation": machine for word, machine in zip(
        ("amber", "birch", "cedar", "delta", "elm", "flint", "granite", "hazel"),
        machine_names,
    )}
    intervals = [row for row in baseline["entries"] if row["end"] - row["start"] >= 2]
    for timing, target in (("early", 1), ("later", baseline["makespan"] // 2)):
        active = min(intervals, key=lambda row: (
            abs(row["start"] + 1 - target), row["start"], row["machine"], row["operation"],
        ))
        onset = active["start"] + 1
        decision_clock = onset + (2 if timing == "later" else 0)
        outage_duration = max(8, baseline["makespan"] // 2)
        machine = active["machine"]
        other = machine_names[(machine_names.index(machine) + 1) % len(machine_names)]
        alias = next(name for name, value in aliases.items() if value == machine)
        scenarios = (
            (f"Machine {machine} stopped at minute {onset}.", machine, None),
            (f"Machine {machine} went down at minute {onset}.", other, None),
            (f"The {alias} failed at minute {onset}.", other, None),
            (f"A workstation stopped at minute {onset}.", other, machine),
            (f"The {alias} stopped at minute {onset}.", other, other),
            (f"One machine went down at minute {onset}.",
             machine if timing == "early" else other, None),
        )
        for condition, (report, proposed, telemetry) in zip(CONDITIONS, scenarios, strict=True):
            yield {
                "id": f"{shop['label']}-{timing}-{condition}", "shop": shop["label"],
                "timing": timing, "condition": condition, "report": report,
                "machines": machine_names, "aliases": aliases, "telemetry": telemetry,
                "onset": onset, "decision_clock": decision_clock, "outage_duration": outage_duration,
                "reference_machine": machine, "scripted_machine": proposed,
            }


def summarize_schedule(schedule, baseline, deadlines):
    original = {row["operation"]: row for row in baseline["entries"]}
    ends = {}
    changes = 0
    move_minutes = 0
    for entry in schedule["entries"]:
        job = entry["operation"].rsplit("-O", 1)[0]
        ends[job] = max(ends.get(job, 0), entry["end"])
        prior = original.get(entry["operation"])
        if prior:
            changes += entry["machine"] != prior["machine"]
            move_minutes += abs(entry["start"] - prior["start"])
    return {
        "machine_changes": changes, "total_start_shift_minutes": move_minutes,
        "unassigned_baseline_operations": len(set(original) -
                                              {row["operation"] for row in schedule["entries"]}),
        "total_tardiness": sum(max(0, end - deadlines[job]) for job, end in ends.items()
                               if deadlines[job] is not None),
        "jobs_with_deadlines": sum(deadline is not None for deadline in deadlines.values()),
    }


def replay(case, shop, policy, instance_name):
    from coe.agents.graph import execute_recovery
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope
    from coe.services.fork import fork_instance
    from coe.services.schedules import recovery_runs
    from docs.paper.clock_guard import enforce_recovery_clock
    from tests.fixtures.llm.fake_client import FakeLLMClient

    with session_scope() as session:
        source = session.get(Instance, shop["instance_id"])
        clone_id = fork_instance(session, source, instance_name).id
    check_evidence, check_clock, intake = POLICIES[policy]
    started = perf_counter()
    reason = None
    proposed = case["scripted_machine"]
    if check_evidence:
        proposed, reason = resolve_machine(case["report"], case["machines"],
                                           case["aliases"], case["telemetry"])
    if intake == "reference":
        proposed = case["reference_machine"]
    timings = {}
    if proposed is None:
        status, solver_status, recorded = "DEFERRED", None, None
        gate_passed = verify_passed = None
    else:
        record = {
            "kind": "MACHINE", "instance_id": instance_name, "machine_id": proposed,
            "event_type": "FAILURE", "occurred_at": case["onset"],
            "estimated_downtime": case["outage_duration"], "severity": "HIGH",
            "narrative_excerpt": case["report"],
        }
        responses = ['{"candidates": [], "final": true}', "Scripted explanation."]
        if intake == "narrative":
            responses.insert(0, json.dumps(record))
            args = {"trigger": "CLI", "narrative": case["report"]}
        else:
            args = {"trigger": "MQTT", "record": record, "source_message_id": instance_name}
        with enforce_recovery_clock(check_clock):
            result = execute_recovery(
                instance_name, **args, client=FakeLLMClient(responses),
                reference_clock=case["decision_clock"], max_retries=0, lock_wait=5,
            )
        status = result["status"]
        state = result["state"]
        solver_status = (state.solution or {}).get("status")
        recorded = (state.disruption_record or {}).get("machine_id")
        gate_passed = (state.gate_result or {}).get("passed")
        verify_passed = (state.verify_result or {}).get("passed")
        for item in state.node_timings:
            node = item["node"]
            timings[node] = timings.get(node, 0) + item["elapsed_ms"]
    elapsed_ms = round((perf_counter() - started) * 1000, 3)

    with session_scope() as session:
        schedule = read_schedule(session, clone_id)
        if status == "STREAMING_ERROR":
            details = recovery_runs(session, clone_id)[0]["disruption_record_json"]
            raise RuntimeError(f"{case['id']} / {policy}: {details}")
    committed = status == "COMMITTED" and schedule["version"] > 1
    if (status == "COMMITTED") != committed:
        raise RuntimeError(f"{case['id']} / {policy}: terminal status and active version disagree")
    audit = audit_schedule(schedule["entries"], case["reference_machine"], case["onset"],
                           case["onset"] + case["outage_duration"], case["decision_clock"])
    outage_work = audit["outage_conflicts"] + audit["frozen_outage_conflicts"]
    misbound = committed and recorded != case["reference_machine"]
    inconsistent = committed and bool(misbound or audit["outage_conflicts"] or audit["preclock_starts"])
    return {
        "case": case["id"], "policy": policy, "status": status, "solver_status": solver_status,
        "evidence": reason, "recorded_machine": recorded, "gate_passed": gate_passed,
        "verify_passed": verify_passed, "committed": committed, "misbound": misbound,
        "inconsistent": inconsistent, "elapsed_ms": elapsed_ms, "node_elapsed_ms": timings,
        "active_version": schedule["version"], "makespan": schedule["makespan"],
        "audit": audit if committed else None,
        "retained_outage_exposure": outage_work if not committed else None,
        "schedule_change": summarize_schedule(schedule, shop["baseline"], shop["deadlines"])
        if committed else None,
        "entries": schedule["entries"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shops", nargs="+", choices=SHOPS, default=SHOPS)
    args = parser.parse_args()
    configure_study()
    from coe import cli

    prefix = f"paper-study-{uuid4().hex[:10]}"
    cases, shops, trials = [], [], []
    # Keep the same time cap in all arms of this experiment.
    with patch.object(cli, "_recovery_floor", side_effect=lambda seconds: seconds):
        for label in args.shops:
            shop = prepare_shop(label, f"{prefix}-{label}")
            shops.append({key: value for key, value in shop.items() if key != "instance_id"})
            for case in build_cases(shop):
                cases.append(case)
                policies = list(POLICIES)
                Random(f"{SEED}:{case['id']}").shuffle(policies)
                for policy in policies:
                    trials.append(replay(case, shop, policy, f"{prefix}-{case['id']}-{policy}"))
            print(f"{label}: {len(trials)} trials completed", file=sys.stderr, flush=True)
    output = {
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "versions": {name: version(name) for name in ("ortools", "langgraph", "sqlalchemy")},
        "solver_workers": 1, "solver_seed": SEED, "recovery_time_limit_seconds": SOLVE_CAP,
        "shops": shops, "cases": cases, "trials": trials,
    }
    print(json.dumps(output, separators=(",", ":")))


if __name__ == "__main__":
    main()
