"""DB-backed execution of authored replay snapshots on isolated forks."""

from __future__ import annotations

import hashlib
import json
import uuid

from .audit import audit_schedule
from .cases import policy_view, state_at


def _name(value):
    return value.case_id if hasattr(value, "case_id") else value["case_id"]


class DatabaseReplayAdapter:
    """Materialize an authored case, fork it, then use the production graph."""

    def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled):
        if isinstance(case, dict):
            raise TypeError("database replay requires a validated ReplayCase")
        unsupported = set()
        rows = []
        for variant in case.public_case.variants or (None,):
            source_name = f"p5-src-{uuid.uuid4().hex[:12]}"
            clone_name = f"p5-run-{uuid.uuid4().hex[:12]}"
            source_id = clone_id = None
            try:
                source_id = _materialize(case, source_name)
                clone_id = _fork(source_name, clone_name)
                rolling_incumbent = tuple(case.snapshot.assignments)
                for obs in case.public_case.observations:
                    view = policy_view(case, obs.reveal_at,
                                       variant_id=variant.variant_id if variant and
                                       variant.observation_id == obs.observation_id else None)
                    event = next((e for e in case.events if e.event_id == obs.truth_event_id), None)
                    kind = event.kind if policy == "structured" else obs.kind
                    if kind in unsupported:
                        rows.append({"event_id": obs.observation_id,
                                     "variant_id": variant.variant_id if variant else None,
                                     "outcome": "UNSUPPORTED_EVENT",
                                     "unsupported_kind": kind,
                                     "reason": "production ingestion has no physical adapter for this event"})
                        continue
                    if kind == "machine_up":
                        _restore_machine(clone_name, obs.resource_id, obs.reveal_at)
                        rows.append({"event_id": obs.observation_id,
                                     "variant_id": variant.variant_id if variant else None,
                                     "outcome": "RESTORATION_APPLIED",
                                     "committed": False,
                                     "independent_valid": None,
                                     "node_timings": {}})
                        continue
                    if policy == "structured":
                        draft = _record_from_event(event, clone_name, obs.reveal_at)
                        client = _ReplayClient({})
                        message_id = f"p5-{case.case_id}-{obs.observation_id}-{policy}"
                        narrative = None
                    else:
                        text = view.report or obs.text
                        draft = _record_from_observation(obs, clone_name, text)
                        client = _ReplayClient({text: draft})
                        message_id = None
                        narrative = text
                    evidence_draft = dict(draft)
                    if draft.get("kind") == "MATERIAL":
                        evidence_draft["quantity"] = obs.quantity
                    before = _normalize_schedule(
                        case, _latest_assignments(clone_name), rolling_incumbent,
                        obs.reveal_at)
                    pre_ingest = None
                    evidence_decisions = []
                    if evidence_enabled:
                        pub = [_public_mapping(o) for o in view.observations]
                        decision = _evidence(evidence_draft, pub)
                        evidence_decisions.append(decision)
                        if not decision.accepted:
                            rows.append({"event_id": obs.observation_id,
                                "variant_id": variant.variant_id if variant else None,
                                "outcome": "CLARIFICATION", "committed": False,
                                "internal_gate": None, "independent_valid": None,
                                "evidence": _evidence_json(decision), "node_timings": []})
                            continue
                        draft = _fill_from_evidence(draft, evidence_draft, pub, decision)
                        if policy != "structured":
                            client.translations[narrative] = draft
                        extras = {k: v for k, v in evidence_draft.items()
                                  if k not in draft}
                        pre_ingest = lambda state, observations=pub, extra=extras: _capture_evidence(
                            {**state.disruption_record, **extra}, observations,
                            evidence_decisions)
                    if kind in {"material_shortage", "receipt"}:
                        _apply_research_material_event(
                            clone_name, kind, event if policy == "structured" else obs,
                            obs.reveal_at)
                    from coe.agents.graph import execute_recovery
                    result = execute_recovery(
                        clone_name, trigger="CLI", narrative=narrative,
                        record=draft if message_id else None,
                        source_message_id=message_id,
                        reference_clock=obs.reveal_at, client=client,
                        pre_ingest=pre_ingest,
                        policy_options={"strategy_enabled": policy == "full_llm",
                                        "translation_client": client,
                                        "strategy_client": client})
                    state = result["state"]
                    after = _normalize_schedule(
                        case, _latest_assignments(clone_name), before, obs.reveal_at)
                    audit = None
                    if state.committed_version_id:
                        replay_case = case.model_copy(update={
                            "snapshot": case.snapshot.model_copy(
                                update={"assignments": before})})
                        omissions = _persisted_omissions(clone_name, replay_case)
                        audit = audit_schedule(
                            state_at(replay_case, obs.reveal_at,
                                     truth_through=case.snapshot.horizon,
                                     committed_omissions=omissions), after)
                    if state.committed_version_id is not None:
                        rolling_incumbent = tuple(after)
                    timings = _run_timings(result["run_id"])
                    rows.append({
                        "event_id": obs.observation_id,
                        "variant_id": variant.variant_id if variant else None,
                        "outcome": ("CLARIFICATION" if result["status"] == "EVIDENCE_HOLD"
                                    else result["status"]),
                        "run_id": result["run_id"],
                        "internal_gate": (state.gate_result or {}).get("passed"),
                        "committed": state.committed_version_id is not None,
                        "independent_valid": audit.valid if audit else None,
                        "independent_violations": ([v.model_dump() for v in audit.violations]
                                                    if audit else []),
                        "weighted_tardiness": audit.weighted_tardiness if audit else None,
                        "deferred_count": len(audit.deferred_operations) if audit else None,
                        "deferred_operations": list(audit.deferred_operations) if audit else [],
                        "operations_moved": audit.operations_moved if audit else None,
                        "node_timings": timings,
                        "wall_seconds": _wall_seconds(result["run_id"]),
                        "time_to_commit_seconds": _wall_seconds(result["run_id"]),
                        "evidence": (_evidence_json(evidence_decisions[-1])
                                     if evidence_decisions else None),
                        "solver_status": (state.solution or {}).get("status"),
                        "solver_calls": sum(row["node"] == "solve_node" for row in timings),
                        "llm_calls": client.calls,
                    })
            except Exception as exc:
                rows.append({"variant_id": variant.variant_id if variant else None,
                             "outcome": "ADAPTER_FAILURE",
                             "error": f"{type(exc).__name__}: {exc}"})
            finally:
                _remove_instances([clone_id, source_id])
        return rows


