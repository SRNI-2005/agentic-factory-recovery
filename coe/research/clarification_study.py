"""Offline simulator comparison for machine-outage clarification policies."""

from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, StrictInt, model_validator

from .audit import audit_schedule
from .cases import Assignment, ResourceState, Split, StrictModel, Window
from .clarification import ClarificationCase, latest_reply, solve_at
from .provenance import measurement_environment

POLICIES = (
    "top_interpretation", "immediate_question_hold", "robust_schedule",
    "shared_work_continuation",
)


def _parse_windows(value):
    if not isinstance(value, dict):
        return value
    return {
        machine: tuple(
            {"start": window[0], "end": window[1]}
            if isinstance(window, (list, tuple)) and len(window) == 2 else window
            for window in windows
        ) if isinstance(windows, (list, tuple)) else windows
        for machine, windows in value.items()
    }


Outages = Annotated[dict[str, tuple[Window, ...]], BeforeValidator(_parse_windows)]
Delay = Annotated[StrictInt, Field(ge=0)]


class ModeledReply(StrictModel):
    kind: Literal["modeled"]
    hypothesis: str


class OutOfSetReply(StrictModel):
    kind: Literal["out_of_set"]
    # An answer may identify a different outage or simply rule out the set.
    unavailable_machines: Outages | None = None


Reply = Annotated[ModeledReply | OutOfSetReply, Field(discriminator="kind")]


class MachineEvent(StrictModel):
    at: StrictInt = Field(ge=0)
    unavailable_machines: Outages
    resolution: Reply | None = None


class Adjudication(StrictModel):
    hypothesis: str
    unavailable_machines: Outages
    additional_outages: Outages = Field(default_factory=dict)


class StudyCase(StrictModel):
    case_id: str
    split: Split
    clarification: ClarificationCase
    reply: Reply | None = None
    new_event: MachineEvent | None = None
    truth: Adjudication
    reply_draws: Annotated[tuple[Delay | None, ...], BeforeValidator(
        lambda value: tuple(value) if isinstance(value, list) else value
    ), Field(min_length=1)]

    @model_validator(mode="after")
    def validate_observations(self):
        spec = self.clarification
        if self.reply is None and any(delay is not None for delay in self.reply_draws):
            raise ValueError("a timed reply draw requires a public reply")
        if self.new_event is not None and not spec.event_time <= self.new_event.at <= spec.horizon:
            raise ValueError("new event must be within the simulation horizon")
        windows = [self.truth.unavailable_machines, self.truth.additional_outages]
        if self.new_event is not None:
            windows.append(self.new_event.unavailable_machines)
        for answer in (self.reply, self.new_event.resolution if self.new_event else None):
            if isinstance(answer, ModeledReply) and answer.hypothesis not in spec.hypotheses:
                raise ValueError("modeled reply must name a public hypothesis")
            if isinstance(answer, OutOfSetReply) and answer.unavailable_machines is not None:
                windows.append(answer.unavailable_machines)
        for outages in windows:
            if outages.keys() - set(spec.snapshot.machines):
                raise ValueError("outage refers to an unknown machine")
            if any(w.end > spec.horizon for group in outages.values() for w in group):
                raise ValueError("outage extends beyond the simulation horizon")
        # B1 validates each hypothesis on solve. The hold policy can reach the
        # horizon without calling B1, so check its public inputs at load too.
        for outages in spec.unavailable_machines.values():
            if outages.keys() - set(spec.snapshot.machines):
                raise ValueError("hypothesis refers to an unknown machine")
            if any(not 0 <= start < end <= spec.horizon for group in outages.values() for start, end in group):
                raise ValueError("invalid half-open hypothesis outage")
        return self


def load_study_cases(corpus: Path) -> tuple[StudyCase, ...]:
    manifest = json.loads((corpus / "manifest.json").read_text())
    raw = (corpus / "cases.jsonl").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["cases_sha256"]:
        raise ValueError("clarification study cases hash mismatch")
    cases = tuple(StudyCase.model_validate(json.loads(line)) for line in raw.splitlines() if line)
    if manifest.get("count") != len(cases):
        raise ValueError("clarification study case count mismatch")
    return cases


