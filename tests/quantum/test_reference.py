import json
from pathlib import Path

import pytest

from coe.quantum.fixture import load_fixture
from coe.quantum.reference import solve_reference
from coe.quantum.schedule import enumerate_schedules, score_schedule


MICRO = Path("tests/fixtures/quantum/micro_instance.json")


def test_canonical_reference():
    reference = solve_reference(load_fixture(MICRO), seed=42)
    assert (reference.status, reference.weighted_tardiness, reference.makespan) == ("OPTIMAL", 1, 2)


@pytest.mark.parametrize("status", ["FEASIBLE", "UNKNOWN", "INFEASIBLE"])
def test_reference_requires_proof(monkeypatch, status):
    import coe.quantum.reference as module

    monkeypatch.setattr(module, "solve", lambda payload: {"status": status})
    with pytest.raises(RuntimeError, match=status):
        solve_reference(load_fixture(MICRO), seed=42)


@pytest.mark.parametrize("change", [
    lambda d: d["jobs"].append(d["jobs"][0]),
    lambda d: d["jobs"][1]["operations"].append(d["jobs"][0]["operations"][0]),
    lambda d: d["machines"].append("M1"),
    lambda d: d["jobs"][0]["operations"][0].update(alternatives={}),
    lambda d: d["jobs"][0]["operations"][0].update(alternatives={"M9": 1}),
    lambda d: d["jobs"][0]["operations"][0].update(alternatives={"M1": 0}),
    lambda d: d["jobs"][0].update(weight=0),
    lambda d: d.update(schema_version=2),
])
def test_fixture_rejects_invalid_input(tmp_path, change):
    data = json.loads(MICRO.read_text())
    change(data)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_fixture(path)


def test_canonical_enumeration():
    fixture = load_fixture(MICRO)
    reference = solve_reference(fixture, seed=42)
    assert (reference.status, reference.weighted_tardiness, reference.makespan) == ("OPTIMAL", 1, 2)
    scores = [score_schedule(fixture, row, horizon=2).weighted_tardiness
              for row in enumerate_schedules(fixture, horizon=2)]
    assert sorted(scores) == [1, 1, 3]
    assert len(scores) == 3


def test_brute_force_fixture_loads():
    fixture = load_fixture(MICRO)
    assert len(fixture.jobs) == 3
    assert len(fixture.machines) == 2
    assert any(len(op.alternatives) > 1 for job in fixture.jobs for op in job.operations)
    assert load_fixture(Path("tests/fixtures/quantum/brute_force.json")).fixture_id == "coe-brute-force-v1"
