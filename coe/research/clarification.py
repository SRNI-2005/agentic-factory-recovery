"""CP-SAT feasibility and exact reply-time scan for common clarification prefixes."""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass

from ortools.sat.python import cp_model
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .audit import audit_schedule
from .cases import Assignment, Operation, ResourceState, Snapshot, Window


class ClarificationCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    snapshot: Snapshot
    event_time: StrictInt = Field(ge=0)
    reply_min: StrictInt = Field(ge=0)
    reply_max: StrictInt = Field(ge=0)
    horizon: StrictInt = Field(gt=0)
    max_weighted_tardiness: StrictInt = Field(ge=0)
    min_productive_minutes: StrictInt | None = Field(default=None, ge=0)
    hypotheses: tuple[str, ...]
    unavailable_machines: Mapping[str, Mapping[str, tuple[tuple[StrictInt, StrictInt], ...]]]

    @model_validator(mode="before")
    @classmethod
    def arrays_to_tuples(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            value["hypotheses"] = tuple(value.get("hypotheses", ()))
            value["unavailable_machines"] = {
                h: {m: tuple(tuple(w) for w in windows) for m, windows in rows.items()}
                for h, rows in value.get("unavailable_machines", {}).items()
            }
        return value

    @model_validator(mode="after")
    def valid_refs(self):
        if (self.horizon != self.snapshot.horizon
                or not self.event_time <= self.reply_min <= self.reply_max <= self.horizon):
            raise ValueError("invalid horizon or inclusive reply range")
        if not self.hypotheses or len(set(self.hypotheses)) != len(self.hypotheses):
            raise ValueError("hypotheses must be nonempty and unique")
        if set(self.unavailable_machines) != set(self.hypotheses):
            raise ValueError("each hypothesis must have machine windows")
        return self


class PrefixProof(BaseModel):
    model_config = ConfigDict(frozen=True)
    status: str
    common_assignments: tuple[Assignment, ...] = ()
    continuations: dict[str, tuple[Assignment, ...]] = Field(default_factory=dict)
    tardiness: dict[str, int] = Field(default_factory=dict)
    validation: dict[str, str] = Field(default_factory=dict)


class DeadlineResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    status: str
    minute: int | None = None
    proof: PrefixProof | None = None


@dataclass
class _Slot:
    setup_start: cp_model.IntVar
    start: cp_model.IntVar
    end: cp_model.IntVar
    choices: dict[tuple[str, str | None], cp_model.IntVar]


def _alternatives(op):
    for alt in op.alternatives:
        for worker, duration in (alt.workers or {None: alt.processing_time}).items():
            yield (alt.machine_id, worker), duration


def _fixed_assignments(case):
    snapshot = case.snapshot
    if snapshot.initial_stock or snapshot.capacities or any(op.requirements for op in snapshot.operations):
        raise ValueError("unsupported material constraints")
    for hyp, machines in case.unavailable_machines.items():
        if machines.keys() - set(snapshot.machines):
            raise ValueError(f"unknown machine in hypothesis {hyp}")
        if any(not 0 <= a < b <= case.horizon for windows in machines.values() for a, b in windows):
            raise ValueError("invalid half-open machine window")

    incumbent = {row.operation_id: row for row in snapshot.assignments}
    fixed = {}
    for op in snapshot.operations:
        row = incumbent.get(op.operation_id)
        if row is None:
            if op.frozen:
                raise ValueError(f"frozen operation lacks an incumbent assignment: {op.operation_id}")
            continue
        if not (op.frozen or row.frozen or row.setup_start < case.event_time):
            continue
        duration = dict(_alternatives(op)).get((row.machine_id, row.worker_id))
        if not (
            duration == row.processing_time == row.end - row.start
            and row.setup_end == row.start
            and row.setup_time == row.start - row.setup_start
            and op.release <= row.start < row.end <= case.horizon
        ):
            raise ValueError(f"invalid fixed assignment: {op.operation_id}")
        fixed[op.operation_id] = row
    return fixed


def _outage_intervals(model, windows):
    # The outage input is a union of half-open intervals. Merge overlapping
    # windows before placing them in the machine's NoOverlap constraint.
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return [
        model.NewFixedSizeIntervalVar(start, end - start, "outage")
        for start, end in merged
    ]


def _add_setups(model, snapshot, machine, candidates):
    """Tie each movable setup to the preceding movable operation's family."""
    durations = {
        (row.from_family, row.to_family): row.duration for row in snapshot.setups
        if row.machine_id == machine and row.duration
    }
    initial = snapshot.machine_initial_families.get(machine)
    if not durations:
        for _, slot, selected in candidates:
            model.Add(slot.setup_start == slot.start).OnlyEnforceIf(selected)
        return

    idle = model.NewBoolVar("machine_idle")
    arcs = [(0, 0, idle)]
    for node, (op, slot, selected) in enumerate(candidates, 1):
        first = model.NewBoolVar("setup_from_initial")
        last = model.NewBoolVar("machine_last")
        arcs.extend(((node, node, selected.Not()), (0, node, first), (node, 0, last)))
        model.AddImplication(selected, idle.Not())
        model.Add(slot.start - slot.setup_start == durations.get((initial, op.family), 0)).OnlyEnforceIf(first)
        for predecessor, (prev, prev_slot, _) in enumerate(candidates, 1):
            if predecessor == node:
                continue
            follows = model.NewBoolVar("setup_from_predecessor")
            arcs.append((predecessor, node, follows))
            model.Add(slot.setup_start >= prev_slot.end).OnlyEnforceIf(follows)
            model.Add(slot.start - slot.setup_start == durations.get((prev.family, op.family), 0)).OnlyEnforceIf(follows)
    model.AddCircuit(arcs)


def _build_branch(model, case, hypothesis, reply, fixed):
    snapshot, horizon = case.snapshot, case.horizon
    machine_intervals = {
        machine: _outage_intervals(model, case.unavailable_machines[hypothesis].get(machine, ()))
        for machine in snapshot.machines
    }
    worker_intervals = defaultdict(list)
    machine_candidates = defaultdict(list)
    slots = {}
    jobs = defaultdict(list)
    productive = []
    for op in snapshot.operations:
        oid = op.operation_id
        jobs[op.job_id].append(op)
        row = fixed.get(oid)
        if row is not None:
            machine_intervals[row.machine_id].append(model.NewFixedSizeIntervalVar(
                row.setup_start, row.end - row.setup_start, f"fixed_machine_{oid}",
            ))
            if row.worker_id is not None:
                worker_intervals[row.worker_id].append(model.NewFixedSizeIntervalVar(
                    row.start, row.processing_time, f"fixed_worker_{oid}",
                ))
            continue
        slot = _Slot(
            setup_start=model.NewIntVar(case.event_time, horizon, f"setup_{oid}"),
            start=model.NewIntVar(case.event_time, horizon, f"start_{oid}"),
            end=model.NewIntVar(case.event_time, horizon, f"end_{oid}"), choices={},
        )
        slots[oid] = slot
        model.Add(slot.start >= op.release)
        model.Add(slot.setup_start <= slot.start)
        occupied = model.NewIntVar(1, horizon, f"occupied_{oid}")
        model.Add(occupied == slot.end - slot.setup_start)

        machine_choices = defaultdict(list)
        for (machine, worker), duration in _alternatives(op):
            selected = model.NewBoolVar(f"choose_{oid}_{machine}_{worker}")
            slot.choices[machine, worker] = selected
            machine_choices[machine].append(selected)
            model.Add(slot.end == slot.start + duration).OnlyEnforceIf(selected)
            if worker is not None:
                worker_intervals[worker].append(
                    model.NewOptionalFixedSizeIntervalVar(slot.start, duration, selected, f"worker_{oid}"),
                )
        model.AddExactlyOne(slot.choices.values())
        for machine, choices in machine_choices.items():
            selected = choices[0]
            if len(choices) > 1:
                selected = model.NewBoolVar(f"machine_selected_{oid}_{machine}")
                model.Add(sum(choices) == selected)
            machine_candidates[machine].append((op, slot, selected))
            machine_intervals[machine].append(model.NewOptionalIntervalVar(
                slot.setup_start, occupied, slot.end, selected, f"machine_{oid}",
            ))

        if case.min_productive_minutes:
            clipped = model.NewIntVar(case.event_time, reply, f"clipped_end_{oid}")
            overlap = model.NewIntVar(0, reply - case.event_time, f"productive_{oid}")
            model.AddMinEquality(clipped, (slot.end, reply))
            model.AddMaxEquality(overlap, (0, clipped - slot.start))
            productive.append(overlap)

    if case.min_productive_minutes:
        model.Add(sum(productive) >= case.min_productive_minutes)
    for machine, candidates in machine_candidates.items():
        _add_setups(model, snapshot, machine, candidates)
    for intervals in (*machine_intervals.values(), *worker_intervals.values()):
        model.AddNoOverlap(intervals)

    tardiness = []
    for operations in jobs.values():
        previous = None
        for op in sorted(operations, key=lambda operation: operation.sequence):
            placement = fixed.get(op.operation_id) or slots[op.operation_id]
            if previous is not None:
                model.Add(placement.start >= previous.end)
            previous = placement
        if op.weight and op.due is not None:
            late = model.NewIntVar(0, max(0, horizon - op.due), f"tardiness_{op.job_id}")
            model.AddMaxEquality(late, (0, placement.end - op.due))
            tardiness.append(op.weight * late)
    model.Add(sum(tardiness) <= case.max_weighted_tardiness)
    return slots


def _tie_prefix(model, branches, reply):
    first, *others = branches.values()
    for oid, anchor in first.items():
        shared = model.NewBoolVar(f"shared_{oid}")
        for branch in branches.values():
            model.Add(branch[oid].setup_start < reply).OnlyEnforceIf(shared)
            model.Add(branch[oid].setup_start >= reply).OnlyEnforceIf(shared.Not())
        # The same earliest physical action, resource pair and interval are
        # committed in every world, including processing after the reply.
        for branch in others:
            slot = branch[oid]
            model.Add(slot.setup_start == anchor.setup_start).OnlyEnforceIf(shared)
            model.Add(slot.start == anchor.start).OnlyEnforceIf(shared)
            model.Add(slot.end == anchor.end).OnlyEnforceIf(shared)
            for option, chosen in anchor.choices.items():
                model.Add(slot.choices[option] == chosen).OnlyEnforceIf(shared)


def _read_slot(solver, op: Operation, slot: _Slot) -> Assignment:
    machine, worker = next(pair for pair, selected in slot.choices.items() if solver.BooleanValue(selected))
    setup_start, start, end = (solver.Value(var) for var in (slot.setup_start, slot.start, slot.end))
    return Assignment(
        operation_id=op.operation_id, job_id=op.job_id, machine_id=machine, worker_id=worker,
        setup_start=setup_start, start=start, end=end, setup_end=start,
        processing_time=end - start, setup_time=start - setup_start,
    )


def _verified_proof(case, reply, fixed, schedules, *, end):
    common = None
    continuations, tardiness, validation = {}, {}, {}
    for hyp, rows in schedules.items():
        state = ResourceState(
            minute=case.event_time, truth_through=case.horizon, snapshot=case.snapshot,
            unavailable_machines={
                machine: tuple(Window(start=a, end=b) for a, b in windows)
                for machine, windows in case.unavailable_machines[hyp].items()
            },
            unavailable_workers={}, material_events=(), deferred_starts=frozenset(),
            committed_omissions=frozenset(),
        )
        audit = audit_schedule(state, rows)
        if time.monotonic() >= end:
            return PrefixProof(status="UNKNOWN")
        prefix = tuple(row for row in rows if row.setup_start < reply)
        productive = sum(
            max(0, min(row.end, reply) - row.start) for row in rows
            if row.operation_id not in fixed
        )
        errors = [violation.code for violation in audit.violations]
        if audit.weighted_tardiness > case.max_weighted_tardiness:
            errors.append("TARDINESS_TARGET")
        if productive < (case.min_productive_minutes or 0):
            errors.append("PRODUCTIVITY_TARGET")
        if common is not None and common != prefix:
            errors.append("PREFIX_MISMATCH")
        common = prefix
        continuations[hyp] = tuple(row for row in rows if row.setup_start >= reply)
        tardiness[hyp] = audit.weighted_tardiness
        validation[hyp] = ", ".join(errors) if errors else "independent_audit_valid"

    if any(value != "independent_audit_valid" for value in validation.values()):
        return PrefixProof(status="UNKNOWN", validation=validation)
    return PrefixProof(
        status="FEASIBLE", common_assignments=common, continuations=continuations,
        tardiness=tardiness, validation=validation,
    )


def _end_time(seconds):
    if not math.isfinite(seconds):
        raise ValueError("solve budget must be finite")
    return time.monotonic() + max(0, seconds)


def solve_at(case: ClarificationCase, reply_minute: int, *, seconds: float) -> PrefixProof:
    end = _end_time(seconds)
    if type(reply_minute) is not int or not case.reply_min <= reply_minute <= case.reply_max:
        raise ValueError("reply minute outside inclusive case range")
    return _solve_at(case, reply_minute, fixed=_fixed_assignments(case), end=end)


def _solve_at(case, reply_minute, *, fixed, end):
    model = cp_model.CpModel()
    branches = {}
    for hypothesis in case.hypotheses:
        if time.monotonic() >= end:
            return PrefixProof(status="UNKNOWN")
        branches[hypothesis] = _build_branch(model, case, hypothesis, reply_minute, fixed)
    _tie_prefix(model, branches, reply_minute)

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    remaining = end - time.monotonic()
    if remaining <= 0:
        return PrefixProof(status="UNKNOWN")
    solver.parameters.max_time_in_seconds = remaining
    status = solver.Solve(model)
    if time.monotonic() >= end:
        return PrefixProof(status="UNKNOWN")
    if status == cp_model.INFEASIBLE:
        return PrefixProof(status="INFEASIBLE")
    if status == cp_model.MODEL_INVALID:
        raise ValueError(f"invalid clarification model: {model.Validate()}")
    if status not in {cp_model.FEASIBLE, cp_model.OPTIMAL}:
        return PrefixProof(status="UNKNOWN")

    schedules = {
        hyp: tuple(
            fixed[op.operation_id] if op.operation_id in fixed
            else _read_slot(solver, op, slots[op.operation_id])
            for op in case.snapshot.operations
        )
        for hyp, slots in branches.items()
    }
    if time.monotonic() >= end:
        return PrefixProof(status="UNKNOWN")
    proof = _verified_proof(case, reply_minute, fixed, schedules, end=end)
    return proof if time.monotonic() < end else PrefixProof(status="UNKNOWN")


def latest_reply(case: ClarificationCase, *, seconds: float) -> DeadlineResult:
    end = _end_time(seconds)
    fixed = _fixed_assignments(case)
    saw_unknown = False
    for minute in range(case.reply_max, case.reply_min - 1, -1):
        if time.monotonic() >= end:
            return DeadlineResult(status="UNKNOWN")
        proof = _solve_at(case, minute, fixed=fixed, end=end)
        if proof.status == "FEASIBLE":
            return DeadlineResult(
                status="LOWER_BOUND" if saw_unknown else "PROVEN", minute=minute, proof=proof,
            )
        if proof.status != "INFEASIBLE":
            saw_unknown = True
    return DeadlineResult(status="UNKNOWN" if saw_unknown else "NO_FEASIBLE_TIME")