Intervals = Mapping[str, tuple[tuple[int, int], ...]]


def _intervals(outages: Outages) -> Intervals:
    return {machine: tuple((window.start, window.end) for window in windows)
            for machine, windows in outages.items()}


def _union(*outages: Intervals) -> Intervals:
    by_machine = defaultdict(list)
    for table in outages:
        for machine, windows in table.items():
            by_machine[machine].extend(windows)
    merged = {}
    for machine, windows in by_machine.items():
        union = []
        for start, end in sorted(windows):
            if union and start <= union[-1][1]:
                union[-1] = (union[-1][0], max(end, union[-1][1]))
            else:
                union.append((start, end))
        if union:
            merged[machine] = tuple(union)
    return merged


def _order(row: Assignment):
    return row.setup_start, row.start, row.operation_id


@dataclass
class Execution:
    assignments: tuple[Assignment, ...]
    decisions: list[dict]
    solve_seconds: float
    deadline: int | None
    deadline_status: str | None
    prefix_idle: bool | None
    clarification_time: int | None


def _execute(
    spec: ClarificationCase, policy: str, *, reply: Reply | None,
    reply_time: int | None, new_event: MachineEvent | None, budget: float,
) -> Execution:
    """Dispatch public plans in reveal order. Observations win ties with starts."""
    operations = {op.operation_id: op for op in spec.snapshot.operations}
    fixed = {
        a.operation_id: a for a in spec.snapshot.assignments
        if a.setup_start < spec.event_time or a.frozen or operations[a.operation_id].frozen
    }
    started = dict(fixed)
    decisions = []
    solve_seconds = 0.0
    deadline = deadline_status = prefix_idle = None
    clarification_time = None
    pending: tuple[Assignment, ...] = ()
    continuations = {}
    added: Intervals = {}
    top = spec.unavailable_machines[spec.hypotheses[0]]
    robust = _union(*spec.unavailable_machines.values())
    assumed = top if policy == "top_interpretation" else robust if policy == "robust_schedule" else None
    answer: Reply | None = None
    status = "HELD"

    def record(minute, reason, plan_status):
        decisions.append({"at": minute, "reason": reason, "status": plan_status})

    def install(rows):
        return tuple(sorted((a for a in rows if a.operation_id not in started), key=_order))

    def dispatch_before(minute):
        for row in pending:
            if row.setup_start >= minute:
                break
            started[row.operation_id] = row

    def outages_for(evidence):
        if isinstance(evidence, ModeledReply):
            return spec.unavailable_machines[evidence.hypothesis]
        if isinstance(evidence, OutOfSetReply):
            return (_intervals(evidence.unavailable_machines)
                    if evidence.unavailable_machines is not None else None)
        return assumed

    def replan(minute, outages):
        nonlocal solve_seconds
        if outages is None:
            return (), "HELD"
        # A reveal can change future plans, never already-issued actions.
        # B1 treats fixed placements as history and seeds the movable setup
        # circuit from this supplied family.
        families = dict(spec.snapshot.machine_initial_families)
        for row in sorted(started.values(), key=_order):
            if row.operation_id not in fixed:
                families[row.machine_id] = operations[row.operation_id].family
        snapshot = spec.snapshot.model_copy(update={
            "assignments": tuple(started.values()), "machine_initial_families": families,
        })
        current = spec.model_copy(update={
            "event_time": minute, "reply_min": minute, "reply_max": minute,
            "min_productive_minutes": None, "snapshot": snapshot,
            "hypotheses": ("observed",),
            # A reported outage may invalidate already-issued work. Keep
            # that conflict in B1 so a later successor cannot assume it finished.
            "unavailable_machines": {"observed": _union(outages, added)},
        })
        before = time.perf_counter()
        proof = solve_at(current, minute, seconds=budget)
        solve_seconds += time.perf_counter() - before
        return install(proof.continuations.get("observed", ())), proof.status

    if policy == "shared_work_continuation":
        before = time.perf_counter()
        result = latest_reply(spec, seconds=budget)
        solve_seconds += time.perf_counter() - before
        deadline_status = result.status
        if result.proof is not None and result.proof.status == "FEASIBLE":
            deadline = result.minute
            pending = install(result.proof.common_assignments)
            continuations = result.proof.continuations
            prefix_idle = not any(a.start < deadline for a in pending)
        record(spec.event_time, "prefix", deadline_status)
    else:
        pending, status = replan(spec.event_time, assumed)
        record(spec.event_time, "initial", status)

    # Use one clock for timed observations and expiry. Dispatching up to
    # (exclusive of) each transition leaves starts at that minute cancelable.
    events = []
    if new_event is not None:
        events.append((new_event.at, 0, "new_event"))
    if reply_time is not None:
        events.append((reply_time, 1, "reply"))
    if deadline is not None:
        events.append((deadline, 2, "deadline"))
    for minute, _, reason in sorted(events):
        if minute > spec.horizon:
            break
        dispatch_before(minute)
        pending = install(pending)
        if reason == "deadline":
            if continuations:
                pending, continuations, status = (), {}, "HELD"
                record(minute, "deadline", status)
            continue
        if reason == "new_event":
            added = _union(added, _intervals(new_event.unavailable_machines))
            continuations = {}
            observation = new_event.resolution
        else:
            observation = reply
        prior_answer = answer
        if isinstance(observation, OutOfSetReply) and observation.unavailable_machines is None:
            # Ruling out the original hypotheses does not contradict an
            # already identified out-of-set outage.
            if not isinstance(answer, OutOfSetReply):
                answer = observation
        elif observation is not None:
            answer = observation
            if clarification_time is None:
                clarification_time = minute
        if reason == "reply":
            if isinstance(answer, ModeledReply) and answer.hypothesis in continuations:
                pending = install((*pending, *continuations[answer.hypothesis]))
                continuations, status = {}, "FEASIBLE"
                record(minute, "continuation", status)
                continue
            continuations = {}
            # The conservative schedule is already valid in every modeled
            # branch. The top guess can stand when the reply confirms it.
            if status == "FEASIBLE":
                if policy == "robust_schedule" and prior_answer is None and isinstance(answer, ModeledReply):
                    record(minute, reason, "KEEP_PLAN")
                    continue
                previous = outages_for(prior_answer)
                current = outages_for(answer)
                if previous is not None and current is not None and _union(previous) == _union(current):
                    record(minute, reason, "KEEP_PLAN")
                    continue
        pending, status = replan(minute, outages_for(answer))
        record(minute, reason, status)

    dispatch_before(spec.horizon)
    return Execution(tuple(sorted(started.values(), key=_order)), decisions,
                     solve_seconds, deadline, deadline_status, prefix_idle, clarification_time)


