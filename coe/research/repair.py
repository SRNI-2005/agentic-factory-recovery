"""Matched placement domains and exact CP-SAT controls for offline repair."""

from __future__ import annotations

import math
import time
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from types import MappingProxyType

from ortools.sat.python import cp_model

from coe.quantum.qubo import Polynomial, Qubo
from coe.quantum.schedule import Placement

from .audit import audit_schedule
from .cases import Assignment, Operation, ResourceState


@dataclass(frozen=True)
class RepairNeighborhood:
    state: ResourceState
    policy: str
    selected_operations: tuple[str, ...]
    frozen_assignments: tuple[Assignment, ...]
    placements: tuple[Placement, ...]
    index_to_assignment: tuple[Assignment, ...]
    actual_variables: int
    allowed_variables: int
    status: str = "READY"
    omitted_qubo_constraints: tuple[str, ...] = ("sequence_dependent_setups", "time_phased_materials")


@dataclass(frozen=True)
class RepairReference:
    status: str
    weighted_tardiness: int | None = None
    assignments: tuple[Assignment, ...] = ()
    seconds: float = 0.0
    rejected_candidates: int = 0
    operations_moved: int | None = None
    total_absolute_start_shift: int | None = None
    machine_reassignments: int | None = None
    preparation_seconds: float = 0.0
    solve_seconds: float = 0.0
    validation_seconds: float = 0.0


def _overlaps(start: int, end: int, windows) -> bool:
    return any(start < row.end and row.start < end for row in windows)


def _alternatives(op: Operation):
    for alt in op.alternatives:
        if alt.workers:
            for worker, duration in sorted(alt.workers.items()):
                yield alt.machine_id, worker, duration
        else:
            yield alt.machine_id, None, alt.processing_time


def _physically_frozen(op: Operation, row: Assignment, minute: int) -> bool:
    return op.frozen or row.frozen or row.setup_start < minute


def _fixed(state: ResourceState, selected: set[str]) -> dict[str, Assignment]:
    snapshot = state.snapshot
    incumbent = {row.operation_id: row for row in snapshot.assignments}
    fixed = {}
    for op in snapshot.operations:
        oid = op.operation_id
        row = incumbent.get(oid)
        if oid not in selected or op.frozen or (row and _physically_frozen(op, row, state.minute)):
            if row is None:
                raise ValueError(f"fixed operation lacks incumbent assignment: {oid}")
            fixed[oid] = row
    return fixed


def _valid_domain(state: ResourceState, op: Operation) -> tuple[Assignment, ...]:
    snapshot = state.snapshot
    result = []
    for machine, worker, duration in _alternatives(op):
        down = state.unavailable_machines.get(machine, ())
        absent = state.unavailable_workers.get(worker, ()) if worker is not None else ()
        for start in range(max(state.minute, op.release), snapshot.horizon - duration + 1):
            end = start + duration
            if _overlaps(start, end, down) or _overlaps(start, end, absent):
                continue
            result.append(Assignment(
                operation_id=op.operation_id, job_id=op.job_id, machine_id=machine,
                worker_id=worker, start=start, end=end, processing_time=duration,
                setup_start=start, setup_end=start, setup_time=0,
            ))
    return tuple(sorted(result, key=lambda row: (
        row.operation_id, row.machine_id, row.worker_id or "", row.start,
        row.end, row.processing_time,
    )))


