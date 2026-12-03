"""Matched placement domains and exact CP-SAT controls for offline repair."""

from __future__ import annotations

import math
import time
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


def _overlaps(start: int, end: int, windows) -> bool:
    return any(start < row.end and row.start < end for row in windows)


def _alternatives(op: Operation):
    for alt in op.alternatives:
        if alt.workers:
            for worker, duration in sorted(alt.workers.items()):
                yield alt.machine_id, worker, duration
        else:
            yield alt.machine_id, None, alt.processing_time


def _fixed(state: ResourceState, selected: set[str]) -> dict[str, Assignment]:
    snapshot = state.snapshot
    incumbent = {row.operation_id: row for row in snapshot.assignments}
    operations = {op.operation_id: op for op in snapshot.operations}
    fixed = {}
    for op in snapshot.operations:
        oid = op.operation_id
        row = incumbent.get(oid)
        if oid not in selected or op.frozen or (row and (row.frozen or row.setup_start < state.minute)):
            if row is None:
                raise ValueError(f"fixed operation lacks incumbent assignment: {oid}")
            fixed[oid] = row
    if set(incumbent) - operations.keys():
        raise ValueError("incumbent contains unknown operation")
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
        if oid in ops and not (ops[oid].frozen or row.frozen or row.setup_start < state.minute):
            if _overlaps(row.start, row.end, outage_intervals.get(row.machine_id, ())):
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
                 and not (other.frozen or incumbent[other.operation_id].frozen
                          or incumbent[other.operation_id].setup_start < state.minute)),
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
                        and not (other.frozen or incumbent[other.operation_id].frozen
                                 or incumbent[other.operation_id].setup_start < state.minute)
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
            if op.operation_id in incumbent and not (
                op.frozen or incumbent[op.operation_id].frozen
                or incumbent[op.operation_id].setup_start < state.minute
            )
        ))
    raise ValueError("policy must be direct_impact, dependency_aware, or full_recovery")


def build_neighborhood(case: ResourceState, *, policy: str, ceiling: int) -> RepairNeighborhood:
    if type(ceiling) is not int or ceiling < 1:
        raise ValueError("ceiling must be a positive integer")
    snapshot = case.snapshot
    ops = {op.operation_id: op for op in snapshot.operations}
    selected = list(_selected_operations(case, policy))
    domains = {oid: _valid_domain(case, ops[oid]) for oid in selected}
    mandatory = set(_selected_operations(case, "direct_impact"))
    if any(not domains[oid] for oid in mandatory):
        return RepairNeighborhood(case, policy, tuple(sorted(mandatory)), (), (), (),
                                  sum(len(domains[oid]) for oid in mandatory), ceiling, "INFEASIBLE_DOMAIN")
    def count(ids):
        return sum(len(domains[oid]) for oid in ids)
    if count(mandatory) > ceiling and policy != "full_recovery":
        return RepairNeighborhood(case, policy, tuple(sorted(mandatory)), (), (), (),
                                  count(mandatory), ceiling, "OVER_BUDGET")
    admitted = set(mandatory)
    if policy == "full_recovery":
        admitted.update(selected)
    else:
        for oid in selected:
            if oid not in admitted and domains[oid] and count(admitted | {oid}) <= ceiling:
                admitted.add(oid)
    # A mandatory outage operation with no incumbent is not silently omitted.
    fixed = _fixed(case, admitted)
    chosen = tuple(sorted(admitted))
    assignments = tuple(row for oid in chosen for row in domains[oid])
    placements = tuple(Placement(row.operation_id, row.machine_id, row.start) for row in assignments)
    return RepairNeighborhood(case, policy, chosen, tuple(fixed.values()), placements,
                              assignments, len(assignments), ceiling)


def _complete_assignments(neighborhood: RepairNeighborhood, selected: tuple[Assignment, ...]):
    rows = {row.operation_id: row for row in neighborhood.frozen_assignments}
    rows.update({row.operation_id: row for row in selected})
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
            if row.operation_id in {item.operation_id for item in selected}:
                duration = setups.get((machine, family, ops[row.operation_id].family), 0)
                setup_start = row.start - duration
                row = row.model_copy(update={
                    "setup_start": setup_start, "setup_end": row.start, "setup_time": duration,
                })
                rows[row.operation_id] = row
            family = ops[row.operation_id].family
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


def encode_qubo(neighborhood: RepairNeighborhood) -> Qubo:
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
    final = {max((op for op in neighborhood.state.snapshot.operations if op.job_id == job),
                 key=lambda op: op.sequence).operation_id: True
             for job in {op.job_id for op in neighborhood.state.snapshot.operations}}
    for i, row in enumerate(neighborhood.index_to_assignment):
        op = ops[row.operation_id]
        if row.operation_id in final and op.due is not None:
            objective[i, i] = op.weight * max(0, row.end - op.due)
    conflicts = {}
    fixed = neighborhood.frozen_assignments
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
        for row in fixed:
            if (a.machine_id == row.machine_id and a.start < row.end and row.start < a.end
                    or a.worker_id is not None and a.worker_id == row.worker_id
                    and a.start < row.end and row.start < a.end):
                # A unary infeasibility is represented by pairing the variable with itself.
                conflicts[i, i] = conflicts.get((i, i), 0) + 1
            if op_a.job_id == row.job_id:
                fixed_op = ops[row.operation_id]
                if ((op_a.sequence < fixed_op.sequence and a.end > row.start)
                        or (fixed_op.sequence < op_a.sequence and row.end > a.start)):
                    conflicts[i, i] = conflicts.get((i, i), 0) + 1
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


