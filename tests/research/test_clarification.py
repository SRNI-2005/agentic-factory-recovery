import itertools
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import coe.research.clarification as clarification
from coe.research.audit import audit_schedule
from coe.research.cases import Assignment, Requirement, ResourceState, Snapshot, Window
from coe.research.clarification import ClarificationCase, latest_reply, solve_at


FIXTURE = Path(__file__).parents[1] / "fixtures/research/clarification_cases.json"


def _case(name):
    return ClarificationCase.model_validate(json.loads(FIXTURE.read_text())[name])


def _exhaustive(case, reply):
    """Enumerate placements minute by minute and compare audit-approved prefixes."""
    snapshot = case.snapshot
    frozen_ops = {op.operation_id for op in snapshot.operations if op.frozen}
    fixed = {row.operation_id: row for row in snapshot.assignments
             if row.frozen or row.setup_start < case.event_time or row.operation_id in frozen_ops}
    options = []
    for op in snapshot.operations:
        if op.operation_id in fixed:
            options.append([fixed[op.operation_id]])
            continue
        options.append([
            Assignment(
                operation_id=op.operation_id, job_id=op.job_id, machine_id=alt.machine_id,
                worker_id=worker, start=start, end=start + duration, processing_time=duration,
                setup_start=setup_start, setup_end=start, setup_time=start - setup_start,
            )
            for alt in op.alternatives
            for worker, duration in (alt.workers or {None: alt.processing_time}).items()
            for start in range(max(case.event_time, op.release), case.horizon - duration + 1)
            for setup_start in range(case.event_time, start + 1)
        ])
    prefixes = []
    for hypothesis in case.hypotheses:
        state = ResourceState(
            minute=case.event_time, truth_through=case.horizon, snapshot=snapshot,
            unavailable_machines={
                machine: tuple(Window(start=start, end=end) for start, end in windows)
                for machine, windows in case.unavailable_machines[hypothesis].items()
            },
            unavailable_workers={}, material_events=(), deferred_starts=frozenset(),
            committed_omissions=frozenset(),
        )
        feasible = set()
        for rows in itertools.product(*options):
            productive = sum(
                min(row.end, reply) - row.start for row in rows
                if row.operation_id not in fixed and row.start < reply
            )
            if productive < (case.min_productive_minutes or 0):
                continue
            result = audit_schedule(state, rows)
            if result.valid and result.weighted_tardiness <= case.max_weighted_tardiness:
                feasible.add(tuple(
                    (row.operation_id, row.machine_id, row.worker_id, row.setup_start, row.start, row.end)
                    for row in rows if row.setup_start < reply
                ))
        prefixes.append(feasible)
    return bool(set.intersection(*prefixes))


@pytest.mark.parametrize(("name", "latest"), [
    ("useful_prefix", 3), ("branch_machine_down", 1), ("zero_prefix", None),
    ("setup_crossing", 2), ("worker_sequence", 4),
])
def test_cp_sat_agrees_with_exhaustive_oracle_at_every_reply(name, latest):
    case = _case(name)
    feasible = []
    for reply in range(case.reply_min, case.reply_max + 1):
        proof = solve_at(case, reply, seconds=2)
        expected = _exhaustive(case, reply)
        assert proof.status == ("FEASIBLE" if expected else "INFEASIBLE"), reply
        if expected:
            feasible.append(reply)
    assert max(feasible, default=None) == latest
    deadline = latest_reply(case, seconds=2)
    assert deadline.status == ("PROVEN" if feasible else "NO_FEASIBLE_TIME")
    assert deadline.minute == latest


def test_processing_crossing_reply_keeps_its_original_assignment():
    proof = solve_at(_case("useful_prefix"), 1, seconds=2)
    row, = proof.common_assignments
    assert (row.operation_id, row.start, row.end) == ("cross", 0, 2)
    assert all(not continuation for continuation in proof.continuations.values())


def test_setup_crossing_reply_keeps_its_assignment_and_reply_minute_can_branch():
    proof = solve_at(_case("setup_crossing"), 2, seconds=2)
    row, = proof.common_assignments
    assert (row.operation_id, row.setup_start, row.start, row.end) == ("prepare", 1, 3, 5)
    left, = proof.continuations["left"]
    right, = proof.continuations["right"]
    assert (left.machine_id, right.machine_id, left.setup_start, right.setup_start) == ("M2", "M3", 2, 2)


def test_workers_use_worker_specific_duration_and_remain_available_during_setup():
    proof = solve_at(_case("worker_sequence"), 4, seconds=2)
    running, following = proof.common_assignments
    assert (running.start, running.end) == (0, 2)
    assert (following.worker_id, following.setup_start, following.start, following.end) == ("W", 1, 2, 4)
    assert all(rows[0].start == 4 for rows in proof.continuations.values())
    assert proof.tardiness == {"left": 2, "right": 2}


def test_unknown_later_reply_leaves_feasible_reply_as_lower_bound(monkeypatch):
    clock = SimpleNamespace(now=20.0)
    monkeypatch.setattr(clarification, "time", SimpleNamespace(monotonic=lambda: clock.now))
    cutoffs = []

    def candidate(case, minute, *, fixed, end):
        cutoffs.append(end)
        clock.now += 0.25
        return clarification.PrefixProof(status="UNKNOWN" if minute == 2 else "FEASIBLE")

    monkeypatch.setattr(clarification, "_solve_at", candidate)
    result = latest_reply(_case("unknown_later"), seconds=1)
    assert (result.status, result.minute) == ("LOWER_BOUND", 1)
    assert cutoffs == [21.0, 21.0]


