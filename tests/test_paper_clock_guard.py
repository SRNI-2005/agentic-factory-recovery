import json
from copy import deepcopy
from pathlib import Path

import pytest

from coe.agents import graph, safety
from coe.agents.state import RecoveryState
from coe.solver.engine import solve
from docs.paper.clock_guard import enforce_recovery_clock


@pytest.fixture
def payload():
    path = Path(__file__).parent / "solver/fixtures/frozen_respected.json"
    return json.loads(path.read_text())


def test_compile_floors_pending_work_and_preserves_frozen_echoes(
    monkeypatch, payload,
):
    job = deepcopy(payload["jobs"][0])
    job.update(job_id="J2", release_time=70, operations=job["operations"][1:])
    job["operations"][0].update(operation_id="J2-O1", sequence=1)
    payload["jobs"].append(job)
    original_payload = deepcopy(payload)
    state = RecoveryState(instance_name="fx", reference_clock=30)
    compiled = state.model_copy(update={"compiled_payload": payload})

    def compile_without_db(state):
        return compiled

    monkeypatch.setattr(graph, "run_manager_compile", compile_without_db)
    with enforce_recovery_clock(True):
        guarded = graph.run_manager_compile(state).compiled_payload
        assert guarded["paper_min_start"] == 30
        assert [job["release_time"] for job in guarded["jobs"]] == [30, 70]

        solution = solve(guarded)
        assignments = {
            row["operation_id"]: (row["start"], row["is_frozen"])
            for row in solution["assignments"]
        }
        assert assignments == {
            "J1-O1": (0, True), "J1-O2": (30, False), "J2-O1": (70, False),
        }
        assert safety.run_gate(guarded, solution)["passed"]

    assert state.compiled_payload is None
    assert compiled.compiled_payload == original_payload
    assert payload == original_payload
    assert graph.run_manager_compile is compile_without_db


def test_gate_rejects_a_new_early_start_and_keeps_original_checks(payload):
    solution = solve(payload)
    historical, new = solution["assignments"]
    assert historical["start"] == 0 and new["start"] == 15
    marked_payload = dict(payload, paper_min_start=30)
    broken = dict(solution, assignments=[historical, dict(
        new, end=new["end"] + 1, is_frozen=True,
    )])
    original_violations = safety.run_gate(marked_payload, broken)["violations"]
    assert original_violations == ["duration arithmetic violated on J1-O2"]

    with enforce_recovery_clock(True):
        assert safety.run_gate(payload, solution)["passed"]
        result = safety.run_gate(marked_payload, broken)
        assert not result["passed"]
        assert result["violations"][:-1] == original_violations
        violation = result["violations"][-1]
        assert "J1-O2" in violation and "15" in violation and "30" in violation

    assert safety.run_gate(marked_payload, broken)["violations"] == original_violations


def test_context_is_inert_when_disabled_and_restores_bindings_after_error():
    original_compile = graph.run_manager_compile
    original_check = safety.check_solution
    with enforce_recovery_clock(False):
        assert graph.run_manager_compile is original_compile
        assert safety.check_solution is original_check

    with pytest.raises(ValueError, match="reference clock"):
        with enforce_recovery_clock(True):
            graph.run_manager_compile(RecoveryState(instance_name="fx"))

    assert graph.run_manager_compile is original_compile
    assert safety.check_solution is original_check
