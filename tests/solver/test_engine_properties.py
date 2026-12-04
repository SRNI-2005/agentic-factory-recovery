"""Pure-solver property tests (spec §11 Tier 4, DB-free subset)."""
import json
import time
from pathlib import Path

import pytest

from coe.solver.engine import solve

from tests.solver.test_engine_constraints import _fx

ENGINE_SRC = (
    Path(__file__).resolve().parents[2] / "coe" / "solver" / "engine.py"
)


def test_no_database_imports_allowed():
    assert "coe.db" not in ENGINE_SRC.read_text()


def test_deterministic_bytes_same_payload():
    p = _fx("worker_no_overlap")
    # DEVIATION from brief listing: solve_duration_seconds is wall-clock
    # instrumentation required by the committer (spec §4); determinism
    # pins every decision field, so the timing key is excluded.
    a = json.dumps({k: v for k, v in solve(p).items()
                    if k != "solve_duration_seconds"}, sort_keys=True)
    b = json.dumps({k: v for k, v in solve(p).items()
                    if k != "solve_duration_seconds"}, sort_keys=True)
    assert a == b


def test_time_limit_respected_and_status_valid():
    p = _fx("deadline_tardiness")
    p["config"]["time_limit_seconds"] = 0.001
    t0 = time.monotonic()
    sol = solve(p)
    # DEVIATION (hardening E): two-phase budgets carry floors (phase A
    # max(2.0, ...), phase B max(5.0, ...)), so a 1ms request legitimately
    # costs ~7s wall; bound widened from the pre-two-phase <2.0s pin.
    assert time.monotonic() - t0 < 10.0
    assert sol["status"] in ("OPTIMAL", "FEASIBLE", "INFEASIBLE")


def test_normalized_objective_is_ratio():
    p = _fx("deadline_tardiness")
    p["config"]["normalize_objectives"] = True
    sol = solve(p)
    # horizon = 80 (processing dominates); obj = (makespan + tardiness)/H
    assert sol["objective_value"] == pytest.approx(110.0 / 80.0)


def test_span_admits_three_transition_setup_stack():
    """3 single-op jobs, one machine, all-pairs setups of 20: legal optimum
    ends at t=55; the pre-fix span (35) clipped it to false INFEASIBLE."""
    import copy

    q = copy.deepcopy(_fx("worker_no_overlap"))
    q["machines"] = ["M0"]
    third = copy.deepcopy(q["jobs"][0])
    third["job_id"] = "J3"
    third["operations"][0]["operation_id"] = "J3-O1"
    q["jobs"] = q["jobs"][:2] + [third]
    for i, j in enumerate(q["jobs"]):
        j["operations"][0]["alternatives"] = [
            {"machine_id": "M0", "processing_time": 5, "workers": {}}]
        j["family_id"] = ["A", "B", "C"][i]
        j["operations"][0]["frozen"] = None
    rows = [{"machine_id": "M0", "from_family": a, "to_family": b,
             "duration": 20}
            for a in ("A", "B", "C") for b in ("A", "B", "C") if a != b]
    q["setup_times"] = rows
    sol = solve(q)
    assert sol["status"] == "OPTIMAL"
    assert sol["makespan"] == 55


def test_hint_avoids_frozen_occupancy():
    """The greedy warm start must seed busy lists from frozen echoes, else
    it hints live placements into already-executed time (here M1 [0,15))."""
    p = _fx("frozen_respected")
    from coe.solver.engine import _combos, _greedy_plan

    pending = [(j, o) for j in p["jobs"]
               for o in j["operations"] if o["status"] == "PENDING"]
    frozen = [(j, o) for j in p["jobs"] for o in j["operations"]
              if o["status"] != "PENDING" and o.get("frozen")]
    combos = {o["operation_id"]: [
        {"machine": m, "worker": w, "dur": d}
        for m, w, d in _combos(o)] for _, o in pending}
    placements, _ = _greedy_plan(p, pending, combos, frozen)
    live = [h for h in placements if not h.get("is_frozen")]
    assert live, "hint produced no live placements"
    for h in live:
        assert (h["machine_id"] != "M1"
                or h["start"] >= 15), h


def test_relax_phase_feeds_full_model_on_hard_fixture():
    """Behavioral pin (hardening E): the relax-then-repair pipeline stays
    correct end-to-end on a fixture whose phase-A relaxation differs from
    the full model (setups change the optimal order)."""
    q = _fx("setup_enforced")
    sol = solve(q)
    assert sol["status"] == "OPTIMAL" and sol["makespan"] == 12


def test_unknown_still_honest_when_both_phases_starve(monkeypatch):
    """Both phases starve: starved phase A falls back to the greedy hint,
    then phase B starves too and UNKNOWN passes through honestly."""
    from ortools.sat.python import cp_model as cm

    from coe.solver import engine

    class FakeSolver:
        class parameters:
            pass

        def Solve(self, model):
            return cm.UNKNOWN

    monkeypatch.setattr(engine, "CpSolver", FakeSolver)
    r = solve(_fx("worker_no_overlap"))
    assert r["status"] == "UNKNOWN"
    assert [x for x in r["assignments"] if not x["is_frozen"]] == []


def test_normalized_short_circuit_and_weights():
    """normalize=True combos across the three finish() paths: short-circuit
    (H = max(mk,1)), weighted tardiness (per-job beta), and INFEASIBLE."""
    # (a) empty-pending short circuit: H = max(15,1) = 15
    p = _fx("empty_pending")
    p["config"]["normalize_objectives"] = True
    sol = solve(p)
    assert sol["status"] == "OPTIMAL"
    assert sol["objective_value"] == pytest.approx((15 + 5) / 15)

    # (b) per-job tardiness weight rides the normalized ratio: (80+2*30)/80
    p = _fx("deadline_tardiness")
    p["config"]["normalize_objectives"] = True
    p["job_tardiness_weights"] = {"J1": 2.0}
    sol = solve(p)
    assert sol["objective_value"] == pytest.approx((80 + 2 * 30) / 80)

    # (c) full-horizon downtime on the only machine with release pinned to 0:
    # span headroom equals processing exactly, so the op cannot escape [0,H).
    p = _fx("release_time")
    p["jobs"][0]["release_time"] = 0
    p["machine_downtime"] = [{"machine_id": "M0", "from": 0,
                              "until": None, "reason": "FAILURE"}]
    sol = solve(p)
    assert sol["status"] == "INFEASIBLE"
    assert sol["objective_value"] == 0.0


def test_deterministic_time_requires_a_positive_single_worker_budget():
    payload = _fx("worker_no_overlap")
    payload["config"].update(deterministic_time_limit=0.1, num_search_workers=2)
    with pytest.raises(ValueError, match="single search worker"):
        solve(payload)
    payload["config"].update(deterministic_time_limit=float("inf"), num_search_workers=1)
    with pytest.raises(ValueError, match="finite and positive"):
        solve(payload)
    payload["config"]["deterministic_time_limit"] = 0.1
    result = solve(payload)
    assert result["status"] == "OPTIMAL"