class _ReplayClient:
    def __init__(self, translations):
        self.translations = translations
        self.calls = 0

    def complete(self, *, system, user):
        self.calls += 1
        if "You translate factory disruption reports" in system:
            for report, record in self.translations.items():
                if report in user:
                    return json.dumps(record)
            return '{"error":"report not mapped"}'
        if "factory recovery strategist" in system:
            return '{"candidates": [], "final": true}'
        return "Scripted Phase 5 replay explanation."


def _record_from_event(event, instance, minute):
    occurred = event.start if event.kind in {"machine_down", "worker_absent"} else event.at
    return _record(event.kind, event.resource_id, event.sku, event.quantity,
                   event.start, event.end, instance, minute, occurred)


def _record_from_observation(obs, instance, text):
    occurred = obs.start if obs.start is not None else obs.reveal_at
    return _record(obs.kind, obs.resource_id, obs.sku, obs.quantity,
                   obs.start, obs.end, instance, obs.reveal_at, occurred,
                   text)


def _record(kind, resource, sku, quantity, start, end, instance, minute, occurred, text="replay"):
    common = {"instance_id": instance, "occurred_at": occurred,
              "severity": "HIGH", "narrative_excerpt": text}
    if kind in {"machine_down", "machine_failure"}:
        return {**common, "kind": "MACHINE", "machine_id": resource,
                "event_type": "FAILURE",
                "estimated_downtime": (end - start if start is not None and end is not None else None)}
    if kind in {"worker_absent", "worker_absence"}:
        return {**common, "kind": "WORKER", "worker_id": resource,
                "event_type": "WORKER_ABSENT",
                "estimated_absence": (end - start if start is not None and end is not None else None)}
    if kind in {"worker_return"}:
        return {**common, "kind": "WORKER", "worker_id": resource,
                "event_type": "WORKER_RETURN"}
    if kind in {"material_shortage"}:
        return {**common, "kind": "MATERIAL", "material_sku": sku,
                "event_type": "MATERIAL_SHORTAGE"}
    if kind in {"receipt", "material_restock"}:
        return {**common, "kind": "MATERIAL", "material_sku": sku,
                "event_type": "MATERIAL_RESTOCK"}
    raise ValueError(f"unsupported authored event kind: {kind}")


