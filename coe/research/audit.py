"""Independent full-schedule checker; imports no solver or agent modules."""
from __future__ import annotations
from collections import defaultdict
from pydantic import BaseModel, ConfigDict
from .cases import Assignment, ReplayCase, ResourceState, state_at

class Violation(BaseModel):
    model_config = ConfigDict(frozen=True)
    code: str
    operation_id: str | None = None
    resource_id: str | None = None
    detail: str = ""

class AuditResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    valid: bool
    violations: tuple[Violation, ...]
    weighted_tardiness: int
    deferred_operations: tuple[str, ...]
    operations_moved: int
    material_balances: dict[str, int]

def audit_schedule(state: ResourceState, assignments: tuple[Assignment, ...] | list[Assignment], case: ReplayCase | None = None) -> AuditResult:
    """Validate a whole candidate against adjudicated truth, never policy data."""
    if case is None:
        raise ValueError("case truth is required for independent audit")
    violations = []
    ops = {o.operation_id: o for o in case.snapshot.operations}
    incumbent = {a.operation_id: a for a in case.snapshot.assignments}
    rows = {}
    def add(code, op=None, resource=None, detail=""):
        violations.append(Violation(code=code, operation_id=op, resource_id=resource, detail=detail))
    for a in assignments:
        if a.operation_id in rows:
            add("DUPLICATE", a.operation_id)
            continue
        rows[a.operation_id] = a
    for oid in sorted(set(ops) - set(rows)): add("MISSING", oid)
    for oid in sorted(set(rows) - set(ops)): add("UNKNOWN_OPERATION", oid)
    machine_blocks = defaultdict(list); worker_blocks = defaultdict(list)
    for a in assignments:
        op = ops.get(a.operation_id)
        if op is None: continue
        if a.job_id != op.job_id: add("JOB_MISMATCH", a.operation_id)
        if a.end != a.start + a.processing_time: add("DURATION", a.operation_id)
        if a.start < op.release or a.end > case.snapshot.horizon: add("TIME_BOUNDS", a.operation_id)
        alt = next((x for x in op.alternatives if x.machine_id == a.machine_id), None)
        if alt is None: add("INELIGIBLE_MACHINE", a.operation_id, a.machine_id)
        elif alt.workers:
            if a.worker_id not in alt.workers: add("INELIGIBLE_WORKER", a.operation_id, a.worker_id)
            elif alt.workers[a.worker_id] != a.processing_time: add("DURATION", a.operation_id)
        elif a.worker_id is not None or alt.processing_time != a.processing_time: add("DURATION", a.operation_id)
        if a.machine_id not in case.snapshot.machines: add("UNKNOWN_MACHINE", a.operation_id, a.machine_id)
        if a.worker_id and a.worker_id not in case.snapshot.workers: add("UNKNOWN_WORKER", a.operation_id, a.worker_id)
        original = incumbent.get(a.operation_id)
        is_frozen = bool(op.frozen or (original and original.frozen) or a.frozen)
        if is_frozen and (original is None or (a.machine_id, a.worker_id, a.start, a.end) != (original.machine_id, original.worker_id, original.start, original.end)):
            add("FROZEN_DRIFT", a.operation_id)
        # Every assignment occupies resources, including immutable history.
        machine_blocks[a.machine_id].append((a.start, a.end, a.operation_id))
        if a.worker_id: worker_blocks[a.worker_id].append((a.start, a.end, a.operation_id))
        # Full interval is checked against every adjudicated event window, even
        # when a disruption begins after the operation's start.
        for event in case.events:
            if event.kind in {"machine_down", "worker_absent"} and event.resource_id and event.start is not None and event.end is not None:
                target = (event.kind == "machine_down" and event.resource_id == a.machine_id) or (event.kind == "worker_absent" and event.resource_id == a.worker_id)
                if target and a.start < event.end and event.start < a.end:
                    add("MACHINE_UNAVAILABLE" if event.kind == "machine_down" else "WORKER_UNAVAILABLE", a.operation_id, event.resource_id)
            if event.kind in {"machine_up", "worker_return"} and event.resource_id and event.at:
                # Explicit event interval end is authoritative; restore/return
                # clips open windows and is separately represented in corpus.
                pass
        if a.setup_end != a.start or a.setup_end - a.setup_start != a.setup_time or a.setup_start < 0:
            add("SETUP_INTERVAL", a.operation_id, a.machine_id)
        machine_blocks[a.machine_id].append((a.setup_start, a.setup_end, a.operation_id + "#setup")) if a.setup_time else None
    # Include every incumbent block, including frozen/historic assignments,
    # when testing occupancy of the candidate schedule.
    for mid, group in machine_blocks.items():
        group.sort()
        for left, right in zip(group, group[1:]):
            if right[0] < left[1]: add("MACHINE_OVERLAP", right[2], mid)
    for wid, group in worker_blocks.items():
        group.sort()
        for left, right in zip(group, group[1:]):
            if right[0] < left[1]: add("WORKER_OVERLAP", right[2], wid)
    by_job = defaultdict(list)
    for op in ops.values(): by_job[op.job_id].append(op)
    job_ends = {}
    for job, job_ops in by_job.items():
        ordered = sorted(job_ops, key=lambda o: o.sequence)
        previous = None
        for op in ordered:
            a = rows.get(op.operation_id)
            if a is None: continue
            if previous and a.start < previous.end: add("PRECEDENCE", op.operation_id)
            previous = a
        if ordered and ordered[-1].operation_id in rows:
            job_ends[job] = rows[ordered[-1].operation_id].end
    # Setup is sequence-dependent on the previous operation on each machine.
    by_machine = defaultdict(list)
    for a in assignments:
        if a.operation_id in ops: by_machine[a.machine_id].append(a)
    for mid, group in by_machine.items():
        group.sort(key=lambda a: (a.start, a.end, a.operation_id))
        previous_family = None
        for a in group:
            family = ops[a.operation_id].family
            duration = 0
            if previous_family is not None:
                duration = next((s.duration for s in case.snapshot.setups if s.machine_id == mid and s.from_family == previous_family and s.to_family == family), 0)
            if a.setup_time != duration: add("SETUP_DURATION", a.operation_id, mid)
            if a.setup_time and a.setup_start < a.start:
                for e in case.events:
                    if e.kind == "machine_down" and e.resource_id == mid and e.start is not None and e.end is not None and a.setup_start < e.end and e.start < a.start:
                        add("SETUP_UNAVAILABLE", a.operation_id, mid)
            previous_family = family
    # Reservoir events at equal timestamps are netted before balance checks.
    deltas = defaultdict(int); balances = dict(case.snapshot.initial_stock)
    for event in case.events:
        if event.kind == "receipt" and event.sku and event.quantity is not None:
            deltas[(event.at, event.sku)] += event.quantity
    for a in assignments:
        op = ops.get(a.operation_id)
        if op and not (op.frozen or a.frozen):
            for req in op.requirements: deltas[(a.start, req.sku)] -= req.quantity
    for (minute, sku), delta in sorted(deltas.items()):
        balances[sku] = balances.get(sku, 0) + delta
        if balances[sku] < 0: add("MATERIAL_SHORTFALL", resource=sku, detail=f"at {minute}: {balances[sku]}")
        if sku in case.snapshot.capacities and balances[sku] > case.snapshot.capacities[sku]: add("MATERIAL_CAPACITY", resource=sku, detail=f"at {minute}")
    tardiness = sum(max(0, job_ends[job] - final.due) * final.weight for job, job_ops in by_job.items() if (final := max(job_ops, key=lambda o: o.sequence)).due is not None and job in job_ends)
    deferred = tuple(sorted(o.operation_id for o in ops.values() if o.deferred))
    moved = sum(1 for oid, a in rows.items() if oid in incumbent and (a.machine_id, a.worker_id, a.start, a.end) != (incumbent[oid].machine_id, incumbent[oid].worker_id, incumbent[oid].start, incumbent[oid].end))
    return AuditResult(valid=not violations, violations=tuple(violations), weighted_tardiness=tardiness, deferred_operations=deferred, operations_moved=moved, material_balances=balances)
