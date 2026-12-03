import itertools
import json
from pathlib import Path

import pytest

from coe.research.audit import audit_schedule
from coe.research.cases import Event, ResourceState
from coe.research.repair import build_neighborhood, decode_candidate, encode_qubo, solve_exact
from coe.quantum.schedule import Placement


FIXTURE = Path(__file__).parents[1] / "fixtures/research/repair_cases.json"


def _case():
    raw = json.loads(FIXTURE.read_text())["outage_repair"]
    raw["unavailable_machines"] = {
        machine: tuple(windows) for machine, windows in raw["unavailable_machines"].items()
    }
    raw["material_events"] = tuple(raw["material_events"])
    raw["deferred_starts"] = frozenset(raw["deferred_starts"])
    raw["committed_omissions"] = frozenset(raw["committed_omissions"])
    return ResourceState.model_validate(raw)


def _oracle(neighborhood):
    groups = {}
    for index, assignment in enumerate(neighborhood.index_to_assignment):
        groups.setdefault(assignment.operation_id, []).append(index)
    best = None
    for choice in itertools.product(*(groups[oid] for oid in neighborhood.selected_operations)):
        bits = [0] * len(neighborhood.index_to_assignment)
        for index in choice:
            bits[index] = 1
        try:
            rows = decode_candidate(neighborhood, "".join(map(str, bits)))
        except ValueError:
            continue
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


def test_dependency_aware_releases_successor_while_direct_keeps_it_pinned():
    case = _case()
    direct = build_neighborhood(case, policy="direct_impact", ceiling=64)
    aware = build_neighborhood(case, policy="dependency_aware", ceiling=64)
    assert "a" in direct.selected_operations
    assert "b" not in direct.selected_operations
    assert {"a", "b"} <= set(aware.selected_operations)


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


def test_qubo_legal_material_candidate_fails_independent_full_state_audit():
    case = _case()
    neighborhood = build_neighborhood(case, policy="direct_impact", ceiling=64)
    qubo = encode_qubo(neighborhood)
    by_op = {}
    for i, assignment in enumerate(neighborhood.index_to_assignment):
        by_op.setdefault(assignment.operation_id, []).append(i)
    disrupted = case.model_copy(update={
        "material_events": (Event(event_id="short", kind="material_shortage", at=0, sku="S", quantity=1),),
    })
    for choice in itertools.product(*by_op.values()):
        bits = ["0"] * len(qubo.placements)
        for i in choice:
            bits[i] = "1"
        encoded = "".join(bits)
        if qubo.components(encoded)[1:] != (0, 0):
            continue
        candidate = decode_candidate(neighborhood, encoded)
        if not audit_schedule(disrupted, candidate).valid:
            return
    pytest.fail("expected a QUBO-legal candidate rejected by material audit")