def _score(spec: ClarificationCase, truth: Adjudication, assignments, clarification_time):
    hidden = _union(_intervals(truth.unavailable_machines))
    truth_windows = {
        machine: tuple(Window(start=start, end=end) for start, end in windows)
        for machine, windows in _union(hidden, _intervals(truth.additional_outages)).items()
    }
    state = ResourceState(
        minute=spec.event_time, truth_through=spec.horizon, snapshot=spec.snapshot,
        unavailable_machines=truth_windows, unavailable_workers={}, material_events=(),
        deferred_starts=frozenset(), committed_omissions=None,
    )
    audit = audit_schedule(state, assignments)
    issued = {row.operation_id: row for row in assignments}
    jobs = defaultdict(list)
    for op in spec.snapshot.operations:
        jobs[op.job_id].append(op)

    invalid = interrupted = productive = 0
    unfinished, overdue, dependency_blocked = [], [], []
    wait_end = spec.horizon if clarification_time is None else clarification_time
    for job_id, operations in sorted(jobs.items()):
        complete = True
        operations.sort(key=lambda op: op.sequence)
        for op in operations:
            row = issued.get(op.operation_id)
            if row is None:
                complete = False
            elif not complete:
                dependency_blocked.append(op.operation_id)
            else:
                outage = next((w for w in truth_windows.get(row.machine_id, ())
                               if row.setup_start < w.end and w.start < row.end), None)
                actual_end = row.end
                if outage is not None:
                    actual_end = max(outage.start, row.setup_start)
                    if actual_end == row.setup_start:
                        invalid += 1
                    else:
                        interrupted += 1
                productive += max(0, min(actual_end, wait_end) - max(row.start, spec.event_time))
                complete = outage is None
            if not complete:
                unfinished.append(op.operation_id)
        final = operations[-1]
        if final.due is not None and (
            issued[final.operation_id].end > final.due if complete else spec.horizon >= final.due
        ):
            overdue.append(job_id)

    return {
        "invalid_starts": invalid,
        "interrupted_operations": interrupted,
        "dependency_blocked_operations": sorted(dependency_blocked),
        "productive_machine_minutes": productive,
        "weighted_tardiness": None if unfinished else audit.weighted_tardiness,
        "job_due_date_misses": len(overdue),
        "overdue_jobs": overdue,
        "unfinished_operations": sorted(unfinished),
        "missing_operations": list(audit.missing_operations),
        "audit_valid": audit.valid,
        "audit_violations": [v.model_dump(mode="json") for v in audit.violations],
        "no_plan": bool(audit.missing_operations),
        "true_hypothesis": truth.hypothesis,
        "true_hypothesis_covered": any(_union(windows) == hidden
                                       for windows in spec.unavailable_machines.values()),
    }


