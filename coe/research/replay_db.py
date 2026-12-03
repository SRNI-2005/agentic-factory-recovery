"""Replay authored trajectories on isolated database forks."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from itertools import product
from math import prod
import uuid

from .audit import audit_schedule
from .cases import ReplayCase, state_at
from .evidence import EvidenceDecision, check_evidence
from .replay_policy import (
    INCOMPLETE_PROMPT, PROMPT_ADDENDUM, PolicyClient, event_record, incomplete_record,
    parse_replay_record, text_fields,
)

_RESTORATIONS = {"RESTORE", "WORKER_RETURN"}
_MATERIAL = {"MATERIAL_SHORTAGE", "MATERIAL_RESTOCK"}
_MAX_TRAJECTORIES = 32
_DRAFT_FIELDS = {"machine_id", "worker_id", "material_sku", "occurred_at", "event_type",
                 "estimated_downtime", "estimated_absence", "quantity"}


class DatabaseReplayAdapter:
    def __init__(self, *, solve_budget=60, live_client_factory=None):
        self.solve_budget = solve_budget
        self.live_client_factory = live_client_factory

    def validate_cases(self, cases):
        for case in cases:
            validated = ReplayCase.model_validate(case)
            _variant_groups(validated)
            if validated.events:
                _validate_job_fields(validated)

    def _provider(self, client_mode, policy):
        if client_mode == "live" and policy in {"llm_translation", "full_llm"}:
            from coe.agents.llm_client import make_llm_client
            from coe.config import get_settings

            settings = get_settings()
            factory = self.live_client_factory or make_llm_client
            return factory(settings), {"provider": settings.llm_provider, "model": settings.llm_model}
        return None, None

    def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled, client_mode="scripted"):
        if isinstance(case, dict):
            case = ReplayCase.model_validate(case)
        if not case.events:
            return []
        source_name = f"p5-src-{uuid.uuid4().hex[:12]}"
        source_id = None
        rows = []
        variants = list(_trajectories(case))
        _validate_job_fields(case)
        try:
            provider = self._provider(client_mode, policy)
            source_id = _materialize(case, source_name)
        except Exception as exc:
            for variant_map in variants:
                rows.extend(_failure(meta, exc) for meta, _, _ in _steps(case, policy, variant_map))
            return rows

        try:
            for variant_map in variants:
                steps = list(_steps(case, policy, variant_map))
                clone_name = f"p5-run-{uuid.uuid4().hex[:12]}"
                clone_id = None
                try:
                    clone_id = _fork(source_name, clone_name)
                except Exception as exc:
                    rows.extend(_failure(meta, exc) for meta, _, _ in steps)
                    continue
                inventory_losses = []
                incumbent = case.snapshot.assignments
                try:
                    for index, (meta, event, observation) in enumerate(steps):
                        next_minute = (steps[index + 1][0]["clock_minute"]
                                       if index + 1 < len(steps) else case.snapshot.horizon)
                        try:
                            row, incumbent = self._step(
                                case, clone_name, meta, event, observation, incumbent,
                                inventory_losses, policy, seed, evidence_enabled, provider,
                                next_minute)
                        except Exception as exc:
                            row = _failure(meta, exc)
                        rows.append(row)
                finally:
                    _cleanup(rows, [clone_id], event_id="clone-cleanup",
                             trajectory_id=steps[0][0]["trajectory_id"] if steps else "base")
        finally:
            _cleanup(rows, [source_id], event_id="source-cleanup")
        return rows

    def _step(self, case, clone, meta, event, observation, incumbent, inventory_losses,
              policy, seed, evidence_enabled, provider, next_minute):
        from coe.agents.graph import execute_recovery
        from coe.agents.nodes.manager import run_manager_compile
        from coe.agents.records import check_narrative_ids, validate_record_fields
        from coe.db.session import session_scope

        minute = meta["clock_minute"]
        if policy == "structured" and event.kind == "defer":
            return {**meta, "outcome": "NO_RECOVERY_EVENT"}, incumbent
        if policy != "structured" and observation is None:
            return {**meta, "outcome": "MISSING_INPUT", "missing_input": True}, incumbent

        structured = policy == "structured"
        draft = (_event_draft(event, clone) if structured else None)
        report = None if structured else meta["report"]
        resources = _resources(case)
        public = [] if structured else _public_sources(observation, report, meta, resources)
        live, provider_label = provider
        translator = PolicyClient(role="deterministic" if policy == "deterministic_text" else "translation",
                                  instance=clone, text=report, minute=minute, resources=resources,
                                  live_client=live, provider=provider_label)
        strategy_fixture = (
            [{"type": "DEFER_JOB", "job_id": "job-m3", "release_offset": 24}]
            if report == "Machine M2 down from minute 5 through 20" else []
        )
        strategy = PolicyClient(role="strategy", instance=clone, strategy=strategy_fixture,
                                live_client=live if policy == "full_llm" else None,
                                provider=provider_label if policy == "full_llm" else None)
        explanation = PolicyClient(role="explanation", instance=clone,
                                   live_client=live if policy == "full_llm" else None,
                                   provider=provider_label if policy == "full_llm" else None)
        decisions = []
        physical = []
        drafts = []
        solve_config = {"random_seed": seed, "num_search_workers": 1,
                        "time_limit_seconds": self.solve_budget}
        solver_calls = []

        def compile_payload(state):
            return run_manager_compile(state, solver_options=solve_config,
                                       inventory_losses=inventory_losses, use_event_windows=True,
                                       initial_families=case.snapshot.machine_initial_families)

        def before_ingest(state):
            accepted = dict(state.disruption_record)
            drafts.append(accepted)
            fields = {key: value for key, value in accepted.items() if key in _DRAFT_FIELDS}
            fields["kind"] = accepted["kind"]
            if evidence_enabled:
                sources = ([{"source_id": event.event_id, **fields}] if structured else public)
                for duration in ("estimated_downtime", "estimated_absence"):
                    if any(source.get(duration) is not None for source in sources):
                        fields.setdefault(duration, None)
                decision = check_evidence(fields, sources)
                decisions.append(decision)
                if not decision.accepted:
                    return False
                by_id = {source["source_id"]: source for source in sources}
                for field, source_id in decision.sources.items():
                    if accepted.get(field) is None:
                        accepted[field] = by_id[source_id][field]
            try:
                accepted = parse_replay_record(accepted)
                with session_scope() as session:
                    validate_record_fields(accepted, session=session, instance_name=clone)
                if report is not None:
                    check_narrative_ids(accepted, narrative=report, valid_ids=resources)
            except ValueError as exc:
                prior = decisions[-1] if decisions else None
                decisions.append(EvidenceDecision(
                    False, prior.sources if prior else {},
                    question="Can you confirm the disruption details?",
                    validation_error=_redact(str(exc), clone)))
                return False
            event_type = accepted["event_type"]
            if event_type in _MATERIAL and accepted.get("quantity") is None:
                decisions.append(EvidenceDecision(False, {}, ("quantity",),
                                                  question="What quantity was lost or restocked?"))
                return False
            if event_type in _RESTORATIONS:
                physical.append(_restore_resource(clone, accepted))
                return state.model_copy(update={"disruption_record": accepted, "event_applied": True})
            if event_type in _MATERIAL:
                physical.append(_apply_material(clone, accepted, inventory_losses))
            return state.model_copy(update={"disruption_record": accepted, "ingest_allowed": True,
                                            "source_message_id": f"p5-{clone}-{meta['event_id']}"})

        previous_version = _last_version(clone)
        if incumbent is None:
            active_version, _ = _last_version(clone, active=True)
            assignments, _ = _version_data(clone, case, active_version)
            incumbent = _normalize_schedule(case, assignments, (), minute)
        result = execute_recovery(
            clone, trigger="CLI", narrative=report, record=draft,
            source_message_id=(f"p5-{clone}-{meta['event_id']}" if structured else None),
            reference_clock=minute, client=explanation, pre_ingest=before_ingest,
            policy_options={
                "translation_client": translator,
                "translation_options": {"record_parser": parse_replay_record,
                                        "prompt_addendum": PROMPT_ADDENDUM + (
                                            INCOMPLETE_PROMPT if evidence_enabled else ""),
                                        "incomplete_parser": incomplete_record if evidence_enabled else None},
                "strategy_enabled": policy == "full_llm", "strategy_client": strategy,
                "compile": compile_payload, "solve_budget": self.solve_budget,
                "record_solve": solver_calls.append,
                "after_ingest": _use_finite_windows,
            })
        state = result["state"]
        timing, wall, recorded = _run_record(result["run_id"])
        status = result["status"]
        outcome = "CLARIFICATION" if recorded.get("evidence_hold") else status
        validation_error = (recorded.get("validation_error") or recorded.get("error")
                            or (decisions[-1].validation_error if decisions else None))
        if status == "TRANSLATION_FAILED" and not recorded.get("evidence_hold") \
                and validation_error and "translator refused:" in validation_error:
            outcome = "ABSTENTION"
        latest_version = _last_version(clone)
        new_version = latest_version if latest_version[0] != previous_version[0] else None
        committed = new_version is not None and not new_version[1]
        audit = hindsight = audit_error = None
        after = None
        if new_version is not None:
            if committed:
                outcome = "COMMITTED"
            else:
                outcome = "VERIFIER_ROLLBACK"
            prior_incumbent = incumbent
            try:
                persisted, omissions = _version_data(clone, case, new_version[0])
                after = _normalize_schedule(case, persisted, prior_incumbent, minute)
                if committed:
                    incumbent = after
                audit_case = case.model_copy(update={
                    "snapshot": case.snapshot.model_copy(update={"assignments": prior_incumbent})})
                audit = audit_schedule(state_at(audit_case, minute, committed_omissions=omissions), after)
                hindsight = audit_schedule(state_at(
                    audit_case, minute, truth_through=case.snapshot.horizon,
                    committed_omissions=omissions), after)
            except Exception as exc:
                audit_error = _redact(f"{type(exc).__name__}: {exc}", clone)
                if committed and incumbent is prior_incumbent:
                    incumbent = None

        disposition = "required" if meta.get("actionable") is False else (
            "unnecessary" if meta.get("actionable") is True else None)
        translated = dict(state.disruption_record or (drafts[-1] if drafts else {}))
        translated.pop("instance_id", None)
        responses = translator.responses + strategy.responses + explanation.responses
        return ({
            **meta, "outcome": outcome, "committed": committed,
            "status": status, "run_id": result["run_id"],
            "translated": translated or None,
            "validation_error": _redact(validation_error, clone),
            "clarification_class": disposition if outcome == "CLARIFICATION" else None,
            "internal_gate": (state.gate_result or {}).get("passed", True if new_version else None),
            "internal_gate_result": state.gate_result,
            "verifier_result": state.verify_result,
            "independent_valid": audit.valid if audit else None,
            "audit_error": audit_error,
            "independent_violations": [v.model_dump() for v in audit.violations] if audit else [],
            "hindsight_valid": hindsight.valid if hindsight else None,
            "weighted_tardiness": audit.weighted_tardiness if audit else None,
            "deferred_count": len(audit.deferred_operations) if audit else None,
            "deferred_operations": list(audit.deferred_operations) if audit else [],
            "committed_omissions": list(audit.committed_omissions) if audit else [],
            "persisted_assignments": [row.model_dump() for row in after] if after is not None else None,
            "operations_moved": audit.operations_moved if audit else None,
            "productive_minutes": (_productive_minutes(case, incumbent, minute, next_minute)
                                   if incumbent is not None else None),
            "node_timings": timing, "wall_seconds": wall,
            "time_to_commit_seconds": _node_end(timing, "commit_node") if committed else None,
            "hold_latency_seconds": _node_end(timing, "pre_ingest") if outcome == "CLARIFICATION" else None,
            "evidence": asdict(decisions[-1]) if decisions else None,
            "physical_events": physical,
            "compiled_inventory": {
                key: state.compiled_payload[key]
                for key in ("materials", "material_receipts")
            } if state.compiled_payload and physical else None,
            "solver_status": (state.solution or {}).get("status"),
            "solver_configuration": solve_config,
            "solver_calls": len(solver_calls), "solver_call_settings": solver_calls,
            "strategy_verdicts": state.round_verdicts,
            "llm_calls": sum(response["role"] != "deterministic" for response in responses),
            "responses": responses,
        }, incumbent)


def _variant_groups(case):
    grouped = defaultdict(list)
    for variant in case.public_case.variants:
        grouped[variant.observation_id].append(variant)
    if prod(map(len, grouped.values())) > _MAX_TRAJECTORIES:
        raise ValueError(f"{case.case_id} supports at most {_MAX_TRAJECTORIES} trajectories")
    return grouped.values()


def _trajectories(case):
    for selection in product(*_variant_groups(case)):
        yield {v.observation_id: v for v in selection}


def _steps(case, policy, variants):
    trajectory = "+".join(v.variant_id for v in variants.values()) or "base"
    truth = {event.event_id: event for event in case.events}
    observations = defaultdict(list)
    for obs in case.public_case.observations:
        observations[obs.truth_event_id].append(obs)
    reference_observations = {}
    steps = []
    for event in case.events:
        linked = observations.get(event.event_id, [])
        match = next((obs for obs in linked if obs.reveal_at == event.announcement),
                     linked[0] if linked else None)
        if match is not None:
            reference_observations[event.event_id] = match.observation_id
        if policy == "structured":
            steps.append((event.announcement, f"truth:{event.event_id}", event, match))
        elif match is None:
            steps.append((event.announcement, f"truth:{event.event_id}", event, None))
    if policy != "structured":
        for obs in case.public_case.observations:
            event = truth[obs.truth_event_id]
            match_id = (f"truth:{event.event_id}"
                        if reference_observations[event.event_id] == obs.observation_id
                        else f"report:{obs.observation_id}")
            steps.append((obs.reveal_at, match_id, event, obs))
    for minute, match_id, event, obs in sorted(steps, key=lambda item: item[0]):
        variant = variants.get(obs.observation_id) if obs else None
        report = variant.text if variant else obs.text if obs else None
        if policy == "structured":
            source_id = event.event_id
            eligible = event.kind not in {"machine_up", "worker_return", "defer"}
        else:
            source_id = obs.observation_id if obs else event.event_id
            eligible = obs.kind not in {"machine_up", "worker_return", "defer"} if obs else (
                event.kind not in {"machine_up", "worker_return", "defer"})
        yield ({
            "event_id": source_id, "match_id": match_id, "truth_event_id": event.event_id,
            "observation_id": obs.observation_id if obs else None,
            "trajectory_id": trajectory, "variant_id": variant.variant_id if variant else None,
            "clock_minute": minute, "effective_minute": event.at,
            "recovery_eligible": eligible, "report": report if policy != "structured" else None,
            "actionable": variant.actionable if variant and policy != "structured" else None,
            "adjudicated_missing_fields": list(variant.missing_fields) if variant and policy != "structured" else [],
            "scope": "authored", "operation_count": len(case.snapshot.operations),
        }, event, obs)


def _resources(case):
    skus = set(case.snapshot.initial_stock) | set(case.snapshot.capacities)
    skus.update(req.sku for op in case.snapshot.operations for req in op.requirements)
    return {"machines": case.snapshot.machines, "workers": case.snapshot.workers,
            "materials": sorted(skus)}


def _event_draft(event, instance):
    minute = event.start if event.start is not None else event.at
    return event_record(event.kind, event.resource_id or event.sku, minute, event.end,
                        event.quantity, instance=instance)


def _public_sources(obs, text, meta, resources):
    # Scope the evidence to the current report and its attached observation.
    # Only those inputs are visible at this step, even when another report
    # has the same reveal minute.
    typed = {"source_id": obs.observation_id}
    parsed = text_fields(text, resources)
    # A restoration attachment may be the interrupted interval, so its
    # closing minute is the effective event time.
    observation_time = (obs.end if obs.kind in {"machine_up", "worker_return"} and obs.end is not None
                        else obs.start)
    if observation_time is None and parsed is not None and parsed[2] is None:
        observation_time = obs.reveal_at
    if obs.kind != "defer":
        row = event_record(obs.kind, obs.resource_id or obs.sku, observation_time,
                           obs.end if observation_time is not None else None,
                           obs.quantity, instance="")
        typed.update((k, v) for k, v in row.items() if k in _DRAFT_FIELDS and v is not None)
    if parsed is None:
        return [typed]
    kind, resource, start, end, quantity = parsed
    text_row = event_record(kind, resource, start, end if start is not None else None,
                            quantity, instance="")
    return [typed, {"source_id": f"report:{meta['variant_id'] or obs.observation_id}",
                    **{k: v for k, v in text_row.items() if k in _DRAFT_FIELDS and v is not None}}]


def _failure(meta, exc):
    return {**meta, "outcome": "ADAPTER_FAILURE", "committed": False,
            "error": f"{type(exc).__name__}: {exc}"}


def _cleanup(rows, ids, *, event_id="clone-cleanup", trajectory_id="base"):
    try:
        _remove_instances(ids)
    except Exception as exc:
        rows.append({**_failure({}, exc), "outcome": "CLEANUP_FAILURE",
                     "event_id": event_id, "trajectory_id": trajectory_id, "recovery_eligible": False})


def _redact(text, instance):
    return text.replace(instance, "<instance>") if text else None


def _node_end(timing, node):
    return next((row["ended_at"] for row in timing if row["node"] == node), None)


def _productive_minutes(case, assignments, minute, until):
    """Count scheduled operation-minutes available on both physical resources."""
    truth = state_at(case, minute, truth_through=until)
    productive = 0
    for row in assignments:
        start, end = max(row.start, minute), min(row.end, until)
        windows = (list(truth.unavailable_machines.get(row.machine_id, ())) +
                   list(truth.unavailable_workers.get(row.worker_id, ())))
        points = {start, end}
        points.update(t for w in windows for t in (w.start, w.end) if start < t < end)
        ordered = sorted(points)
        if start < end:
            productive += sum(y - x for x, y in zip(ordered, ordered[1:])
                              if not any(w.start <= x < w.end for w in windows))
    return productive


def _use_finite_windows(state):
    """The replay uses authored finite windows instead of horizon-wide status bans."""
    from coe.db.models.downtime import MachineDowntimeWindow, WorkerAbsenceWindow
    from coe.db.models.fjsp import Machine
    from coe.db.models.provenance import Instance
    from coe.db.models.workers import Worker
    from coe.db.session import session_scope

    draft = state.disruption_record
    if draft.get("estimated_downtime"):
        field, model, window = "machine_id", Machine, MachineDowntimeWindow
        end, status = "downtime_until", "ACTIVE"
    elif draft.get("estimated_absence"):
        field, model, window = "worker_id", Worker, WorkerAbsenceWindow
        end, status = "absence_until", "AVAILABLE"
    else:
        return
    with session_scope() as session:
        iid = session.query(Instance.id).filter_by(name=state.instance_name).scalar()
        row = session.query(model).filter_by(instance_id=iid, name=draft[field]).one()
        has_open = session.query(window).filter_by(instance_id=iid, **{field: row.id, end: None}).first()
        if has_open is None:
            row.status = status


def _restore_resource(instance_name, record):
    from coe.db.models.downtime import MachineDowntimeWindow, WorkerAbsenceWindow
    from coe.db.models.fjsp import Machine
    from coe.db.models.provenance import Instance
    from coe.db.models.workers import Worker
    from coe.db.session import session_scope
    from coe.services.actions import restore_machine

    minute = record["occurred_at"]
    machine = record["kind"] == "MACHINE"
    resource = record["machine_id" if machine else "worker_id"]
    model, window = (Machine, MachineDowntimeWindow) if machine else (Worker, WorkerAbsenceWindow)
    ref, start, end = (("machine_id", "downtime_from", "downtime_until") if machine else
                       ("worker_id", "absence_from", "absence_until"))
    with session_scope() as session:
        iid = session.query(Instance.id).filter_by(name=instance_name).scalar()
        target = session.query(model).filter_by(instance_id=iid, name=resource).one()
        windows = session.query(window).filter_by(instance_id=iid, **{ref: target.id}).all()
        active = [w for w in windows if getattr(w, start) <= minute
                  and (getattr(w, end) is None or minute < getattr(w, end))]
        all_open = [w for w in windows if getattr(w, end) is None]
        if machine and all_open and all(w in active and getattr(w, start) < minute for w in all_open):
            restore_machine(session, instance_name, resource, at=minute)
        for w in active:
            if getattr(w, start) == minute:
                session.delete(w)
            else:
                setattr(w, end, minute)
        target.status = "ACTIVE" if machine else "AVAILABLE"
    return {"event_type": record["event_type"], "resource_id": resource,
            "effective_minute": minute, "windows_closed": len(active)}


def _apply_material(instance_name, record, inventory_losses):
    from coe.db.models.materials import Material, MaterialReceipt, MaterialTransaction
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope

    sku, quantity, minute = record["material_sku"], record["quantity"], record["occurred_at"]
    if type(quantity) is not int or quantity <= 0:
        raise ValueError("replay material events require positive integer quantities")
    if record["event_type"] == "MATERIAL_SHORTAGE":
        inventory_losses.append({"sku": sku, "quantity": -quantity, "available_at": minute})
    else:
        with session_scope() as session:
            iid = session.query(Instance.id).filter_by(name=instance_name).scalar()
            mat = session.query(Material).filter_by(instance_id=iid, sku=sku).one()
            session.add(MaterialReceipt(instance_id=iid, material_id=mat.id, quantity=quantity,
                                        available_at=minute, source="phase5-replay"))
            session.add(MaterialTransaction(instance_id=iid, material_id=mat.id, quantity=quantity,
                                            timestamp=minute, transaction_type="RESTOCK", source="simulate"))
    return {"event_type": record["event_type"], "sku": sku, "quantity": quantity,
            "effective_minute": minute}


def _validate_job_fields(case):
    jobs = {}
    for operation in case.snapshot.operations:
        fields = (operation.family, operation.release, operation.due, operation.weight)
        if jobs.setdefault(operation.job_id, fields) != fields:
            raise ValueError(
                f"{case.case_id}/{operation.job_id}: the persisted job requires a shared "
                "family, release, due date and weight across its operations")


def _materialize(case, name):
    from coe.db.models.fjsp import (Job, JobFamily, Machine, Operation,
        OperationMachineAlternative, SetupTime)
    from coe.db.models.materials import Material, OperationBom
    from coe.db.models.provenance import Instance
    from coe.db.models.schedule import ScheduleEntry, ScheduleVersion
    from coe.db.models.workers import (OperationMachineWorkerTime, Worker,
                                       WorkerAvailabilityWindow, WorkerRole)
    from coe.db.session import session_scope
    from coe.solver.committer import payload_hash

    with session_scope() as session:
        inst = Instance(name=name, source_name="phase5-authored-snapshot", source_version="phase5-v1")
        session.add(inst)
        session.flush()
        iid = inst.id
        machines = {n: Machine(instance_id=iid, name=n) for n in case.snapshot.machines}
        session.add_all(machines.values())
        roles = {"operator": WorkerRole(instance_id=iid, role_name="operator")}
        session.add_all(roles.values())
        session.flush()
        workers = {n: Worker(instance_id=iid, name=n, role_id=roles["operator"].id)
                   for n in case.snapshot.workers}
        session.add_all(workers.values())
        family_names = {op.family for op in case.snapshot.operations if op.family}
        family_names.update(case.snapshot.machine_initial_families.values())
        family_names.update(family for setup in case.snapshot.setups
                            for family in (setup.from_family, setup.to_family) if family)
        families = {n: JobFamily(instance_id=iid, name=n) for n in sorted(family_names)}
        session.add_all(families.values())
        session.flush()
        session.add_all(
            WorkerAvailabilityWindow(instance_id=iid, worker_id=worker.id,
                                     available_from=0, available_until=case.snapshot.horizon,
                                     source_pattern="phase5-authored")
            for worker in workers.values()
        )
        mats = {sku: Material(instance_id=iid, sku=sku,
                              initial_stock=case.snapshot.initial_stock.get(sku, 0),
                              reorder_point=None)
                for sku in sorted(set(case.snapshot.initial_stock) | set(case.snapshot.capacities) |
                                  {r.sku for op in case.snapshot.operations for r in op.requirements})}
        session.add_all(mats.values())
        session.flush()
        jobs = {}
        for op in case.snapshot.operations:
            jobs.setdefault(op.job_id, Job(instance_id=iid, name=op.job_id,
                job_family_id=families[op.family].id if op.family else None,
                release_time=op.release, deadline=op.due, priority=op.weight))
        session.add_all(jobs.values())
        session.flush()
        dbops = {}
        for op in case.snapshot.operations:
            dbop = Operation(instance_id=iid, job_id=jobs[op.job_id].id,
                             sequence_number=op.sequence + 1)
            session.add(dbop)
            session.flush()
            dbops[op.operation_id] = dbop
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
        payload = {"schedule_type": "BASELINE", "config": {
            "alpha": 1.0, "beta": 1.0, "time_limit_seconds": 60},
            "instance_id": name, "jobs": [], "machines": list(case.snapshot.machines),
            "machine_initial_families": dict(case.snapshot.machine_initial_families),
            "materials": [], "material_receipts": [], "failed_machines": [],
            "warnings": [], "setup_times": [], "parent_version_id": None}
        version = ScheduleVersion(instance_id=iid, version_number=1,
            schedule_type="BASELINE", solver_status="FEASIBLE", objective_value=0,
            makespan=max((a.end for a in assignments.values()), default=0), total_tardiness=0,
            alpha_weight=1, beta_weight=1, time_limit_seconds=60,
            solve_duration_seconds=0, payload_hash=payload_hash(payload), payload_json=payload)
        session.add(version)
        session.flush()
        for oid, a in assignments.items():
            op = dbops[oid]
            op.status = "SCHEDULED"
            session.add(ScheduleEntry(instance_id=iid, version_id=version.id,
                operation_id=op.id, machine_id=machines[a.machine_id].id,
                worker_id=workers[a.worker_id].id if a.worker_id else None,
                start_time=a.start, end_time=a.end, processing_time=a.processing_time,
                setup_time=a.setup_time, is_frozen=a.frozen or oid in frozen_operations,
                status="FROZEN" if a.frozen or oid in frozen_operations else "SCHEDULED"))
        session.flush()
        return iid


def _fork(source_name, clone_name, *, baseline_hash=None):
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope
    from coe.services.fork import fork_instance
    with session_scope() as session:
        source = session.query(Instance).filter_by(name=source_name).one()
        clone = fork_instance(session, source, new_name=clone_name)
        if baseline_hash is not None:
            from coe.db.models.schedule import ScheduleVersion

            version = session.query(ScheduleVersion).filter_by(
                instance_id=clone.id, rolled_back=False).order_by(
                ScheduleVersion.version_number.desc()).first()
            if version is None or version.payload_hash != baseline_hash:
                raise ValueError(f"{source_name} baseline changed during the benchmark")
        return clone.id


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


def _last_version(instance_name, *, active=False):
    from coe.db.models.provenance import Instance
    from coe.db.models.schedule import ScheduleVersion
    from coe.db.session import session_scope

    with session_scope() as session:
        query = (session.query(ScheduleVersion.id, ScheduleVersion.rolled_back)
                 .join(Instance, Instance.id == ScheduleVersion.instance_id)
                 .filter(Instance.name == instance_name))
        if active:
            query = query.filter(ScheduleVersion.rolled_back.is_(False))
        return tuple(query.order_by(ScheduleVersion.version_number.desc()).first())


def _version_data(instance_name, case, version_id):
    from sqlalchemy.orm import Session
    from coe.db.models.fjsp import Job, Machine, Operation
    from coe.db.models.provenance import Instance
    from coe.db.models.schedule import ScheduleEntry, ScheduleVersion
    from coe.db.models.workers import Worker
    from coe.db.session import make_engine
    from coe.research.cases import Assignment
    from coe.solver.identifier import parse_op_id

    with Session(make_engine()) as session:
        iid = session.query(Instance.id).filter_by(name=instance_name).scalar()
        version = session.query(ScheduleVersion).filter_by(instance_id=iid, id=version_id).one()
        rows = session.query(ScheduleEntry, Operation, Job, Machine, Worker).join(
            Operation, Operation.id == ScheduleEntry.operation_id).join(
            Job, Job.id == Operation.job_id).join(Machine, Machine.id == ScheduleEntry.machine_id).outerjoin(
            Worker, Worker.id == ScheduleEntry.worker_id).filter(
            ScheduleEntry.version_id == version.id).order_by(Job.name, Operation.sequence_number).all()
        blocked = {parse_op_id(row["operation_id"])
                   for row in version.payload_json.get("blocked_operations", [])}
        omissions = {op.operation_id for op in case.snapshot.operations
                     if (op.job_id, op.sequence + 1) in blocked}
        assignments = [Assignment(operation_id=f"{job.name}:{op.sequence_number - 1}",
            job_id=job.name, machine_id=machine.name,
            worker_id=worker.name if worker else None,
            start=entry.start_time, end=entry.end_time,
            processing_time=entry.processing_time,
            setup_start=entry.start_time-entry.setup_time,
            setup_end=entry.start_time, setup_time=entry.setup_time,
            frozen=entry.is_frozen) for entry, op, job, machine, worker in rows]
        return assignments, omissions


def _normalize_schedule(case, persisted, previous, minute):
    """Restore zero setup only for solver frozen echoes, which omit historic setup."""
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
        if row.frozen and unchanged and row.setup_time == 0 and old.setup_time:
            row = row.model_copy(update={"setup_start": old.setup_start,
                "setup_end": old.setup_end, "setup_time": old.setup_time})
        normalized.append(row.model_copy(update={"operation_id": operation_id}))
    return tuple(normalized)


def _run_record(run_id):
    from sqlalchemy.orm import Session
    from coe.db.models.recovery import RecoveryRun
    from coe.db.session import make_engine

    with Session(make_engine()) as session:
        run = session.get(RecoveryRun, run_id)
        return (run.node_timings_json or [],
                (run.finished_at - run.started_at).total_seconds(),
                run.disruption_record_json)