def _restore_machine(instance_name, machine_name, minute):
    """Named machine-state adapter matching `machine restore` semantics."""
    from coe.db.models.downtime import MachineDowntimeWindow
    from coe.db.models.fjsp import Machine
    from coe.db.session import session_scope
    from coe.db.models.provenance import Instance
    with session_scope() as session:
        inst = session.query(Instance).filter_by(name=instance_name).one()
        machine = session.query(Machine).filter_by(instance_id=inst.id, name=machine_name).one()
        for window in session.query(MachineDowntimeWindow).filter_by(
                instance_id=inst.id, machine_id=machine.id, downtime_until=None):
            window.downtime_until = max(window.downtime_from + 1, minute)
        machine.status = "ACTIVE"


def _apply_research_material_event(instance_name, kind, event, minute):
    """Material state adapter: telemetry is not a stock delta or receipt."""
    from coe.db.models.materials import Material, MaterialReceipt, MaterialTransaction
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope
    with session_scope() as session:
        inst = session.query(Instance).filter_by(name=instance_name).one()
        mat = session.query(Material).filter_by(instance_id=inst.id, sku=event.sku).one()
        if kind == "receipt":
            session.add(MaterialReceipt(instance_id=inst.id, material_id=mat.id,
                quantity=event.quantity, available_at=event.at if hasattr(event, "at") else minute,
                source="phase5-replay"))
            session.add(MaterialTransaction(instance_id=inst.id, material_id=mat.id,
                quantity=event.quantity, timestamp=event.at if hasattr(event, "at") else minute,
                transaction_type="RESTOCK", source="simulate"))
        else:
            # The loss is confined to this isolated clone. The independent audit
            # still applies the authored event to the original time-zero stock.
            mat.initial_stock = max(0, mat.initial_stock - event.quantity)


def _public_mapping(obs):
    row = obs.model_dump() if hasattr(obs, "model_dump") else dict(obs)
    field = {"machine_down": "machine_id", "machine_up": "machine_id",
             "worker_absent": "worker_id", "worker_return": "worker_id",
             "material_shortage": "material_sku", "receipt": "material_sku"}.get(row.get("kind"), "")
    out = {k: v for k, v in row.items() if k != "kind"}
    if field and row.get("resource_id") is not None:
        out[field] = row["resource_id"]
    out["occurred_at"] = row.get("start") or row.get("reveal_at")
    if row.get("start") is not None and row.get("end") is not None:
        duration = row["end"] - row["start"]
        if row.get("kind") == "machine_down":
            out["estimated_downtime"] = duration
        elif row.get("kind") == "worker_absent":
            out["estimated_absence"] = duration
    return out


def _evidence(draft, observations):
    from coe.research.evidence import check_evidence
    keys = ("kind", "machine_id", "worker_id", "material_sku", "occurred_at",
            "estimated_downtime", "estimated_absence")
    mapped = {key: draft.get(key) for key in keys if key in draft}
    return check_evidence(mapped, observations)


def _capture_evidence(draft, observations, captured):
    decision = _evidence(draft, observations)
    captured.append(decision)
    return decision


def _evidence_json(decision):
    from dataclasses import asdict
    return asdict(decision)


def _fill_from_evidence(draft, evidence_draft, observations, decision):
    """Fill absent draft values only from a single accepted public source."""
    out = dict(draft)
    for field, index in decision.sources.items():
        if out.get(field) is None and field in observations[index]:
            out[field] = observations[index][field]
    return out


def _required_draft_fields(draft):
    return {"MACHINE": ("machine_id",), "WORKER": ("worker_id",),
            "MATERIAL": ("material_sku", "quantity")}.get(draft.get("kind"), ())