def solve_exact(neighborhood: RepairNeighborhood, *, seconds: float) -> RepairReference:
    if not math.isfinite(seconds):
        raise ValueError("solve budget must be finite")
    start_time = time.monotonic()
    deadline = start_time + max(0.0, seconds)
    if neighborhood.status == "OVER_BUDGET":
        return RepairReference("OVER_BUDGET", seconds=0.0)
    if neighborhood.status != "READY":
        return RepairReference(neighborhood.status, seconds=0.0)
    model = cp_model.CpModel()
    by_op = {}
    vars_by_index = []
    ops = {op.operation_id: op for op in neighborhood.state.snapshot.operations}
    for i, row in enumerate(neighborhood.index_to_assignment):
        var = model.NewBoolVar(f"x_{i}")
        vars_by_index.append(var)
        by_op.setdefault(row.operation_id, []).append(var)
    for oid, vars_ in by_op.items():
        model.AddExactlyOne(vars_)
    fixed = neighborhood.frozen_assignments
    for i, a in enumerate(neighborhood.index_to_assignment):
        op_a = ops[a.operation_id]
        for j in range(i + 1, len(neighborhood.index_to_assignment)):
            b = neighborhood.index_to_assignment[j]
            op_b = ops[b.operation_id]
            conflict = (
                a.operation_id == b.operation_id
                or (a.machine_id == b.machine_id and a.start < b.end and b.start < a.end)
                or (a.worker_id is not None and a.worker_id == b.worker_id and a.start < b.end and b.start < a.end)
                or (op_a.job_id == op_b.job_id and (
                    (op_a.sequence < op_b.sequence and a.end > b.start)
                    or (op_b.sequence < op_a.sequence and b.end > a.start)
                ))
            )
            if conflict:
                model.Add(vars_by_index[i] + vars_by_index[j] <= 1)
        for row in fixed:
            conflict = (
                (a.machine_id == row.machine_id and a.start < row.end and row.start < a.end)
                or (a.worker_id is not None and a.worker_id == row.worker_id and a.start < row.end and row.start < a.end)
            )
            if op_a.job_id == row.job_id:
                fixed_op = ops[row.operation_id]
                conflict |= ((op_a.sequence < fixed_op.sequence and a.end > row.start)
                             or (fixed_op.sequence < op_a.sequence and row.end > a.start))
            if conflict:
                model.Add(vars_by_index[i] == 0)
    final_ids = {
        max((op for op in ops.values() if op.job_id == job), key=lambda op: op.sequence).operation_id
        for job in {op.job_id for op in ops.values()}
    }
    terms = []
    for i, row in enumerate(neighborhood.index_to_assignment):
        op = ops[row.operation_id]
        if row.operation_id in final_ids and op.due is not None:
            terms.append(op.weight * max(0, row.end - op.due) * vars_by_index[i])
    model.Minimize(sum(terms))
    rejected = 0
    while time.monotonic() < deadline:
        solver = cp_model.CpSolver()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return RepairReference("UNKNOWN", seconds=time.monotonic() - start_time,
                                   rejected_candidates=rejected)
        solver.parameters.max_time_in_seconds = remaining
        solver.parameters.num_search_workers = 1
        status = solver.Solve(model)
        elapsed = time.monotonic() - start_time
        if time.monotonic() >= deadline:
            return RepairReference("UNKNOWN", seconds=elapsed, rejected_candidates=rejected)
        if status == cp_model.INFEASIBLE:
            return RepairReference("INFEASIBLE", seconds=elapsed, rejected_candidates=rejected)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return RepairReference("UNKNOWN", seconds=elapsed, rejected_candidates=rejected)
        selected = tuple(neighborhood.index_to_assignment[i] for i, var in enumerate(vars_by_index)
                         if solver.BooleanValue(var))
        complete = _complete_assignments(neighborhood, selected)
        audit = audit_schedule(neighborhood.state, complete)
        if time.monotonic() >= deadline:
            return RepairReference("UNKNOWN", seconds=time.monotonic() - start_time,
                                   rejected_candidates=rejected)
        if audit.valid:
            return RepairReference(
                "OPTIMAL" if status == cp_model.OPTIMAL else "FEASIBLE",
                audit.weighted_tardiness, complete, elapsed, rejected,
            )
        # A no-good for the exact rejected placement vector preserves exactness;
        # each re-solve consumes the same total wall-clock budget.
        model.Add(sum(var for i, var in enumerate(vars_by_index) if solver.BooleanValue(var))
                  <= len(selected) - 1)
        rejected += 1
    return RepairReference("UNKNOWN", seconds=time.monotonic() - start_time, rejected_candidates=rejected)
