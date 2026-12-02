"""Independent schedule validation, scoring and exhaustive enumeration."""

from dataclasses import dataclass
from itertools import product
from typing import Iterable, Iterator

from .fixture import Fixture


class InvalidSchedule(ValueError):
    """A placement set violates the fixture or horizon constraints."""


@dataclass(frozen=True)
class Placement:
    operation_id: str
    machine_id: str
    start: int


@dataclass(frozen=True)
class ScheduleScore:
    weighted_tardiness: int
    makespan: int


def score_schedule(fixture: Fixture, placements: Iterable[Placement], *, horizon: int) -> ScheduleScore:
    ops = {op.operation_id: (job, op) for job in fixture.jobs for op in job.operations}
    rows = tuple(placements)
    ids = [row.operation_id for row in rows]
    if len(set(ids)) != len(ids) or set(ids) != set(ops):
        raise InvalidSchedule("unknown, missing or duplicate operation")
    by_id = {row.operation_id: row for row in rows}
    ends = {}
    machines: dict[str, list[tuple[int, int]]] = {m: [] for m in fixture.machines}
    for oid, row in by_id.items():
        job, op = ops[oid]
        if type(row.start) is not int:
            raise InvalidSchedule(f"start must be an integer for {oid}")
        duration = op.alternatives.get(row.machine_id)
        if duration is None:
            raise InvalidSchedule(f"ineligible machine for {oid}")
        end = row.start + duration
        if row.start < 0 or end > horizon:
            raise InvalidSchedule(f"placement outside horizon for {oid}")
        ends[oid] = end
        machines[row.machine_id].append((row.start, end))
    for job in fixture.jobs:
        for prior, current in zip(job.operations, job.operations[1:]):
            if by_id[current.operation_id].start < ends[prior.operation_id]:
                raise InvalidSchedule("job precedence violation")
    for intervals in machines.values():
        intervals.sort()
        if any(left[1] > right[0] for left, right in zip(intervals, intervals[1:])):
            raise InvalidSchedule("machine overlap")
    completion = {job.job_id: ends[job.operations[-1].operation_id] for job in fixture.jobs}
    tardiness = sum(job.weight * max(0, completion[job.job_id] - job.deadline) for job in fixture.jobs)
    return ScheduleScore(tardiness, max(ends.values(), default=0))


def enumerate_schedules(fixture: Fixture, *, horizon: int) -> Iterator[tuple[Placement, ...]]:
    if horizon < 1:
        return
    ops = [(job, op) for job in fixture.jobs for op in job.operations]
    domains = [tuple(Placement(op.operation_id, machine, start)
                     for machine, duration in sorted(op.alternatives.items())
                     for start in range(horizon - duration + 1)) for _, op in ops]
    for rows in product(*domains):
        try:
            score_schedule(fixture, rows, horizon=horizon)
        except InvalidSchedule:
            continue
        yield rows
