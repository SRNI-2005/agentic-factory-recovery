from itertools import product
from pathlib import Path

import pytest

from coe.quantum.fixture import load_fixture
from coe.quantum.qubo import Polynomial, Qubo, build_qubo
from coe.quantum.reference import solve_reference
from coe.quantum.schedule import Placement, enumerate_schedules, score_schedule
from coe.quantum import calibration


MICRO = Path("tests/fixtures/quantum/micro_instance.json")
BRUTE = Path("tests/fixtures/quantum/brute_force.json")


def _qubo(path=MICRO):
    fixture = load_fixture(path)
    return fixture, build_qubo(fixture, horizon=2, ceiling=24)


def _exhaust(qubo, p_sum, p_pair):
    rows = [(*qubo.components(bits), qubo.energy(bits, p_sum, p_pair))
            for bits in product((0, 1), repeat=len(qubo.placements))]
    result = []
    for feasible in (True, False):
        values = [row[3] for row in rows if ((row[1] == row[2] == 0) == feasible)]
        best = min(values) if values else None
        result.extend((best, values.count(best) if best is not None else 0))
    return tuple(result)


def _bits_for_schedule(qubo, schedule):
    selected = {(p.operation_id, p.machine_id, p.start) for p in schedule}
    return tuple(int((p.operation_id, p.machine_id, p.start) in selected)
                 for p in qubo.placements)


def test_grid_strict_separation():
    _, qubo = _qubo()
    result = calibration.calibrate(qubo)
    assert len(result.grid) == 16
    assert [(row.sum_multiplier, row.pair_multiplier) for row in result.grid] == [
        (s, p) for s in (1, 2, 4, 8) for p in (1, 2, 4, 8)]
    chosen = next(row for row in result.grid
                  if (row.sum_multiplier, row.pair_multiplier) == result.selected)
    assert chosen.best_feasible < chosen.best_infeasible
    qualifying = [row for row in result.grid
                  if row.best_feasible is not None and row.best_infeasible is not None
                  and row.best_feasible < row.best_infeasible]
    qualifying.sort(key=lambda row: (row.sum_multiplier + row.pair_multiplier,
                                     row.sum_multiplier))
    assert result.selected == (qualifying[0].sum_multiplier, qualifying[0].pair_multiplier)
    assert result.method == "enumeration"


def test_grid_matches_independent_exhaustion():
    _, qubo = _qubo(BRUTE)
    result = calibration.calibrate(qubo)
    for row in result.grid:
        assert (row.best_feasible, row.feasible_count, row.best_infeasible,
                row.infeasible_count) == _exhaust(qubo, row.p_sum, row.p_pair)


def test_grid_no_separation():
    q = Qubo((Placement("A", "M", 0),), Polynomial({}),
             Polynomial({}, constant=1), Polynomial({}))
    with pytest.raises(ValueError, match="4x4.*separation"):
        calibration.calibrate(q)


def test_branch_and_bound_matches_exhaustion_including_ties():
    _, qubo = _qubo(BRUTE)
    for p_sum, p_pair in ((1, 1), (2, 3), (4, 4)):
        assert calibration._branch_and_bound(qubo, p_sum, p_pair) == _exhaust(
            qubo, p_sum, p_pair)


@pytest.mark.parametrize(("width", "method"), [(24, "enumeration"), (25, "branch_and_bound")])
def test_dispatch_at_width_boundary(monkeypatch, width, method):
    q = Qubo(tuple(Placement(str(i), "M", 0) for i in range(width)),
             Polynomial({}), Polynomial({}, constant=1), Polynomial({}))
    calls = []
    def fake(*args):
        calls.append(1)
        return None, 0, None, 0
    monkeypatch.setattr(calibration, "_enumerate_grid", lambda q, base: calls.append(1) or [
        (s, p, base * s, base * p, (None, 0, None, 0))
        for s in calibration.PENALTY_MULTIPLIERS
        for p in calibration.PENALTY_MULTIPLIERS])
    monkeypatch.setattr(calibration, "_branch_and_bound", fake)
    with pytest.raises(ValueError):
        calibration.calibrate(q)
    assert len(calls) == (1 if width == 24 else 16)
    assert calibration._method(width) == method


def test_all_zero_objective_base_is_one():
    q = Qubo((Placement("A", "M", 0),), Polynomial({}),
             Polynomial({}, constant=1), Polynomial({}))
    with pytest.raises(ValueError):
        calibration.calibrate(q)
    assert calibration._base(q) == 1


def test_calibrated_ground_states_match_reference_and_score():
    fixture, qubo = _qubo()
    result = calibration.calibrate(qubo)
    row = next(row for row in result.grid if (row.sum_multiplier, row.pair_multiplier) == result.selected)
    reference = solve_reference(fixture, seed=42)
    optimum = min(qubo.energy(bits, result.p_sum, result.p_pair)
                  for bits in product((0, 1), repeat=len(qubo.placements)))
    assert row.best_feasible == optimum == reference.weighted_tardiness
    for bits in product((0, 1), repeat=len(qubo.placements)):
        if qubo.energy(bits, result.p_sum, result.p_pair) != optimum:
            continue
        obj, one, pair = qubo.components(bits)
        assert one == pair == 0
        placements = tuple(p for p, bit in zip(qubo.placements, bits) if bit)
        score = score_schedule(fixture, placements, horizon=2)
        assert score.weighted_tardiness == obj


def test_brute_fixture_independent_optimum_matches_calibrated_ground_states():
    fixture, qubo = _qubo(BRUTE)
    result = calibration.calibrate(qubo)
    legal = [(schedule, score_schedule(fixture, schedule, horizon=2))
             for schedule in enumerate_schedules(fixture, horizon=2)]
    reference_optimum = min(score.weighted_tardiness for _, score in legal)
    assert reference_optimum == result.minimum_energy
    for bits in product((0, 1), repeat=len(qubo.placements)):
        if qubo.energy(bits, result.p_sum, result.p_pair) != result.minimum_energy:
            continue
        obj, one, pair = qubo.components(bits)
        assert one == pair == 0
        decoded = tuple(p for p, bit in zip(qubo.placements, bits) if bit)
        score = score_schedule(fixture, decoded, horizon=2)
        assert score.weighted_tardiness == obj == reference_optimum

