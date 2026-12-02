"""Independent full-schedule checker using adjudicated replay state."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from .cases import Assignment, ResourceState, Window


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
    missing_operations: tuple[str, ...]
    committed_omissions: tuple[str, ...]
    operations_moved: int
    material_balances: dict[str, int]


def _placement(row: Assignment) -> tuple:
    return (row.machine_id, row.worker_id, row.start, row.end)


def _occupied(row: Assignment) -> tuple:
    return (*_placement(row), row.setup_start, row.setup_end, row.setup_time)


def _overlaps(start: int, end: int, windows: tuple[Window, ...]) -> bool:
    return any(start < window.end and window.start < end for window in windows)


def audit_schedule(state: ResourceState, assignments: Sequence[Assignment]) -> AuditResult:
    """Check actual whole-schedule assignments at the state's commitment minute."""
    snapshot = state.snapshot
    operations = {op.operation_id: op for op in snapshot.operations}
    incumbent = {row.operation_id: row for row in snapshot.assignments}
    violations = []

    def add(code, operation_id=None, resource_id=None, detail=""):
        violations.append(Violation(
            code=code, operation_id=operation_id, resource_id=resource_id, detail=detail,
        ))

    rows = {}
    for row in assignments:
        if row.operation_id not in operations:
            add("UNKNOWN_OPERATION", row.operation_id)
        elif row.operation_id in rows:
            add("DUPLICATE", row.operation_id)
        else:
            rows[row.operation_id] = row

    documented = state.committed_omissions or frozenset()
    committed_omissions = documented - rows.keys()
    for oid in sorted(documented & rows.keys()):
        add("COMMITTED_OMISSION_ASSIGNED", oid)

    fixed = {
        oid: original for oid, original in incumbent.items()
        if original.frozen or operations[oid].frozen or original.setup_start < state.minute
    }
    for oid, original in fixed.items():
        row = rows.get(oid)
        if row is None:
            add("FROZEN_MISSING", oid)
        elif (
            _occupied(row) != _occupied(original)
            or row.job_id != original.job_id
            or row.processing_time != original.processing_time
        ):
            add("FROZEN_DRIFT", oid)
    # Started work still occupies resources and consumes material if a bad
    # candidate omits or changes it.
    physical = {**rows, **fixed}
    by_job = defaultdict(list)
    for op in snapshot.operations:
        by_job[op.job_id].append(op)

    missing = []
    deferred = []
    tardiness = 0
    for job_ops in by_job.values():
        job_ops.sort(key=lambda op: op.sequence)
        last_present = max(
            (op.sequence for op in job_ops if op.operation_id in physical), default=-1,
        )
        can_defer = False
        previous = None
        for op in job_ops:
            oid = op.operation_id
            can_defer |= oid in state.deferred_starts
            row = physical.get(oid)
            if oid not in rows:
                authorized_suffix = can_defer and op.sequence > last_present and oid not in fixed
                if authorized_suffix and (state.committed_omissions is None or oid in committed_omissions):
                    deferred.append(oid)
                elif oid in committed_omissions:
                    add("UNSUPPORTED_COMMITTED_OMISSION", oid)
                else:
                    missing.append(oid)
                    if oid not in fixed:
                        add("MISSING", oid)
            if row is not None:
                if previous is not None and row.start < previous.end:
                    add("PRECEDENCE", oid)
                previous = row
        final = job_ops[-1]
        if final.due is not None and final.operation_id in physical:
            tardiness += max(0, physical[final.operation_id].end - final.due) * final.weight

    by_machine = defaultdict(list)
    by_worker = defaultdict(list)
    for oid, row in physical.items():
        op = operations[oid]
        machine, worker = row.machine_id, row.worker_id
        if row.job_id != op.job_id:
            add("JOB_MISMATCH", oid)
        if row.end != row.start + row.processing_time:
            add("DURATION", oid)
        if row.start < op.release or row.end > snapshot.horizon:
            add("TIME_BOUNDS", oid)
        if oid not in fixed and row.setup_start < state.minute:
            add("BEFORE_COMMIT", oid)

        alternative = next((alt for alt in op.alternatives if alt.machine_id == machine), None)
        if machine not in snapshot.machines:
            add("UNKNOWN_MACHINE", oid, machine)
        elif alternative is None:
            add("INELIGIBLE_MACHINE", oid, machine)
        elif (alternative.workers and worker not in alternative.workers) or (not alternative.workers and worker is not None):
            add("INELIGIBLE_WORKER", oid, worker)
        elif row.processing_time != (
            alternative.workers[worker] if alternative.workers else alternative.processing_time
        ):
            add("DURATION", oid)
        if worker is not None and worker not in snapshot.workers:
            add("UNKNOWN_WORKER", oid, worker)

        if row.setup_end != row.start or row.setup_end - row.setup_start != row.setup_time:
            add("SETUP_INTERVAL", oid, machine)
        down = state.unavailable_machines.get(machine, ())
        if _overlaps(row.start, row.end, down):
            add("MACHINE_UNAVAILABLE", oid, machine)
        if row.setup_start < row.setup_end and _overlaps(row.setup_start, row.setup_end, down):
            add("SETUP_UNAVAILABLE", oid, machine)
        if worker is not None:
            by_worker[worker].append(row)
            if _overlaps(row.start, row.end, state.unavailable_workers.get(worker, ())):
                add("WORKER_UNAVAILABLE", oid, worker)
        by_machine[machine].append(row)

    setup_durations = {
        (setup.machine_id, setup.from_family, setup.to_family): setup.duration
        for setup in snapshot.setups
    }
    for machine, group in by_machine.items():
        group.sort(key=lambda row: (row.start, row.end, row.operation_id))
        last_end = 0
        # Phase 2's setup circuit starts with the explicitly saved seed and
        # links the pending operations. Historic setup is a persisted fact.
        family = snapshot.machine_initial_families.get(machine)
        for row in group:
            oid = row.operation_id
            if min(row.setup_start, row.start) < last_end:
                add("MACHINE_OVERLAP", oid, machine)
            last_end = max(last_end, row.end)
            if oid not in fixed:
                next_family = operations[oid].family
                duration = setup_durations.get((machine, family, next_family), 0)
                if row.setup_time != duration:
                    add("SETUP_DURATION", oid, machine)
                family = next_family
    for worker, group in by_worker.items():
        group.sort(key=lambda row: (row.start, row.end, row.operation_id))
        last_end = 0
        for row in group:
            if row.start < last_end:
                add("WORKER_OVERLAP", row.operation_id, worker)
            last_end = max(last_end, row.end)

    balances = dict(snapshot.initial_stock)
    deltas = defaultdict(int)
    for sku in snapshot.capacities:
        deltas[(0, sku)] = 0
    for event in state.material_events:
        # Adjudicated shortage quantity is actual lost stock, not unmet demand.
        delta = event.quantity if event.kind == "receipt" else -event.quantity
        deltas[(event.at, event.sku)] += delta
    for oid, row in physical.items():
        for req in operations[oid].requirements:
            deltas[(row.start, req.sku)] -= req.quantity
    for (minute, sku), delta in sorted(deltas.items()):
        balances[sku] = balances.get(sku, 0) + delta
        if balances[sku] < 0:
            add("MATERIAL_SHORTFALL", resource_id=sku, detail=f"at {minute}: {balances[sku]}")
        if sku in snapshot.capacities and balances[sku] > snapshot.capacities[sku]:
            add("MATERIAL_CAPACITY", resource_id=sku, detail=f"at {minute}: {balances[sku]}")

    moved = sum(
        _placement(row) != _placement(incumbent[oid])
        for oid, row in rows.items() if oid in incumbent
    )
    return AuditResult(
        valid=not violations,
        violations=tuple(violations),
        weighted_tardiness=tardiness,
        deferred_operations=tuple(sorted(deferred)),
        missing_operations=tuple(sorted(missing)),
        committed_omissions=tuple(sorted(committed_omissions)),
        operations_moved=moved,
        material_balances=balances,
    )