def _materialize(case, name):
    from coe.db.models.fjsp import (Job, JobFamily, Machine, Operation,
        OperationMachineAlternative, SetupTime)
    from coe.db.models.materials import Material, OperationBom
    from coe.db.models.provenance import Instance
    from coe.db.models.schedule import ScheduleEntry, ScheduleVersion
    from coe.db.models.workers import Worker, WorkerRole, OperationMachineWorkerTime
    from coe.db.session import session_scope
    from coe.solver.committer import payload_hash

    if case.snapshot.machine_initial_families:
        raise ValueError("authored machine initial family cannot be represented by the persisted schema")
    stock_skus = set(case.snapshot.initial_stock) | set(case.snapshot.capacities)
    if any(case.snapshot.capacities.get(sku, case.snapshot.initial_stock.get(sku, 0))
           != case.snapshot.initial_stock.get(sku, 0) for sku in stock_skus):
        raise ValueError("authored material capacity differs from persisted initial stock")

    with session_scope() as session:
        inst = Instance(name=name, source_name="phase5-authored-snapshot", source_version="phase5-v1")
        session.add(inst); session.flush(); iid = inst.id
        machines = {n: Machine(instance_id=iid, name=n) for n in case.snapshot.machines}
        session.add_all(machines.values())
        roles = {"operator": WorkerRole(instance_id=iid, role_name="operator")}
        session.add_all(roles.values())
        session.flush()
        workers = {n: Worker(instance_id=iid, name=n, role_id=roles["operator"].id)
                   for n in case.snapshot.workers}
        session.add_all(workers.values())
        family_names = {op.family for op in case.snapshot.operations if op.family}
        families = {n: JobFamily(instance_id=iid, name=n) for n in sorted(family_names)}
        session.add_all(families.values())
        mats = {sku: Material(instance_id=iid, sku=sku,
                              initial_stock=case.snapshot.initial_stock.get(sku, 0),
                              reorder_point=None)
                for sku in sorted(set(case.snapshot.initial_stock) | set(case.snapshot.capacities) |
                                  {r.sku for op in case.snapshot.operations for r in op.requirements})}
        session.add_all(mats.values()); session.flush()
        jobs = {}
        for op in case.snapshot.operations:
            jobs.setdefault(op.job_id, Job(instance_id=iid, name=op.job_id,
                job_family_id=families[op.family].id if op.family else None,
                release_time=op.release, deadline=op.due, priority=op.weight))
        session.add_all(jobs.values()); session.flush()
        dbops = {}
        for op in case.snapshot.operations:
            dbop = Operation(instance_id=iid, job_id=jobs[op.job_id].id,
                             sequence_number=op.sequence + 1)
            session.add(dbop); session.flush(); dbops[op.operation_id] = dbop
            for alt in op.alternatives:
                session.add(OperationMachineAlternative(
                    instance_id=iid, operation_id=dbop.id,
                    machine_id=machines[alt.machine_id].id,
                    processing_time=alt.processing_time))
                for worker, duration in alt.workers.items():
                    session.add(OperationMachineWorkerTime(
                        instance_id=iid, operation_id=dbop.id,
                        machine_id=machines[alt.machine_id].id,
                        worker_id=workers[worker].id, processing_time=duration))
            for req in op.requirements:
                session.add(OperationBom(instance_id=iid, operation_id=dbop.id,
                    material_id=mats[req.sku].id, quantity_required=req.quantity))
        # Receipts are inserted only when their public observation is revealed.
        for setup in case.snapshot.setups:
            session.add(SetupTime(instance_id=iid, machine_id=machines[setup.machine_id].id,
                from_family_id=families[setup.from_family].id if setup.from_family else None,
                to_family_id=families[setup.to_family].id, setup_duration=setup.duration,
                source="phase5-authored"))
        assignments = {a.operation_id: a for a in case.snapshot.assignments}
        frozen_operations = {op.operation_id for op in case.snapshot.operations if op.frozen}
        if set(assignments) != set(dbops):
            raise ValueError("authored snapshot must contain one incumbent assignment per operation")
        payload = {"schedule_type": "BASELINE", "config": {
            "alpha": 1.0, "beta": 1.0, "time_limit_seconds": 60},
            "instance_id": name, "jobs": [], "machines": list(case.snapshot.machines),
            "machine_initial_families": dict(case.snapshot.machine_initial_families),
            "materials": [], "material_receipts": [], "failed_machines": [],
            "warnings": [], "setup_times": [], "parent_version_id": None}
        version = ScheduleVersion(instance_id=iid, version_number=1,
            schedule_type="BASELINE", solver_status="FEASIBLE", objective_value=0,
            makespan=max(a.end for a in assignments.values()), total_tardiness=0,
            alpha_weight=1, beta_weight=1, time_limit_seconds=60,
            solve_duration_seconds=0, payload_hash=payload_hash(payload), payload_json=payload)
        session.add(version); session.flush()
        for oid, a in assignments.items():
            op = dbops[oid]
            op.status = "SCHEDULED"
            session.add(ScheduleEntry(instance_id=iid, version_id=version.id,
                operation_id=op.id, machine_id=machines[a.machine_id].id,
                worker_id=workers[a.worker_id].id if a.worker_id else None,
                start_time=a.start, end_time=a.end, processing_time=a.processing_time,
                setup_time=a.setup_time, is_frozen=a.frozen,
                status="FROZEN" if a.frozen or oid in frozen_operations else "SCHEDULED"))
        session.flush()
        return iid


def _fork(source_name, clone_name):
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope
    from coe.services.fork import fork_instance
    with session_scope() as session:
        source = session.query(Instance).filter_by(name=source_name).one()
        return fork_instance(session, source, new_name=clone_name).id


