import json
from pathlib import Path

import pytest

from coe.quantum.fixture import load_fixture
from coe.quantum.reference import solve_reference
from coe.quantum.schedule import InvalidSchedule, Placement, enumerate_schedules, score_schedule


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


@pytest.mark.parametrize(("change", "message"), [
    (lambda d: d["jobs"][1].update(job_id=d["jobs"][0]["job_id"]), "duplicate job ID"),
    (lambda d: d["jobs"][1]["operations"].append(d["jobs"][0]["operations"][0]), "duplicate operation ID"),
    (lambda d: d["machines"].__setitem__(1, d["machines"][0]), "duplicate machine ID"),
    (lambda d: d["jobs"][0]["operations"][0].update(alternatives={}), "alternatives"),
    (lambda d: d["jobs"][0]["operations"][0].update(alternatives={"M9": 1}), "unknown machine"),
    (lambda d: d["jobs"][0]["operations"][0].update(alternatives={"M1": 0}), "greater than 0"),
    (lambda d: d["jobs"][0].update(weight=0), "greater than 0"),
    (lambda d: d.update(schema_version=2), "unsupported schema_version"),
])
def test_fixture_rejects_invalid_input(tmp_path, change, message):
    data = json.loads(MICRO.read_text())
    change(data)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=message):
        load_fixture(path)


@pytest.mark.parametrize("start", [True, 0.5, float("nan")])
def test_schedule_rejects_noninteger_starts(start):
    fixture = load_fixture(MICRO)
    placements = [Placement("A-1", "M1", start), Placement("A-2", "M1", 1),
                  Placement("B-1", "M2", 0), Placement("C-1", "M2", 1)]
    with pytest.raises(InvalidSchedule, match="start must be an integer"):
        score_schedule(fixture, placements, horizon=2)


def test_fixture_rejects_submitted_hash(tmp_path):
    data = json.loads(MICRO.read_text())
    data["sha256"] = "not-derived"
    path = tmp_path / "hash.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="sha256"):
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