def _selected_operations(state: ResourceState, policy: str) -> tuple[str, ...]:
    snapshot = state.snapshot
    ops = {op.operation_id: op for op in snapshot.operations}
    incumbent = {row.operation_id: row for row in snapshot.assignments}
    mandatory = set()
    outage_intervals = state.unavailable_machines
    for oid, row in incumbent.items():
        if not _physically_frozen(ops[oid], row, state.minute):
            if _overlaps(row.setup_start, row.end, outage_intervals.get(row.machine_id, ())):
                mandatory.add(oid)
    if policy == "direct_impact":
        return tuple(sorted(mandatory))
    if policy == "dependency_aware":
        selected = list(sorted(mandatory))
        seen = set(selected)
        cursor = 0
        while cursor < len(selected):
            oid = selected[cursor]
            cursor += 1
            op = ops[oid]
            successors = sorted(
                (other for other in snapshot.operations
                 if other.job_id == op.job_id and other.sequence > op.sequence
                 and other.operation_id in incumbent and other.operation_id not in seen
                 and not _physically_frozen(other, incumbent[other.operation_id], state.minute)),
                key=lambda row: (row.sequence, row.operation_id),
            )
            competitors = []
            anchor = incumbent.get(oid)
            if anchor:
                for machine, _, _ in _alternatives(op):
                    competitors.extend(
                        other for other in snapshot.operations
                        if other.operation_id in incumbent and other.operation_id not in seen
                        and incumbent[other.operation_id].machine_id == machine
                        and not _physically_frozen(other, incumbent[other.operation_id], state.minute)
                        and incumbent[other.operation_id].start < anchor.end
                        and anchor.start < incumbent[other.operation_id].end
                    )
            unique_competitors = {row.operation_id: row for row in competitors}
            for other in successors + sorted(unique_competitors.values(), key=lambda row: (
                incumbent[row.operation_id].start, row.operation_id,
            )):
                if other.operation_id not in seen:
                    seen.add(other.operation_id)
                    selected.append(other.operation_id)
        return tuple(selected)
    if policy == "full_recovery":
        return tuple(sorted(
            op.operation_id for op in snapshot.operations
            if op.operation_id in incumbent
            and not _physically_frozen(op, incumbent[op.operation_id], state.minute)
        ))
    raise ValueError("policy must be direct_impact, dependency_aware, or full_recovery")


def _prune_domains(domains, fixed, ops):
    by_machine = defaultdict(list)
    by_worker = defaultdict(list)
    by_job = defaultdict(list)
    for row in fixed:
        by_machine[row.machine_id].append(row)
        if row.worker_id is not None:
            by_worker[row.worker_id].append(row)
        by_job[row.job_id].append((ops[row.operation_id].sequence, row))

    pruned = {}
    for oid, rows in domains.items():
        op = ops[oid]
        job_rows = by_job[op.job_id]
        earliest = max((row.end for sequence, row in job_rows if sequence < op.sequence), default=0)
        latest = min((row.start for sequence, row in job_rows if sequence > op.sequence), default=math.inf)
        pruned[oid] = tuple(
            row for row in rows
            if row.start >= earliest and row.end <= latest
            and not any(
                row.start < other.end and min(other.setup_start, other.start) < row.end
                for other in by_machine[row.machine_id]
            )
            and not _overlaps(row.start, row.end, by_worker.get(row.worker_id, ()))
        )
    return pruned


def build_neighborhood(case: ResourceState, *, policy: str, ceiling: int) -> RepairNeighborhood:
    if type(ceiling) is not int or ceiling < 1:
        raise ValueError("ceiling must be a positive integer")
    ops = {op.operation_id: op for op in case.snapshot.operations}
    priority = _selected_operations(case, policy)
    admitted = set(
        _selected_operations(case, "direct_impact") if policy == "dependency_aware" else priority
    )
    raw_domains = {oid: _valid_domain(case, ops[oid]) for oid in sorted(admitted)}
    fixed = _fixed(case, admitted)
    domains = _prune_domains({oid: raw_domains[oid] for oid in admitted}, fixed.values(), ops)
    if policy == "dependency_aware" and sum(map(len, domains.values())) <= ceiling:
        for oid in priority:
            if oid in admitted:
                continue
            raw_domains[oid] = _valid_domain(case, ops[oid])
            proposed = admitted | {oid}
            proposed_fixed = _fixed(case, proposed)
            proposed_domains = _prune_domains(
                {item: raw_domains[item] for item in proposed}, proposed_fixed.values(), ops,
            )
            if proposed_domains[oid] and sum(map(len, proposed_domains.values())) <= ceiling:
                admitted, fixed, domains = proposed, proposed_fixed, proposed_domains

    chosen = tuple(sorted(admitted))
    assignments = tuple(row for oid in chosen for row in domains[oid])
    placements = tuple(Placement(row.operation_id, row.machine_id, row.start) for row in assignments)
    status = "READY"
    if any(not rows for rows in domains.values()):
        status = "INFEASIBLE"
    elif policy != "full_recovery" and len(assignments) > ceiling:
        status = "OVER_BUDGET"
    return RepairNeighborhood(case, policy, chosen, tuple(fixed.values()), placements,
                              assignments, len(assignments), ceiling, status)


