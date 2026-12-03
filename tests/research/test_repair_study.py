import json
from pathlib import Path
from types import SimpleNamespace

from coe.research.cases import ResourceState
from coe.research.repair import build_neighborhood, solve_exact
from coe.research.repair_study import _sample_classical, _score_samples, run_repair_study

FIXTURE = Path(__file__).parents[1] / "fixtures/research/repair_cases.json"


def _case(name="outage_repair"):
    raw = json.loads(FIXTURE.read_text())[name]
    for field in ("unavailable_machines", "unavailable_workers"):
        raw[field] = {key: tuple(value) for key, value in raw[field].items()}
    raw["material_events"] = tuple(raw["material_events"])
    raw["deferred_starts"] = frozenset(raw["deferred_starts"])
    raw["committed_omissions"] = frozenset(raw["committed_omissions"])
    return ResourceState.model_validate(raw)


def test_classical_sampler_is_seeded_matched_and_every_vector_is_audited():
    neighborhood = build_neighborhood(_case(), policy="direct_impact", ceiling=64)
    counts = _sample_classical(neighborhood, 50, 17)
    assert counts == _sample_classical(neighborhood, 50, 17)
    assert sum(counts.values()) == 50
    exact = solve_exact(neighborhood, seconds=2)
    scored = _score_samples(neighborhood, counts, exact)
    assert scored["shots"] == 50
    assert scored["feasible_shots"] + scored["audit_rejects"] + scored["invalid_bits"] == 50


def test_sampling_timeout_is_reported_separately_from_other_failures():
    from coe.research.repair_study import _sampling_failure_status

    assert _sampling_failure_status(TimeoutError()) == "TIMEOUT"
    assert _sampling_failure_status(RuntimeError("Aer backend failed")) == "SAMPLER_FAILED"


def test_invalid_encoding_and_independent_audit_rejection_are_separate(monkeypatch):
    import coe.research.repair_study as study

    neighborhood = build_neighborhood(_case(), policy="direct_impact", ceiling=64)
    exact = solve_exact(neighborhood, seconds=2)
    valid = _sample_classical(neighborhood, 1, 3)
    candidate = next(iter(valid))
    monkeypatch.setattr(study, "audit_schedule", lambda *_: SimpleNamespace(valid=False))
    result = _score_samples(neighborhood, {"x" * len(candidate): 2, candidate: 3}, exact)
    assert result["invalid_bits"] == 2
    assert result["audit_rejects"] == 3
    assert result["encoded_feasible_shots"] == 3
    assert result["feasible_shots"] == 0


def test_repair_study_saves_stable_results_separate_from_timings(tmp_path, monkeypatch):
    import coe.research.repair_study as study

    case = type("Case", (), {"case_id": "saved-outage", "snapshot_sha256": "a" * 64,
                             "events": (type("Event", (), {"kind": "machine_down", "announcement": 0,
                                                             "at": 0})(),)})()
    state = _case()
    monkeypatch.setattr(study, "state_at", lambda *args, **kwargs: state)
    monkeypatch.setattr(study, "build_neighborhood", lambda *args, **kwargs: build_neighborhood(state, policy="direct_impact", ceiling=64))
    monkeypatch.setattr(study, "solve_exact", lambda n, **kwargs: solve_exact(n, seconds=2))
    monkeypatch.setattr(study, "POLICIES", ("direct_impact",))
    monkeypatch.setattr(study, "DEPTHS", ())
    out = tmp_path / "study.json"
    run_repair_study((case,), ceilings=(64,), seeds=(7,), output=out)
    report = json.loads(out.read_text())
    assert report["results"]
    assert report["timings"]
    assert all("seconds" not in row for row in report["results"])
