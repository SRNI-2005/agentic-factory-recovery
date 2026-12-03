import itertools
import json
from pathlib import Path

import pytest

from coe.research.audit import audit_schedule
from coe.research.cases import Event, ResourceState
from coe.research.repair import build_neighborhood, decode_candidate, encode_qubo, solve_exact
from coe.quantum.schedule import Placement


FIXTURE = Path(__file__).parents[1] / "fixtures/research/repair_cases.json"


def _case(name="outage_repair"):
    raw = json.loads(FIXTURE.read_text())[name]
    for resource in ("unavailable_machines", "unavailable_workers"):
        raw[resource] = {key: tuple(windows) for key, windows in raw[resource].items()}
    raw["material_events"] = tuple(raw["material_events"])
    raw["deferred_starts"] = frozenset(raw["deferred_starts"])
    raw["committed_omissions"] = frozenset(raw["committed_omissions"])
    return ResourceState.model_validate(raw)


def _oracle(neighborhood):
    snapshot = neighborhood.state.snapshot
    ops = {op.operation_id: op for op in snapshot.operations}
    frozen_ids = {
        row.operation_id for row in snapshot.assignments
        if row.frozen or ops[row.operation_id].frozen or row.setup_start < neighborhood.state.minute
    }
    groups = {
        oid: tuple(row for row in neighborhood.index_to_assignment if row.operation_id == oid)
        for oid in neighborhood.selected_operations
    }
    best = None
    for choice in itertools.product(*groups.values()):
        rows = []
        for machine in snapshot.machines:
            family = snapshot.machine_initial_families.get(machine)
            for row in sorted(
                (row for row in (*neighborhood.frozen_assignments, *choice) if row.machine_id == machine),
                key=lambda row: (row.start, row.end, row.operation_id),
            ):
                if row.operation_id not in frozen_ids:
                    next_family = ops[row.operation_id].family
                    if row in choice:
                        duration = next((
                            setup.duration for setup in snapshot.setups
                            if (setup.machine_id, setup.from_family, setup.to_family)
                            == (machine, family, next_family)
                        ), 0)
                        row = row.model_copy(update={
                            "setup_start": row.start - duration,
                            "setup_end": row.start,
                            "setup_time": duration,
                        })
                    family = next_family
                rows.append(row)
        audit = audit_schedule(neighborhood.state, rows)
        if audit.valid and (best is None or audit.weighted_tardiness < best):
            best = audit.weighted_tardiness
    return best


def test_restricted_cpsat_matches_enumeration_and_qubo_uses_same_domains():
    neighborhood = build_neighborhood(_case(), policy="direct_impact", ceiling=64)
    exact = solve_exact(neighborhood, seconds=2)
    assert exact.status == "OPTIMAL"
    assert exact.weighted_tardiness == _oracle(neighborhood)
    qubo = encode_qubo(neighborhood)
    assert tuple(Placement(row.operation_id, row.machine_id, row.start)
                 for row in neighborhood.index_to_assignment) == qubo.placements
    assert len(neighborhood.index_to_assignment) == neighborhood.actual_variables
    allowed = {
        (row.operation_id, row.machine_id, row.worker_id, row.start, row.end, row.processing_time)
        for row in neighborhood.index_to_assignment
    }
    assert all((row.operation_id, row.machine_id, row.worker_id, row.start, row.end, row.processing_time) in allowed
               for row in exact.assignments if row.operation_id in neighborhood.selected_operations)