def _complete_assignments(neighborhood: RepairNeighborhood, selected: tuple[Assignment, ...]):
    movable = {row.operation_id: row for row in selected}
    rows = {row.operation_id: row for row in neighborhood.frozen_assignments} | movable
    state = neighborhood.state
    snapshot = state.snapshot
    ops = {op.operation_id: op for op in snapshot.operations}
    setups = {(s.machine_id, s.from_family, s.to_family): s.duration for s in snapshot.setups}
    by_machine = {}
    for row in rows.values():
        by_machine.setdefault(row.machine_id, []).append(row)
    for machine, group in by_machine.items():
        group.sort(key=lambda row: (row.start, row.end, row.operation_id))
        family = snapshot.machine_initial_families.get(machine)
        for row in group:
            op = ops[row.operation_id]
            if _physically_frozen(op, row, state.minute):
                continue
            if row.operation_id in movable:
                duration = setups.get((machine, family, op.family), 0)
                setup_start = row.start - duration
                row = row.model_copy(update={
                    "setup_start": setup_start, "setup_end": row.start, "setup_time": duration,
                })
                rows[row.operation_id] = row
            family = op.family
    return tuple(rows[op.operation_id] for op in snapshot.operations if op.operation_id in rows)


def decode_candidate(neighborhood: RepairNeighborhood, bits: str) -> tuple[Assignment, ...]:
    if len(bits) != neighborhood.actual_variables or any(bit not in "01" for bit in bits):
        raise ValueError("candidate bitstring length or alphabet is invalid")
    by_op = {}
    for index, row in enumerate(neighborhood.index_to_assignment):
        if bits[index] == "1":
            by_op.setdefault(row.operation_id, []).append(row)
    if set(by_op) != set(neighborhood.selected_operations) or any(len(rows) != 1 for rows in by_op.values()):
        raise ValueError("candidate must select exactly one placement per released operation")
    return _complete_assignments(neighborhood, tuple(rows[0] for rows in by_op.values()))


def _final_operation_ids(operations):
    final = {}
    for op in operations:
        if op.job_id not in final or op.sequence > final[op.job_id].sequence:
            final[op.job_id] = op
    return {op.operation_id for op in final.values()}


def encode_qubo(neighborhood: RepairNeighborhood) -> Qubo:
    if neighborhood.status != "READY":
        raise ValueError(f"cannot encode neighborhood with status {neighborhood.status}")
    n = neighborhood.actual_variables
    if n > neighborhood.allowed_variables:
        raise ValueError("neighborhood exceeds variable ceiling")
    by_op = {}
    for i, row in enumerate(neighborhood.index_to_assignment):
        by_op.setdefault(row.operation_id, []).append(i)
    one = {(i, i): -1 for ids in by_op.values() for i in ids}
    for ids in by_op.values():
        for i, j in combinations(ids, 2):
            one[i, j] = 2
    objective = {}
    ops = {op.operation_id: op for op in neighborhood.state.snapshot.operations}
    final = _final_operation_ids(ops.values())
    for i, row in enumerate(neighborhood.index_to_assignment):
        op = ops[row.operation_id]
        if row.operation_id in final and op.due is not None:
            objective[i, i] = op.weight * max(0, row.end - op.due)
    conflicts = {}
    for i, a in enumerate(neighborhood.index_to_assignment):
        op_a = ops[a.operation_id]
        for j, b in enumerate(neighborhood.index_to_assignment[i + 1:], i + 1):
            op_b = ops[b.operation_id]
            conflict = (
                (a.operation_id == b.operation_id)
                or (a.machine_id == b.machine_id and a.start < b.end and b.start < a.end)
                or (a.worker_id is not None and a.worker_id == b.worker_id and a.start < b.end and b.start < a.end)
                or (op_a.job_id == op_b.job_id and (
                    (op_a.sequence < op_b.sequence and a.end > b.start)
                    or (op_b.sequence < op_a.sequence and b.end > a.start)
                ))
            )
            if conflict:
                conflicts[i, j] = 1
    fixed_objective = 0
    fixed_by_id = {row.operation_id: row for row in neighborhood.frozen_assignments}
    for oid in final:
        row = fixed_by_id.get(oid)
        op = ops[oid]
        if row is not None and op.due is not None:
            fixed_objective += op.weight * max(0, row.end - op.due)
    return Qubo(
        neighborhood.placements,
        Polynomial(MappingProxyType(objective), fixed_objective),
        Polynomial(MappingProxyType(one), len(by_op)),
        Polynomial(MappingProxyType(conflicts)),
    )


