"""Small exact simulator for common clarification prefixes."""

from __future__ import annotations

import itertools
import time
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .audit import audit_schedule
from .cases import Assignment, ResourceState, Snapshot, Window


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
        if self.horizon != self.snapshot.horizon or self.reply_min > self.reply_max or self.reply_max > self.horizon:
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


def _validate_supported(case):
    snapshot = case.snapshot
    if snapshot.workers or snapshot.initial_stock or snapshot.capacities or any(op.requirements for op in snapshot.operations):
        raise ValueError("unsupported workers or materials constraints")
    if snapshot.setups or snapshot.machine_initial_families:
        raise ValueError("unsupported setup constraints")
    if len({op.job_id for op in snapshot.operations}) != len(snapshot.operations):
        raise ValueError("unsupported multi-operation job precedence")
    if any(row.worker_id is not None or row.setup_time for row in snapshot.assignments):
        raise ValueError("unsupported incumbent workers or setups")
    for hyp, machines in case.unavailable_machines.items():
        if set(machines) - set(snapshot.machines):
            raise ValueError(f"unknown machine in hypothesis {hyp}")
        for windows in machines.values():
            if any(a < 0 or b <= a or b > case.horizon for a, b in windows):
                raise ValueError("invalid half-open machine window")


def _assignment(op, alt, start):
    return Assignment(operation_id=op.operation_id, job_id=op.job_id, machine_id=alt.machine_id,
        worker_id=None, start=start, end=start + alt.processing_time, processing_time=alt.processing_time,
        setup_start=start, setup_end=start, setup_time=0)


def _candidate_schedules(case, reply, hyp, deadline):
    snap = case.snapshot
    ops = snap.operations
    fixed = {row.operation_id: row for row in snap.assignments if row.frozen or row.setup_start < case.event_time}
    windows = {m: tuple(Window(start=a, end=b) for a, b in rows) for m, rows in case.unavailable_machines[hyp].items()}
    choices = []
    for op in ops:
        if op.operation_id in fixed:
            choices.append((fixed[op.operation_id],))
            continue
        rows = []
        for alt in op.alternatives:
            for start in range(max(op.release, case.event_time), snap.horizon - alt.processing_time + 1):
                row = _assignment(op, alt, start)
                if any(start < w.end and w.start < row.end for w in windows.get(alt.machine_id, ())):
                    continue
                rows.append(row)
        choices.append(tuple(rows))
    for schedule in itertools.product(*choices):
        if deadline.expired():
            return
        machine_groups = {}
        for row in schedule:
            machine_groups.setdefault(row.machine_id, []).append(row)
        if any(any(a.start < b.end and b.start < a.end for a, b in itertools.combinations(rows, 2)) for rows in machine_groups.values()):
            continue
        if any(row.setup_start < reply and row.operation_id not in fixed and row.end <= reply for row in schedule):
            # completed common work is permitted and will be checked across worlds
            pass
        state = ResourceState(minute=case.event_time, truth_through=case.event_time, snapshot=snap,
            unavailable_machines=windows, unavailable_workers={}, material_events=(), deferred_starts=frozenset(), committed_omissions=frozenset())
        audit = audit_schedule(state, schedule)
        if audit.valid and audit.weighted_tardiness <= case.max_weighted_tardiness:
            productive = sum(max(0, min(r.end, reply) - max(r.start, case.event_time)) for r in schedule if r.operation_id not in fixed)
            if case.min_productive_minutes is None or productive >= case.min_productive_minutes:
                yield tuple(schedule), audit.weighted_tardiness


class _Deadline:
    def __init__(self, end): self.end = end
    def expired(self): return time.monotonic() >= self.end


def solve_at(case: ClarificationCase, reply_minute: int, *, seconds: float) -> PrefixProof:
    _validate_supported(case)
    if type(reply_minute) is not int or not case.reply_min <= reply_minute <= case.reply_max:
        raise ValueError("reply minute outside inclusive case range")
    deadline = _Deadline(time.monotonic() + max(0, seconds))
    schedules = {}
    for hyp in case.hypotheses:
        rows = list(_candidate_schedules(case, reply_minute, hyp, deadline))
        if deadline.expired(): return PrefixProof(status="UNKNOWN")
        schedules[hyp] = rows
    if any(not choices for choices in schedules.values()): return PrefixProof(status="INFEASIBLE")
    for combination in itertools.product(*(schedules[h] for h in case.hypotheses)):
        if deadline.expired(): return PrefixProof(status="UNKNOWN")
        maps = [{r.operation_id: r for r in rows} for rows, _ in combination]
        common = []
        valid = True
        for op in case.snapshot.operations:
            placements = [mapping[op.operation_id] for mapping in maps]
            started = [r for r in placements if r.setup_start < reply_minute]
            if started:
                signature = lambda r: (r.machine_id, r.worker_id, r.start, r.end, r.processing_time)
                if len({signature(r) for r in placements}) != 1:
                    valid = False; break
                common.append(placements[0])
        if valid:
            return PrefixProof(status="FEASIBLE", common_assignments=tuple(common),
                continuations={h: tuple(r for r in maps[i].values() if r not in common) for i, h in enumerate(case.hypotheses)},
                tardiness={h: combination[i][1] for i, h in enumerate(case.hypotheses)},
                validation={h: "independent_audit_valid" for h in case.hypotheses})
    return PrefixProof(status="INFEASIBLE")


def latest_reply(case: ClarificationCase, *, seconds: float) -> DeadlineResult:
    _validate_supported(case)
    end = time.monotonic() + max(0, seconds)
    feasible = None
    saw_unknown = False
    for minute in range(case.reply_max, case.reply_min - 1, -1):
        remaining = end - time.monotonic()
        if remaining <= 0: return DeadlineResult(status="LOWER_BOUND", minute=feasible[0], proof=feasible[1]) if feasible else DeadlineResult(status="UNKNOWN")
        proof = solve_at(case, minute, seconds=remaining)
        if proof.status == "UNKNOWN":
            saw_unknown = True
            continue
        if proof.status == "FEASIBLE":
            feasible = (minute, proof)
            return DeadlineResult(status="PROVEN" if not saw_unknown else "LOWER_BOUND", minute=minute, proof=proof)
    return DeadlineResult(status="NO_FEASIBLE_TIME")
