from pathlib import Path

import pytest

from coe.research.audit import audit_schedule
from coe.research.cases import Event, Requirement, Setup, load_cases, state_at
from coe.solver.invariants import check_solution

ROOT = Path(__file__).parents[2]
CORPUS = ROOT / "data/corpus/phase5-v1"


def _case(case_id, split="development"):
    return next(c for c in load_cases(CORPUS, split=split) if c.case_id == case_id)


def _scheduled(row, start, *, machine=None, setup=0):
    return row.model_copy(update={
        "machine_id": machine or row.machine_id,
        "start": start,
        "end": start + row.processing_time,
        "setup_start": start - setup,
        "setup_end": start,
        "setup_time": setup,
    })


def _snapshot(case, **fields):
    return case.model_copy(update={"snapshot": case.snapshot.model_copy(update=fields)})


def test_independent_audit_rejects_wrong_m2_when_truth_is_m3_outage():
    case = _case("smoke-m3-m2")
    commit_minute = case.public_case.observations[0].reveal_at
    assert commit_minute == 0
    incumbent = case.snapshot.assignments[0]
    wrong = _scheduled(incumbent, 10, machine="M3")
    correct = _scheduled(wrong, 10, machine="M2")
    operation = case.snapshot.operations[0]

    def payload(stripped):
        # Ingested FAILURE marks the reported machine FAILED, so the
        # production payload strips it and its alternatives and windows.
        return {
            "machines": [machine for machine in case.snapshot.machines if machine != stripped],
            "failed_machines": [stripped],
            "machine_downtime": [],
            "jobs": [{"job_id": operation.job_id, "operations": [{
                "operation_id": operation.operation_id,
                "sequence": operation.sequence,
                "status": "PENDING",
                "frozen": None,
                "alternatives": [
                    row.model_dump() for row in operation.alternatives if row.machine_id != stripped
                ],
            }]}],
        }

    wrong_solution = {"assignments": [wrong.model_dump()]}
    assert check_solution(payload("M2"), wrong_solution) == []
    state = state_at(case, commit_minute)
    result = audit_schedule(state, [wrong])
    assert [(v.code, v.resource_id) for v in result.violations] == [("MACHINE_UNAVAILABLE", "M3")]
    assert check_solution(payload("M3"), wrong_solution)
    assert check_solution(payload("M3"), {"assignments": [correct.model_dump()]}) == []
    assert audit_schedule(state, [correct]).valid


def test_receipt_can_supply_same_minute_consumption_but_only_when_known():
    case = _case("smoke-receipt-boundary")
    assignments = case.snapshot.assignments
    preannouncement = audit_schedule(state_at(case, 4), assignments)
    assert "MATERIAL_SHORTFALL" in {v.code for v in preannouncement.violations}
    result = audit_schedule(state_at(case, 5), assignments)
    assert result.valid
    assert result.material_balances["RESIN"] == 0


@pytest.mark.parametrize("case_id,code", [
    ("smoke-contention", "MACHINE_OVERLAP"),
    ("smoke-contention", "WORKER_OVERLAP"),
    ("smoke-precedence", "PRECEDENCE"),
])
def test_overlap_and_precedence_are_checked_independently(case_id, code):
    case = _case(case_id)
    result = audit_schedule(state_at(case, 0), case.snapshot.assignments)
    assert code in {v.code for v in result.violations}


@pytest.mark.parametrize("kind,end", [("worker_absent", 20), ("worker_absent", None)])
def test_early_worker_return_changes_audit_at_half_open_boundary(kind, end):
    case = _case("smoke-worker-return")
    absent, returned = case.events
    case = case.model_copy(update={"events": (absent.model_copy(update={"end": end}), returned)})
    assignments = case.snapshot.assignments
    before_return = audit_schedule(state_at(case, 9), assignments)
    assert {v.code for v in before_return.violations} == {"WORKER_UNAVAILABLE"}
    assert audit_schedule(state_at(case, 10), assignments).valid


def test_restore_closes_machine_outage_and_checks_setup_as_occupancy():
    case = _case("smoke-m3-m2")
    outage = case.events[0]
    restore = Event(event_id="m3-restored", kind="machine_up", at=10, resource_id="M3")
    future_down = Event(event_id="m3-future", kind="machine_down", at=30, known_at=9, resource_id="M3", start=30, end=40)
    case = case.model_copy(update={"events": (outage, restore, future_down)})
    case = _snapshot(
        case,
        assignments=(_scheduled(case.snapshot.assignments[0], 12, machine="M3", setup=2),),
        setups=(Setup(machine_id="M3", from_family=None, to_family="A", duration=2),),
    )
    candidate = case.snapshot.assignments[0]
    state = state_at(case, 10)
    assert [(w.start, w.end) for w in state.unavailable_machines["M3"]] == [(5, 10), (30, 40)]
    assert audit_schedule(state, [candidate]).valid
    before_restore = audit_schedule(state_at(case, 9), [candidate])
    assert {"SETUP_UNAVAILABLE", "MACHINE_UNAVAILABLE"} <= {v.code for v in before_restore.violations}
    assert "SETUP_UNAVAILABLE" in {
        v.code for v in audit_schedule(state, [_scheduled(candidate, 11, setup=2)]).violations
    }