def test_dependency_aware_can_improve_on_direct_impact_at_the_same_ceiling():
    case = _case()
    snapshot = case.snapshot.model_copy(update={
        "assignments": tuple(
            row.model_copy(update={"start": 4, "end": 5, "setup_start": 4, "setup_end": 4})
            if row.operation_id == "b" else row
            for row in case.snapshot.assignments
        ),
    })
    case = case.model_copy(update={"snapshot": snapshot})
    direct = build_neighborhood(case, policy="direct_impact", ceiling=64)
    aware = build_neighborhood(case, policy="dependency_aware", ceiling=64)
    assert direct.selected_operations == ("a",)
    assert {"a", "b"} <= set(aware.selected_operations)
    assert ("M1", 3) not in {(row.machine_id, row.start) for row in direct.index_to_assignment}
    assert ("M1", 3) in {
        (row.machine_id, row.start) for row in aware.index_to_assignment if row.operation_id == "a"
    }
    for neighborhood, optimum in ((direct, 2), (aware, 0)):
        exact = solve_exact(neighborhood, seconds=2)
        assert exact.status == "OPTIMAL"
        assert exact.weighted_tardiness == _oracle(neighborhood) == optimum


def test_completed_work_is_immutable():
    case = _case().model_copy(update={"minute": 3})
    neighborhood = build_neighborhood(case, policy="dependency_aware", ceiling=64)
    assert "a" not in neighborhood.selected_operations
    frozen = {row.operation_id: row for row in neighborhood.frozen_assignments}
    assert frozen["a"].start == 1


def test_mandatory_domain_over_ceiling_is_truthfully_over_budget():
    result = build_neighborhood(_case(), policy="direct_impact", ceiling=1)
    assert result.status == "OVER_BUDGET"
    assert result.actual_variables > result.allowed_variables == 1
    assert result.selected_operations == ("a",)


def test_full_cpsat_reference_keeps_all_movable_operations_beyond_qubo_ceiling():
    neighborhood = build_neighborhood(_case(), policy="full_recovery", ceiling=1)
    assert neighborhood.status == "READY"
    assert set(neighborhood.selected_operations) == {"a", "b", "c"}
    assert neighborhood.actual_variables > neighborhood.allowed_variables
    assert solve_exact(neighborhood, seconds=2).status == "OPTIMAL"


def test_qubo_legal_material_candidate_is_rejected_by_exact_control():
    case = _case()
    snapshot = case.snapshot.model_copy(update={
        "operations": tuple(
            op.model_copy(update={"requirements": case.snapshot.operations[-1].requirements})
            if op.operation_id == "a" else op
            for op in case.snapshot.operations
        ),
    })
    disrupted = case.model_copy(update={
        "snapshot": snapshot,
        "material_events": (Event(event_id="short", kind="material_shortage", at=0, sku="S", quantity=1),),
    })
    neighborhood = build_neighborhood(disrupted, policy="direct_impact", ceiling=64)
    qubo = encode_qubo(neighborhood)
    index = next(i for i, row in enumerate(neighborhood.index_to_assignment)
                 if (row.machine_id, row.start) == ("M2", 0))
    bits = "".join("1" if i == index else "0" for i in range(neighborhood.actual_variables))
    assert qubo.components(bits)[1:] == (0, 0)
    candidate = decode_candidate(neighborhood, bits)
    assert {v.code for v in audit_schedule(disrupted, candidate).violations} == {"MATERIAL_SHORTFALL"}
    assert _oracle(neighborhood) is None
    reference = solve_exact(neighborhood, seconds=2)
    assert reference.status == "INFEASIBLE"
    assert reference.rejected_candidates == neighborhood.actual_variables


def test_pruned_mandatory_domain_fits_ceiling_and_terminal_metadata_is_consistent():
    case = _case()
    ready = build_neighborhood(case, policy="direct_impact", ceiling=2)
    assert ready.status == "READY"
    assert [(row.machine_id, row.start) for row in ready.index_to_assignment] == [
        ("M2", 0), ("M2", 1),
    ]
    over_budget = build_neighborhood(case, policy="direct_impact", ceiling=1)
    assert over_budget.status == "OVER_BUDGET"
    assert over_budget.actual_variables == len(over_budget.placements) == 2
    assert over_budget.frozen_assignments == ready.frozen_assignments
    with pytest.raises(ValueError, match="OVER_BUDGET"):
        encode_qubo(over_budget)