def test_unknown_without_feasible_reply_preserves_uncertainty(monkeypatch):
    monkeypatch.setattr(
        clarification, "_solve_at",
        lambda case, minute, *, fixed, end: clarification.PrefixProof(
            status="UNKNOWN" if minute == 1 else "INFEASIBLE",
        ),
    )
    assert latest_reply(_case("unknown_later"), seconds=1).status == "UNKNOWN"


def test_rejects_unmodeled_material_constraints():
    case = _case("useful_prefix")
    op, = case.snapshot.operations
    snapshot = case.snapshot.model_copy(update={
        "operations": (op.model_copy(update={"requirements": (Requirement(sku="S", quantity=1),)}),),
    })
    with pytest.raises(ValueError, match="material"):
        solve_at(case.model_copy(update={"snapshot": snapshot}), 0, seconds=1)


def test_rejects_reply_range_before_event():
    raw = _case("setup_crossing").model_dump()
    with pytest.raises(ValueError, match="reply range"):
        ClarificationCase.model_validate({**raw, "reply_min": 0})


def test_zero_budget_cannot_prove_infeasibility():
    case = _case("zero_prefix")
    assert solve_at(case, 3, seconds=0).status == "UNKNOWN"
    assert latest_reply(case, seconds=0).status == "UNKNOWN"


def test_sequence_dependent_setup_occupies_machine_and_crosses_reply():
    raw = {
        "event_time": 0, "reply_min": 2, "reply_max": 3, "horizon": 4,
        "max_weighted_tardiness": 0, "hypotheses": ["left", "right"],
        "unavailable_machines": {"left": {}, "right": {}},
        "snapshot": {
            "horizon": 4, "machines": ["M1"], "workers": [], "assignments": [],
            "setups": [{"machine_id": "M1", "from_family": "A", "to_family": "B", "duration": 2}],
            "operations": [
                {"operation_id": "first", "job_id": "J", "sequence": 1, "family": "A",
                 "alternatives": [{"machine_id": "M1", "processing_time": 1}]},
                {"operation_id": "second", "job_id": "J", "sequence": 2, "family": "B",
                 "alternatives": [{"machine_id": "M1", "processing_time": 1}]},
            ],
        },
    }
    case = ClarificationCase.model_validate(raw)
    proof = solve_at(case, 2, seconds=2)
    assert proof.status == "FEASIBLE"
    first, second = proof.common_assignments
    assert (first.start, first.end, second.setup_start, second.start, second.end) == (0, 1, 1, 3, 4)
    assert _exhaustive(case, 2)

    # Overlapping outage reports block only setup minutes in the forced schedule.
    raw["unavailable_machines"]["right"]["M1"] = [[1, 3], [2, 3]]
    case = ClarificationCase.model_validate(raw)
    assert solve_at(case, 2, seconds=2).status == "INFEASIBLE"
    assert not _exhaustive(case, 2)


def test_fixed_work_cannot_be_reassigned_during_an_outage():
    case = _case("worker_sequence")
    raw = case.model_dump()
    raw["unavailable_machines"]["right"]["M1"] = [[1, 2]]
    case = ClarificationCase.model_validate(raw)
    assert solve_at(case, 2, seconds=2).status == "INFEASIBLE"
    assert not _exhaustive(case, 2)


@pytest.mark.parametrize("stage", ["solve", "extract", "audit"])
@pytest.mark.parametrize("scan", [False, True])
def test_valid_candidate_finishing_after_cutoff_is_unknown(monkeypatch, stage, scan):
    clock = SimpleNamespace(now=20.0)
    monkeypatch.setattr(clarification, "time", SimpleNamespace(monotonic=lambda: clock.now))
    owner, method = {
        "solve": (clarification.cp_model.CpSolver, "Solve"),
        "extract": (clarification, "_read_slot"),
        "audit": (clarification, "audit_schedule"),
    }[stage]
    original = getattr(owner, method)

    def complete_late(*args, **kwargs):
        result = original(*args, **kwargs)
        clock.now = 21.25
        return result

    monkeypatch.setattr(owner, method, complete_late)
    case = _case("unknown_later")
    if scan:
        result = latest_reply(case, seconds=1)
        assert result.status == "UNKNOWN"
        assert result.minute is None
        assert result.proof is None
    else:
        proof = solve_at(case, 2, seconds=1)
        assert proof.status == "UNKNOWN"
        assert not proof.continuations


def test_infeasibility_finishing_after_cutoff_is_unknown(monkeypatch):
    clock = SimpleNamespace(now=20.0)
    monkeypatch.setattr(clarification, "time", SimpleNamespace(monotonic=lambda: clock.now))
    original = clarification.cp_model.CpSolver.Solve

    def complete_late(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result == clarification.cp_model.INFEASIBLE
        clock.now = 21.25
        return result

    monkeypatch.setattr(clarification.cp_model.CpSolver, "Solve", complete_late)
    assert latest_reply(_case("zero_prefix"), seconds=1).status == "UNKNOWN"