def test_hindsight_reports_disruption_starting_mid_processing_without_changing_freeze_boundary():
    case = _case("smoke-m3-m2")
    candidate = _scheduled(case.snapshot.assignments[0], 3, machine="M3")
    unannounced = case.events[0].model_copy(update={"known_at": None})
    case = case.model_copy(update={"events": (unannounced,)})
    assert audit_schedule(state_at(case, 0), [candidate]).valid
    state = state_at(case, 0, truth_through=case.snapshot.horizon)
    assert {v.code for v in audit_schedule(state, [candidate]).violations} == {"MACHINE_UNAVAILABLE"}


def test_started_incumbent_includes_setup_occupancy_and_drifts_even_without_flags():
    case = _case("smoke-worker-return")
    original = _scheduled(case.snapshot.assignments[0], 12, setup=2)
    case = _snapshot(
        case,
        assignments=(original,),
        setups=(Setup(machine_id="M1", from_family=None, to_family="A", duration=2),),
    )
    changed = original.model_copy(update={"setup_start": 12, "setup_time": 0})
    assert audit_schedule(state_at(case, 10), [original]).valid  # starts exactly at clock
    result = audit_schedule(state_at(case, 11), [changed])
    assert "FROZEN_DRIFT" in {v.code for v in result.violations}
    assert audit_schedule(state_at(case, 11), []).missing_operations == (original.operation_id,)


def test_selected_machine_initial_family_and_subsequent_setup_are_required():
    case = _case("dev-ambiguous-defer")
    first, second = case.snapshot.assignments
    first = _scheduled(first, 3, machine="M2", setup=3).model_copy(update={"processing_time": 8, "end": 11})
    second = _scheduled(second, 15, setup=4)
    case = _snapshot(
        case,
        machine_initial_families={"M2": "SEED"},
        setups=(
            Setup(machine_id="M2", from_family="SEED", to_family="A", duration=3),
            Setup(machine_id="M2", from_family="A", to_family="B", duration=4),
        ),
    )
    state = state_at(case, 0)
    assert audit_schedule(state, [second, first]).valid
    assert "SETUP_DURATION" in {
        v.code for v in audit_schedule(state, [_scheduled(second, 15, setup=0), first]).violations
    }


def test_only_adjudicated_deferral_allows_omitting_an_unstarted_suffix():
    case = _case("smoke-precedence")
    first, second = sorted(case.snapshot.operations, key=lambda op: op.sequence)
    rows = {a.operation_id: a for a in case.snapshot.assignments}
    first_row = _scheduled(rows[first.operation_id], 20)
    second_row = _scheduled(rows[second.operation_id], 30)
    case = _snapshot(case, assignments=(first_row, second_row))
    defer = Event(event_id="defer-first", kind="defer", at=5, operation_id=first.operation_id)
    case = case.model_copy(update={"events": (defer,)})

    early = audit_schedule(state_at(case, 4), [])
    assert set(early.missing_operations) == {first.operation_id, second.operation_id}
    authorized = audit_schedule(state_at(case, 5), [])
    assert authorized.valid
    assert set(authorized.deferred_operations) == {first.operation_id, second.operation_id}
    assert not authorized.missing_operations
    hole = audit_schedule(state_at(case, 5), [second_row])
    assert hole.missing_operations == (first.operation_id,)
    assert not hole.deferred_operations
    started = audit_schedule(state_at(case, 21), [second_row])
    assert started.missing_operations == (first.operation_id,)


def test_immutable_history_consumes_physical_stock_once_even_when_frozen():
    case = _case("eval-ambiguity-restoration", "evaluation")
    first, second = case.snapshot.operations
    first = first.model_copy(update={"requirements": (Requirement(sku="RESIN", quantity=1),)})
    case = _snapshot(case, operations=(first, second))
    frozen_echo, later = case.snapshot.assignments
    candidate = (frozen_echo.model_copy(update={"frozen": True}), later)
    result = audit_schedule(state_at(case, 12), candidate)
    assert result.valid
    assert result.material_balances == {"RESIN": 1}
    forged = _scheduled(later, 10).model_copy(update={"frozen": True})
    result = audit_schedule(state_at(case, 0), [candidate[0], forged])
    assert "MATERIAL_SHORTFALL" in {v.code for v in result.violations}
    assert "FROZEN_DRIFT" not in {v.code for v in result.violations}