@pytest.mark.parametrize("policy,operation", [("direct_impact", "a"), ("full_recovery", "b")])
def test_empty_required_domain_is_proven_infeasible(policy, operation):
    case = _case()
    snapshot = case.snapshot.model_copy(update={
        "operations": tuple(
            op.model_copy(update={"release": case.snapshot.horizon})
            if op.operation_id == operation else op
            for op in case.snapshot.operations
        ),
    })
    neighborhood = build_neighborhood(case.model_copy(update={"snapshot": snapshot}),
                                      policy=policy, ceiling=2)
    assert neighborhood.status == "INFEASIBLE"
    assert neighborhood.actual_variables == len(neighborhood.index_to_assignment)
    with pytest.raises(ValueError, match="INFEASIBLE"):
        encode_qubo(neighborhood)
    assert solve_exact(neighborhood, seconds=0).status == "INFEASIBLE"


def test_zero_budget_returns_before_building_full_model(monkeypatch):
    neighborhood = build_neighborhood(_case(), policy="full_recovery", ceiling=1)

    def unexpected_model():
        pytest.fail("zero budget must stop before model construction")

    monkeypatch.setattr("coe.research.repair.cp_model.CpModel", unexpected_model)
    reference = solve_exact(neighborhood, seconds=0)
    assert reference.status == "UNKNOWN"
    assert reference.solve_seconds == reference.validation_seconds == 0


def test_exact_reference_separates_drift_and_timing():
    neighborhood = build_neighborhood(_case(), policy="direct_impact", ceiling=2)
    reference = solve_exact(neighborhood, seconds=2)
    incumbent = {row.operation_id: row for row in neighborhood.state.snapshot.assignments}
    assert reference.status == "OPTIMAL"
    assert reference.operations_moved == reference.machine_reassignments == 1
    assert reference.total_absolute_start_shift == sum(
        abs(row.start - incumbent[row.operation_id].start) for row in reference.assignments
    )
    assert reference.preparation_seconds > 0
    assert reference.solve_seconds > 0
    assert reference.validation_seconds > 0
    assert reference.seconds >= (
        reference.preparation_seconds + reference.solve_seconds + reference.validation_seconds
    )


@pytest.mark.parametrize("policy", ["direct_impact", "dependency_aware", "full_recovery"])
def test_setup_only_outage_and_saved_seed_allow_the_true_optimum(policy):
    case = _case("setup_outage")
    neighborhood = build_neighborhood(case, policy=policy, ceiling=64)
    assert "a" in neighborhood.selected_operations
    reference = solve_exact(neighborhood, seconds=2)
    assert reference.status == "OPTIMAL"
    assert reference.weighted_tardiness == _oracle(neighborhood) == 8
    rows = {row.operation_id: row for row in reference.assignments}
    assert rows["historic"] == case.snapshot.assignments[0]
    assert rows["a"].machine_id == "M2"
    assert rows["a"].worker_id == "W2"
    assert (rows["a"].setup_start, rows["a"].start, rows["a"].end) == (1, 2, 4)


def test_full_model_construction_consumes_the_shared_deadline(monkeypatch):
    from types import SimpleNamespace

    from coe.research import repair

    neighborhood = build_neighborhood(_case(), policy="full_recovery", ceiling=1)
    make_model = repair.cp_model.CpModel
    now = 0.0
    variables = 0

    def make_slow_model():
        model = make_model()
        add_variable = model.NewBoolVar

        def slow_variable(name):
            nonlocal now, variables
            now += 1.0
            variables += 1
            return add_variable(name)

        model.NewBoolVar = slow_variable
        return model

    monkeypatch.setattr(repair, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(repair.cp_model, "CpModel", make_slow_model)
    reference = solve_exact(neighborhood, seconds=0.5)
    assert reference.status == "UNKNOWN"
    assert variables == 1
    assert reference.preparation_seconds == 1
    assert reference.solve_seconds == reference.validation_seconds == 0
