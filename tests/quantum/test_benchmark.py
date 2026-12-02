from pathlib import Path
import json
from types import SimpleNamespace

import pytest

from coe.quantum.benchmark import canonical_bytes, prepare, _score_counts, write_report
from coe.quantum.schedule import enumerate_schedules, score_schedule

FIXTURE = Path("tests/fixtures/quantum/micro_instance.json")


def test_samples_weight_feasibility_by_counts():
    prepared = prepare(FIXTURE, seed=42, ceiling=24)
    illegal = "".join("1" for _ in prepared.qubo.placements)
    qubo = prepared.qubo
    legal = next(format(i, f"0{len(qubo.placements)}b") for i in range(1 << len(qubo.placements))
                 if qubo.components(format(i, f"0{len(qubo.placements)}b"))[1:] == (0, 0))
    row = _score_counts(prepared, {legal: 3, illegal: 1}, depth=1, optimizer_status="CONVERGED")
    assert row["feasible_rate"] == 0.75


def test_scoring_tie_break():
    prepared = prepare(FIXTURE, seed=42, ceiling=24)
    candidates = []
    for schedule in enumerate_schedules(prepared.fixture, horizon=4):
        score = score_schedule(prepared.fixture, schedule, horizon=4)
        candidates.append((score.weighted_tardiness, score.makespan, schedule))
    # Independent legal scores supply a tardiness tie at different makespans and
    # a second tie on both metrics; synthetic canonical vectors isolate bit ordering.
    different_makespans = next((left, right) for i, left in enumerate(candidates)
                               for right in candidates[i + 1:]
                               if left[0] == right[0] and left[1] != right[1])
    same_metrics = next((left, right) for i, left in enumerate(candidates)
                        for right in candidates[i + 1:]
                        if left[:2] == right[:2])
    from coe.quantum.benchmark import _select_scored
    lower_makespan = min(different_makespans, key=lambda row: row[1])
    higher_makespan = max(different_makespans, key=lambda row: row[1])
    lower = (lower_makespan[0], lower_makespan[1], "101", 9)
    higher = (higher_makespan[0], higher_makespan[1], "001", 9)
    assert _select_scored([higher, lower]) == lower
    low_tardiness = min(candidates, key=lambda row: row[0])
    higher_tardiness = next(row for row in candidates
                            if row[0] > low_tardiness[0] and row[1] <= low_tardiness[1])
    low_cost = (low_tardiness[0], low_tardiness[1], "111", 9)
    high_cost = (higher_tardiness[0], higher_tardiness[1], "000", 9)
    assert low_cost[0] < high_cost[0]
    assert (high_cost[1], high_cost[2]) < (low_cost[1], low_cost[2])
    assert _select_scored([high_cost, low_cost]) == low_cost
    first = (same_metrics[0][0], same_metrics[0][1], "101", 9)
    second = (same_metrics[1][0], same_metrics[1][1], "011", 9)
    assert _select_scored([first, second]) == second


def test_no_feasible_samples():
    prepared = prepare(FIXTURE, seed=42, ceiling=24)
    bits = "1" * len(prepared.qubo.placements)
    row = _score_counts(prepared, {bits: 2}, depth=1, optimizer_status="TIME_LIMIT")
    assert row["feasible_rate"] == 0
    assert [row[k] for k in ("best_objective", "decoded_makespan", "decoded_tardiness",
                            "cp_sat_gap_tardiness", "cp_sat_relative_makespan")] == [None] * 5


def test_zero_reference_gap():
    from coe.quantum.benchmark import _gap
    assert _gap(0, 0) == 0
    assert _gap(2, 0) is None


def test_sample_validation_and_shot_total():
    prepared = prepare(FIXTURE, seed=42, ceiling=24)
    width = len(prepared.qubo.placements)
    bits = next(format(i, f"0{width}b") for i in range(1 << width)
                if prepared.qubo.components(format(i, f"0{width}b"))[1:] == (0, 0))
    with pytest.raises(ValueError, match="expected 4 shots"):
        _score_counts(prepared, {bits: 3}, depth=1, optimizer_status="CONVERGED", shots=4)
    with pytest.raises(ValueError, match="invalid sampled bitstring"):
        _score_counts(prepared, {"bad": 1}, depth=1, optimizer_status="CONVERGED")


def test_duplicate_depths_rejected_before_preparation(monkeypatch):
    from coe.quantum import benchmark as module
    settings = SimpleNamespace(quantum_shots=4, quantum_seed=42,
        quantum_time_limit_seconds=1, quantum_optimizer_max_iter=1,
        quantum_var_ceiling=24, quantum_max_p=3)
    monkeypatch.setattr(module, "prepare", lambda *args, **kwargs: pytest.fail("prepared duplicate sweep"))
    with pytest.raises(ValueError, match="duplicate"):
        module.benchmark(FIXTURE, settings=settings, depths=(1, 1), output=None)


def test_benchmark_validates_backend_counts_before_shot_total(monkeypatch):
    from coe.quantum import benchmark as module, qaoa
    prepared = prepare(FIXTURE, seed=42, ceiling=24)
    width = len(prepared.qubo.placements)
    bits = next(format(i, f"0{width}b") for i in range(1 << width)
                if prepared.qubo.components(format(i, f"0{width}b"))[1:] == (0, 0))
    settings = SimpleNamespace(quantum_shots=2, quantum_seed=42,
        quantum_time_limit_seconds=1, quantum_optimizer_max_iter=1,
        quantum_var_ceiling=24, quantum_max_p=1)
    samples = SimpleNamespace(counts={bits: True}, optimizer_status="CONVERGED",
                              build_seconds=0, optimize_seconds=0, sample_seconds=0)
    monkeypatch.setattr(module, "prepare", lambda *args, **kwargs: prepared)
    monkeypatch.setattr(qaoa, "run_depth", lambda *args, **kwargs: samples)
    with pytest.raises(ValueError, match="invalid sample count"):
        module.benchmark(FIXTURE, settings=settings, depths=(1,), output=None)


def test_atomic_report_writer(tmp_path):
    path = tmp_path / "nested" / "result.json"
    report = {"schema_version": 1, "results": {"x": 1}}
    write_report(report, path)
    assert json.loads(path.read_text()) == report
    assert list(path.parent.iterdir()) == [path]


def test_hash_ignores_timings_and_environment(tmp_path):
    from coe.quantum.benchmark import build_report
    prepared = prepare(FIXTURE, seed=42, ceiling=24)
    results = {"fixture_sha256": prepared.fixture.sha256, "settings": {"seed": 42}}
    first = build_report(results, {}, {"timestamp": "one", "fixture_path": "/one"})
    second = build_report(results, {"duration": 99}, {"timestamp": "two", "fixture_path": "/two"})
    assert first["determinism_hash"] == second["determinism_hash"]
    assert canonical_bytes(first["results"]) == canonical_bytes(second["results"])
    for changed in ({**results, "fixture_sha256": "different"},
                    {**results, "settings": {"seed": 43}},
                    {**results, "sample": [1]}):
        assert build_report(changed, {}, {})["determinism_hash"] != first["determinism_hash"]
