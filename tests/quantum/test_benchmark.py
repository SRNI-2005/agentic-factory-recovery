from pathlib import Path
import json

import pytest

from coe.quantum.benchmark import canonical_bytes, prepare, _score_counts, write_report
from coe.quantum.schedule import Placement, score_schedule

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
    width = len(prepared.qubo.placements)
    feasible = {}
    for i in range(1 << width):
        bits = format(i, f"0{width}b")
        if prepared.qubo.components(bits)[1:] == (0, 0):
            placements = tuple(p for bit, p in zip(bits, prepared.qubo.placements) if bit == "1")
            score = score_schedule(prepared.fixture, placements, horizon=prepared.reference.makespan)
            feasible[bits] = score
    row = _score_counts(prepared, {bits: 1 for bits in feasible}, depth=1, optimizer_status="CONVERGED")
    expected_bits = min(feasible, key=lambda b: (feasible[b].weighted_tardiness, feasible[b].makespan, b))
    expected = feasible[expected_bits]
    assert (row["decoded_tardiness"], row["decoded_makespan"]) == (
        expected.weighted_tardiness, expected.makespan)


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
