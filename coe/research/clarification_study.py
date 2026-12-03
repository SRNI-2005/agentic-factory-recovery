"""Offline simulator comparison for machine-outage clarification policies."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, StrictInt, model_validator

from .clarification import ClarificationCase, latest_reply, solve_at
from .cases import Assignment, ResourceState, Window
from .audit import audit_schedule

POLICIES = (
    "top_interpretation", "immediate_question_hold", "robust_schedule",
    "shared_work_continuation",
)


class StudyCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    case_id: str
    split: str
    clarification: ClarificationCase
    observed_answer: str
    truth: dict
    new_event_at: StrictInt | None = None
    new_event_machines: dict[str, tuple[tuple[StrictInt, StrictInt], ...]] = {}
    reply_draws: tuple[StrictInt, ...]

    @model_validator(mode="before")
    @classmethod
    def arrays(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            value["reply_draws"] = tuple(value.get("reply_draws", ()))
            value["new_event_machines"] = {
                machine: tuple(tuple(window) for window in windows)
                for machine, windows in value.get("new_event_machines", {}).items()
            }
        return value

    @model_validator(mode="after")
    def answer_matches_adjudication(self):
        expected = (self.truth["hypothesis"]
                    if self.truth["hypothesis"] in self.clarification.hypotheses
                    else "new_event")
        if self.observed_answer != expected:
            raise ValueError("observed answer disagrees with evaluator adjudication")
        return self


def load_study_cases(corpus: Path) -> tuple[StudyCase, ...]:
    manifest_path = corpus / "manifest.json"
    cases_path = corpus / "cases.jsonl"
    manifest = json.loads(manifest_path.read_text())
    raw = cases_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["cases_sha256"]:
        raise ValueError("clarification study cases hash mismatch")
    cases = tuple(StudyCase.model_validate(json.loads(line)) for line in raw.splitlines() if line)
    if manifest.get("count") != len(cases):
        raise ValueError("clarification study case count mismatch")
    return cases


def _one_hypothesis(case: ClarificationCase, hypothesis: str, *, reply: int) -> ClarificationCase:
    data = case.model_dump(mode="json")
    data["hypotheses"] = [hypothesis]
    data["unavailable_machines"] = {hypothesis: data["unavailable_machines"][hypothesis]}
    data["reply_min"] = data["reply_max"] = min(max(reply, case.event_time), case.horizon)
    data["min_productive_minutes"] = None
    return ClarificationCase.model_validate(data)


def _schedule(proof) -> tuple[Assignment, ...]:
    return tuple(proof.common_assignments) + tuple(
        row for continuation in proof.continuations.values() for row in continuation
    )


def _merged_outages(case: ClarificationCase) -> dict[str, tuple[tuple[int, int], ...]]:
    merged = {}
    for machine in case.snapshot.machines:
        intervals = sorted(
            window for hypothesis in case.hypotheses
            for window in case.unavailable_machines[hypothesis].get(machine, ())
        )
        union = []
        for start, end in intervals:
            if union and start <= union[-1][1]:
                union[-1] = (union[-1][0], max(end, union[-1][1]))
            else:
                union.append((start, end))
        if union:
            merged[machine] = tuple(union)
    return merged


def _run_one(case: StudyCase, policy: str, delay: int, draw: int, *, budget: float):
    spec = case.clarification
    deadline = None
    solve_records = []
    no_plan = False
    continuations = {}
    deadline_status = None
    questions = int(policy in {"immediate_question_hold", "shared_work_continuation"})
    plan: tuple[Assignment, ...] = ()
    if policy == "top_interpretation":
        hypothesis = spec.hypotheses[0]
        started = time.perf_counter()
        proof = solve_at(_one_hypothesis(spec, hypothesis, reply=spec.reply_max),
                         spec.reply_max, seconds=budget)
        solve_records.append(time.perf_counter() - started)
        plan = _schedule(proof) if proof.status == "FEASIBLE" else ()
        no_plan = not plan
    elif policy == "robust_schedule":
        conservative = spec.model_dump(mode="json")
        hypothesis = "conservative"
        conservative["hypotheses"] = [hypothesis]
        conservative["unavailable_machines"] = {hypothesis: _merged_outages(spec)}
        conservative_case = ClarificationCase.model_validate(conservative)
        started = time.perf_counter()
        proof = solve_at(conservative_case, spec.reply_max, seconds=budget)
        solve_records.append(time.perf_counter() - started)
        plan = _schedule(proof) if proof.status == "FEASIBLE" else ()
        no_plan = not plan
    elif policy == "shared_work_continuation":
        started = time.perf_counter()
        result = latest_reply(spec, seconds=budget)
        solve_records.append(time.perf_counter() - started)
        deadline_status = result.status
        if result.proof is not None and result.proof.status == "FEASIBLE":
            deadline = result.minute
            plan = tuple(result.proof.common_assignments)
            continuations = result.proof.continuations
        else:
            no_plan = True
    elif policy != "immediate_question_hold":
        raise ValueError(f"unknown clarification policy: {policy}")

    # Policies receive the reported answer, never the evaluator's hypothesis.
    answer = case.observed_answer
    new_event = case.new_event_at
    reply_time = spec.event_time + delay
    cutoff = reply_time
    if policy == "shared_work_continuation" and deadline is not None:
        cutoff = deadline if delay > deadline else spec.horizon
    if policy == "robust_schedule":
        cutoff = spec.horizon
    if new_event is not None:
        cutoff = min(cutoff, new_event)
    issued = tuple(row for row in plan if row.setup_start < cutoff)
    if (policy == "shared_work_continuation" and deadline is not None and delay <= deadline
            and new_event is None and answer in continuations):
        issued += tuple(continuations[answer])
    elif policy == "immediate_question_hold" and answer in spec.hypotheses:
        resumed = _one_hypothesis(spec, answer, reply=reply_time)
        started = time.perf_counter()
        proof = solve_at(resumed, reply_time, seconds=budget)
        solve_records.append(time.perf_counter() - started)
        if proof.status == "FEASIBLE":
            issued += tuple(row for row in _schedule(proof) if row.setup_start >= reply_time)
        else:
            no_plan = True
    if new_event is not None and cutoff == new_event and case.new_event_machines:
        # A newly observed event invalidates the old case; rebuild from the
        # public report and preserve already-started work as fixed history.
        resumed_data = spec.model_dump(mode="json")
        resumed_data["event_time"] = new_event
        resumed_data["reply_min"] = resumed_data["reply_max"] = new_event
        resumed_data["hypotheses"] = ["reported-event"]
        resumed_data["unavailable_machines"] = {
            "reported-event": case.new_event_machines,
        }
        resumed_data["min_productive_minutes"] = None
        resumed_data["snapshot"]["assignments"] = [row.model_dump(mode="json") for row in issued]
        resumed = ClarificationCase.model_validate(resumed_data)
        started = time.perf_counter()
        proof = solve_at(resumed, new_event, seconds=budget)
        solve_records.append(time.perf_counter() - started)
        if proof.status == "FEASIBLE":
            prior = {row.operation_id for row in issued}
            issued += tuple(row for row in _schedule(proof)
                            if row.operation_id not in prior and row.setup_start >= new_event)
        else:
            no_plan = True
    # The hidden label enters only the independent evaluator below.
    truth_id = case.truth["hypothesis"]
    truth_windows = {
        machine: tuple(Window(start=a, end=b) for a, b in windows)
        for machine, windows in case.truth.get("unavailable_machines", {}).items()
    }
    invalid = sum(
        any(row.start < window.end and window.start < row.end
            for window in truth_windows.get(row.machine_id, ()))
        for row in issued
    )
    productive = sum(max(0, min(row.end, reply_time) - row.start) for row in issued)
    state = ResourceState(
        minute=spec.event_time, truth_through=spec.horizon, snapshot=spec.snapshot,
        unavailable_machines=truth_windows, unavailable_workers={}, material_events=(),
        deferred_starts=frozenset(), committed_omissions=None,
    )
    audit = audit_schedule(state, issued)
    row = {
        "case_id": case.case_id, "split": case.split, "reply_draw": draw,
        "policy": policy, "answer": answer, "reply_delay": delay,
        "reply_time": reply_time, "deadline": deadline,
        "deadline_status": deadline_status,
        "stopped_at": cutoff, "invalid_starts": invalid,
        "productive_machine_minutes": productive,
        "weighted_tardiness": audit.weighted_tardiness,
        "deadline_misses": sum(
            op.due is not None and row.end > op.due
            for op in spec.snapshot.operations for row in issued
            if row.operation_id == op.operation_id
        ),
        "questions_asked": questions, "no_plan": no_plan,
        "true_hypothesis_covered": truth_id in spec.hypotheses,
        "hypothesis_coverage": answer != "new_event",
        "compute_seconds": round(sum(solve_records), 9),
    }
    timing = {
        "case_id": case.case_id, "reply_draw": draw, "policy": policy,
        "solve_seconds": sum(solve_records),
    }
    return row, timing


def run_clarification_study(cases, *, seed: int, output: Path) -> Path:
    """Run paired policy draws and save stable outcomes separately from timings."""
    parsed = tuple(case if isinstance(case, StudyCase) else StudyCase.model_validate(case)
                   for case in cases)
    input_hash = hashlib.sha256(json.dumps(
        [case.model_dump(mode="json") for case in parsed], sort_keys=True,
        separators=(",", ":"),
    ).encode()).hexdigest()
    rows, timings = [], []
    for case in parsed:
        if case.split not in {"development", "evaluation"}:
            raise ValueError("study split must be development or evaluation")
        if not case.reply_draws:
            raise ValueError(f"case {case.case_id} has no reply-delay draws")
        for draw in range(len(case.reply_draws)):
            delay = case.reply_draws[draw]
            for policy in POLICIES:
                row, timing = _run_one(case, policy, delay, draw, budget=5.0)
                rows.append({key: value for key, value in row.items() if key != "compute_seconds"})
                timings.append(timing)
    output.mkdir(parents=True, exist_ok=True)
    target = output / "clarification_study.json"
    target.write_text(json.dumps({"schema_version": "clarification-study-v1",
                                  "seed": seed, "input_sha256": input_hash,
                                  "rows": rows, "timings": timings},
                                 indent=2, sort_keys=True) + "\n")
    return target