def _remove_instances(ids):
    from sqlalchemy import delete
    from coe.db.base import Base
    from coe.db.models.provenance import Instance
    from coe.db.session import make_engine
    ids = [iid for iid in ids if iid is not None]
    if not ids:
        return
    with make_engine().begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name == "instances":
                continue
            if "instance_id" in table.c:
                connection.execute(delete(table).where(table.c.instance_id.in_(ids)))
            elif table.name == "scenario_sources":
                connection.execute(delete(table).where(
                    table.c.scenario_id.in_(ids) | table.c.source_instance_id.in_(ids)))
            elif "source_instance_id" in table.c:
                connection.execute(delete(table).where(table.c.source_instance_id.in_(ids)))
        connection.execute(delete(Instance.__table__).where(Instance.id.in_(ids)))


def _latest_assignments(instance_name):
    from sqlalchemy.orm import Session
    from coe.db.models.fjsp import Job, Machine, Operation
    from coe.db.models.provenance import Instance
    from coe.db.models.schedule import ScheduleEntry, ScheduleVersion
    from coe.db.models.workers import Worker
    from coe.db.session import make_engine
    from coe.research.cases import Assignment
    with Session(make_engine()) as session:
        iid = session.query(Instance.id).filter_by(name=instance_name).scalar()
        version = session.query(ScheduleVersion).filter_by(instance_id=iid, rolled_back=False).order_by(
            ScheduleVersion.version_number.desc()).first()
        rows = session.query(ScheduleEntry, Operation, Job, Machine, Worker).join(
            Operation, Operation.id == ScheduleEntry.operation_id).join(
            Job, Job.id == Operation.job_id).join(Machine, Machine.id == ScheduleEntry.machine_id).outerjoin(
            Worker, Worker.id == ScheduleEntry.worker_id).filter(
            ScheduleEntry.version_id == version.id).order_by(Job.name, Operation.sequence_number).all()
        return [Assignment(operation_id=f"{job.name}:{op.sequence_number - 1}",
            job_id=job.name, machine_id=machine.name,
            worker_id=worker.name if worker else None,
            start=entry.start_time, end=entry.end_time,
            processing_time=entry.processing_time,
            setup_start=entry.start_time-entry.setup_time,
            setup_end=entry.start_time, setup_time=entry.setup_time,
            frozen=entry.status == "FROZEN") for entry, op, job, machine, worker in rows]


def _normalize_schedule(case, persisted, previous, minute):
    """Map database IDs through job/sequence and restore lost setup echoes."""
    from coe.research.cases import Assignment
    operations = {(op.job_id, op.sequence): op.operation_id for op in case.snapshot.operations}
    prior = {row.operation_id: row for row in previous}
    normalized = []
    for row in persisted:
        sequence = int(row.operation_id.rsplit(":", 1)[1])
        operation_id = operations[(row.job_id, sequence)]
        old = prior.get(operation_id)
        unchanged = old is not None and (
            row.machine_id, row.worker_id, row.start, row.end
        ) == (old.machine_id, old.worker_id, old.start, old.end)
        if unchanged and row.setup_time == 0 and old.setup_time:
            row = row.model_copy(update={"setup_start": old.setup_start,
                "setup_end": old.setup_end, "setup_time": old.setup_time})
        normalized.append(row.model_copy(update={
            "operation_id": operation_id,
            "frozen": row.frozen or row.start <= minute,
        }))
    return tuple(normalized)


def _persisted_omissions(instance_name, case):
    from sqlalchemy.orm import Session
    from coe.db.models.fjsp import Job, Operation
    from coe.db.models.provenance import Instance
    from coe.db.session import make_engine
    with Session(make_engine()) as session:
        iid = session.query(Instance.id).filter_by(name=instance_name).scalar()
        blocked = session.query(Operation, Job).join(Job).filter(
            Operation.instance_id == iid, Operation.status == "BLOCKED").all()
        keys = {(job.name, op.sequence_number - 1) for op, job in blocked}
    return {op.operation_id for op in case.snapshot.operations if (op.job_id, op.sequence) in keys}


def _run_timings(run_id):
    from sqlalchemy.orm import Session
    from coe.db.models.recovery import RecoveryRun
    from coe.db.session import make_engine
    with Session(make_engine()) as session:
        run = session.get(RecoveryRun, run_id)
        return run.node_timings_json or []


def _wall_seconds(run_id):
    from sqlalchemy.orm import Session
    from coe.db.models.recovery import RecoveryRun
    from coe.db.session import make_engine
    with Session(make_engine()) as session:
        run = session.get(RecoveryRun, run_id)
        return (run.finished_at - run.started_at).total_seconds()
