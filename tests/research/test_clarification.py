import json
from pathlib import Path

import pytest

from coe.research.clarification import ClarificationCase, latest_reply, solve_at
import coe.research.clarification as clarification
from coe.research.cases import Assignment, Operation, Snapshot, Alternative


FIXTURE = Path(__file__).parents[1] / "fixtures/research/clarification_cases.json"


def _case(name):
    raw = json.loads(FIXTURE.read_text())[name]
    snapshot = Snapshot.model_validate(raw["snapshot"])
    return ClarificationCase.model_validate({**raw, "snapshot": snapshot})


def test_prefix_and_boundary_crossing_are_shared_only_when_action_starts_before_reply():
    case = _case("useful_prefix")
    proof = solve_at(case, 2, seconds=2)
    assert proof.status == "FEASIBLE"
    assert proof.common_assignments
    assert all(p.start >= 2 for rows in proof.continuations.values() for p in rows if p.operation_id == "cross")


def test_machine_unavailable_in_one_hypothesis_forces_common_action_elsewhere():
    proof = solve_at(_case("branch_machine_down"), 1, seconds=2)
    assert proof.status == "FEASIBLE"
    assert proof.common_assignments[0].machine_id == "M2"


def test_zero_work_prefix_requires_minimum_productivity_when_requested():
    proof = solve_at(_case("zero_prefix"), 3, seconds=2)
    assert proof.status == "INFEASIBLE"


def test_unknown_after_feasible_reply_is_only_a_lower_bound(monkeypatch):
    case = _case("unknown_later")
    monkeypatch.setattr(clarification, "solve_at", lambda case, minute, *, seconds:
        clarification.PrefixProof(status="UNKNOWN") if minute == 2 else
        clarification.PrefixProof(status="FEASIBLE"))
    result = latest_reply(case, seconds=1)
    assert result.status == "LOWER_BOUND"
    assert result.minute == 1


def test_rejects_worker_and_material_constraints_that_model_cannot_represent():
    case = _case("useful_prefix")
    op = case.snapshot.operations[0].model_copy(update={"requirements": ()})
    # Explicit unsupported representation must not be silently ignored.
    alt = op.alternatives[0].model_copy(update={"workers": {"W1": 1}})
    unsupported = case.model_copy(update={"snapshot": case.snapshot.model_copy(update={"workers": ("W1",), "operations": (op.model_copy(update={"alternatives": (alt,)}),)})})
    with pytest.raises(ValueError, match="workers"):
        solve_at(unsupported, 0, seconds=1)