def run_clarification_study(cases: Iterable[StudyCase | dict], *, seed: int, output: Path,
                            provenance: dict | None = None) -> Path:
    """Run paired authored draws and save stable outcomes separately from timings."""
    parsed = tuple(case if isinstance(case, StudyCase) else StudyCase.model_validate(case)
                   for case in cases)
    input_hash = hashlib.sha256(json.dumps(
        [case.model_dump(mode="json") for case in parsed], sort_keys=True,
        separators=(",", ":"),
    ).encode()).hexdigest()
    rows, timings = [], []
    for case in parsed:
        spec = case.clarification
        for draw, delay in enumerate(case.reply_draws):
            reply_time = None if delay is None else spec.event_time + delay
            reply = case.reply if reply_time is not None else None
            for policy in POLICIES:
                run = _execute(spec, policy, reply=reply, reply_time=reply_time,
                               new_event=case.new_event, budget=5.0)
                key = {"case_id": case.case_id, "reply_draw": draw, "policy": policy}
                rows.append({
                    **key, "split": case.split, "reply_delay": delay, "reply_time": reply_time,
                    "answer": reply.hypothesis if isinstance(reply, ModeledReply) else (
                        reply.kind if reply else None
                    ),
                    "new_event_at": case.new_event.at if case.new_event else None,
                    "clarification_time": run.clarification_time,
                    "deadline": run.deadline, "deadline_status": run.deadline_status,
                    "clarification_deadline_missed": run.deadline is not None and (
                        run.clarification_time is None or run.clarification_time > run.deadline
                    ),
                    "prefix_idle": run.prefix_idle,
                    "questions_asked": int(policy in {"immediate_question_hold", "shared_work_continuation"}),
                    "assignments": [a.model_dump(mode="json") for a in run.assignments],
                    "decisions": run.decisions,
                    **_score(spec, case.truth, run.assignments, run.clarification_time),
                })
                timings.append({**key, "solve_seconds": run.solve_seconds})
    output.mkdir(parents=True, exist_ok=True)
    target = output / "clarification_study.json"
    target.write_text(json.dumps({
        "schema_version": "clarification-study-v1", "seed": seed, "input_sha256": input_hash,
        "rows": rows, "timings": timings, "provenance": provenance,
        "environment": measurement_environment("ortools", "pydantic"),
    }, indent=2, sort_keys=True) + "\n")
    return target