def test_weighted_tardiness_score_uses_job_end_and_counts_moved_operations():
    case = _case("eval-ambiguity-restoration", "evaluation")
    first, second = case.snapshot.operations
    second = second.model_copy(update={"due": 15, "weight": 3})
    case = _snapshot(case, operations=(first, second))
    assignments = (case.snapshot.assignments[0], _scheduled(case.snapshot.assignments[1], 20))
    result = audit_schedule(state_at(case, 12), assignments)
    assert result.valid
    assert result.weighted_tardiness == 33
    assert result.operations_moved == 1


def test_effective_outage_counts_before_its_late_announcement():
    case = _case("smoke-m3-m2")
    delayed = case.events[0].model_copy(update={"known_at": 12})
    case = case.model_copy(update={"events": (delayed,)})
    candidate = _scheduled(case.snapshot.assignments[0], 6, machine="M3")
    assert audit_schedule(state_at(case, 4), [candidate]).valid
    result = audit_schedule(state_at(case, 5), [candidate])
    assert {violation.code for violation in result.violations} == {"MACHINE_UNAVAILABLE"}


def test_material_loss_causes_shortfall_and_announced_restock_recovers():
    case = _case("eval-material-loss", "evaluation")
    shortage, receipt = case.events
    assert [(event.kind, event.sku, event.quantity) for event in case.events] == [
        ("material_shortage", "RESIN", 2), ("receipt", "RESIN", 2),
    ]
    assert [obs.truth_event_id for obs in case.public_case.observations] == [shortage.event_id, receipt.event_id]
    incumbent = case.snapshot.assignments[0]
    assert audit_schedule(state_at(case, 2), [incumbent]).valid
    rejected = audit_schedule(state_at(case, 3), [incumbent])
    assert [(v.code, v.resource_id) for v in rejected.violations] == [("MATERIAL_SHORTFALL", "RESIN")]
    candidate = _scheduled(incumbent, 12)
    recovered = audit_schedule(state_at(case, 6), [candidate])
    assert recovered.valid
    assert recovered.material_balances["RESIN"] == 0


def test_material_loss_receipt_and_consumption_net_at_one_minute():
    case = _case("eval-material-loss", "evaluation")
    shortage, receipt = case.events
    coincident_loss = shortage.model_copy(update={"at": 12, "known_at": 3})
    larger_receipt = receipt.model_copy(update={"quantity": 4})
    case = _snapshot(case, capacities={"RESIN": 3})
    case = case.model_copy(update={"events": (coincident_loss, larger_receipt)})
    candidate = _scheduled(case.snapshot.assignments[0], 12)
    result = audit_schedule(state_at(case, 6), [candidate])
    assert result.valid
    # No sequential ordering of the three deltas stays within [0, 3].
    assert result.material_balances["RESIN"] == 2


def test_all_evaluation_incumbents_are_feasible_without_disruptions():
    for case in load_cases(CORPUS, split="evaluation"):
        initial = case.model_copy(update={"events": ()})
        result = audit_schedule(state_at(initial, 0), initial.snapshot.assignments)
        assert result.valid, (case.case_id, result.violations)


def test_persisted_omissions_are_distinct_from_missing_and_authorized_deferrals():
    case = _case("dev-ambiguous-defer")
    a, b = case.snapshot.assignments
    state = state_at(case, 0, committed_omissions={a.operation_id, b.operation_id})
    result = audit_schedule(state, [])
    assert result.committed_omissions == (a.operation_id, b.operation_id)
    assert result.deferred_operations == (b.operation_id,)
    assert result.missing_operations == ()
    assert [(v.code, v.operation_id) for v in result.violations] == [
        ("UNSUPPORTED_COMMITTED_OMISSION", a.operation_id),
    ]
    missing = audit_schedule(state_at(case, 0), [])
    assert missing.missing_operations == (a.operation_id,)
    assert missing.committed_omissions == ()
    persisted_without_status = audit_schedule(state_at(case, 0, committed_omissions=()), [])
    assert persisted_without_status.missing_operations == (a.operation_id, b.operation_id)
    assert persisted_without_status.deferred_operations == ()


def test_persisted_omission_cannot_reference_an_unknown_or_assigned_operation():
    case = _case("dev-ambiguous-defer")
    with pytest.raises(ValueError, match="unknown committed omission"):
        state_at(case, 0, committed_omissions={"no-such-id"})
    state = state_at(case, 0, committed_omissions={case.snapshot.assignments[0].operation_id})
    result = audit_schedule(state, case.snapshot.assignments)
    assert {v.code for v in result.violations} == {"COMMITTED_OMISSION_ASSIGNED"}
    assert result.committed_omissions == ()