def _exact_model(neighborhood: RepairNeighborhood, deadline: float):
    if time.monotonic() >= deadline:
        return None

    model = cp_model.CpModel()
    operations = neighborhood.state.snapshot.operations
    ops = {op.operation_id: op for op in operations}
    final_ids = _final_operation_ids(operations)
    by_op = defaultdict(list)
    machines = defaultdict(list)
    workers = defaultdict(list)
    variables = []
    objective = []
    for i, row in enumerate(neighborhood.index_to_assignment):
        if time.monotonic() >= deadline:
            return None
        var = model.NewBoolVar(f"x_{i}")
        variables.append(var)
        by_op[row.operation_id].append((var, row))
        interval = model.NewOptionalFixedSizeIntervalVar(row.start, row.processing_time, var, f"slot_{i}")
        machines[row.machine_id].append(interval)
        if row.worker_id is not None:
            workers[row.worker_id].append(interval)
        op = ops[row.operation_id]
        if row.operation_id in final_ids and op.due is not None:
            objective.append(op.weight * max(0, row.end - op.due) * var)

    # The shared domain has already removed conflicts with fixed assignments.
    # Optional intervals enforce overlap without comparing all placement pairs.
    for group in (*machines.values(), *workers.values()):
        if time.monotonic() >= deadline:
            return None
        model.AddNoOverlap(group)

    by_job = defaultdict(list)
    starts = {}
    ends = {}
    for oid, choices in by_op.items():
        if time.monotonic() >= deadline:
            return None
        model.AddExactlyOne(var for var, _ in choices)
        op = ops[oid]
        starts[oid] = sum(row.start * var for var, row in choices)
        ends[oid] = sum(row.end * var for var, row in choices)
        by_job[op.job_id].append(op)
    for group in by_job.values():
        group.sort(key=lambda op: op.sequence)
        for before, after in zip(group, group[1:]):
            if time.monotonic() >= deadline:
                return None
            model.Add(ends[before.operation_id] <= starts[after.operation_id])

    if time.monotonic() >= deadline:
        return None
    model.Minimize(sum(objective))
    return model, variables


def solve_exact(neighborhood: RepairNeighborhood, *, seconds: float) -> RepairReference:
    """Run model construction, search, and full validation under one deadline.

    Neighborhood preparation is measured by the caller that builds it.
    """
    if not math.isfinite(seconds):
        raise ValueError("solve budget must be finite")
    if neighborhood.status != "READY":
        return RepairReference(neighborhood.status)
    start_time = time.monotonic()
    deadline = start_time + max(0.0, seconds)
    problem = _exact_model(neighborhood, deadline)
    preparation = time.monotonic() - start_time
    solve_time = validation = 0.0
    rejected = 0

    def result(status, **details):
        return RepairReference(
            status, seconds=time.monotonic() - start_time, rejected_candidates=rejected,
            preparation_seconds=preparation, solve_seconds=solve_time, validation_seconds=validation,
            **details,
        )

    if problem is None:
        return result("UNKNOWN")
    model, variables = problem
    while time.monotonic() < deadline:
        phase_start = time.monotonic()
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        solver.parameters.max_time_in_seconds = remaining
        status = solver.Solve(model)
        phase_end = time.monotonic()
        solve_time += phase_end - phase_start
        if phase_end >= deadline:
            break
        if status == cp_model.INFEASIBLE:
            return result("INFEASIBLE")
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break

        phase_start = phase_end
        chosen = [i for i, var in enumerate(variables) if solver.BooleanValue(var)]
        selected = tuple(neighborhood.index_to_assignment[i] for i in chosen)
        complete = _complete_assignments(neighborhood, selected)
        audit = audit_schedule(neighborhood.state, complete)
        if audit.valid:
            # Only released assignments can contribute drift, and each has an incumbent.
            incumbent = {row.operation_id: row for row in neighborhood.state.snapshot.assignments}
            start_shift = sum(abs(row.start - incumbent[row.operation_id].start) for row in selected)
            machines_changed = sum(row.machine_id != incumbent[row.operation_id].machine_id for row in selected)
            phase_end = time.monotonic()
            validation += phase_end - phase_start
            if phase_end >= deadline:
                break
            return result(
                "OPTIMAL" if status == cp_model.OPTIMAL else "FEASIBLE",
                weighted_tardiness=audit.weighted_tardiness, assignments=complete,
                operations_moved=audit.operations_moved, total_absolute_start_shift=start_shift,
                machine_reassignments=machines_changed,
            )

        rejected += 1
        phase_end = time.monotonic()
        validation += phase_end - phase_start
        if phase_end >= deadline:
            break
        # Each operation chooses exactly one placement, so excluding these
        # choices excludes only the rejected vector, including the empty one.
        model.AddBoolOr(variables[i].Not() for i in chosen)
        preparation += time.monotonic() - phase_end
    return result("UNKNOWN")
