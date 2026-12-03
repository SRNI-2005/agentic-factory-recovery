import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from coe.quantum import calibration, qaoa
from coe.research import repair_study as study
from coe.research.cases import Event, ResourceState, load_cases
from coe.research.repair import build_neighborhood, encode_qubo, solve_exact

FIXTURE = Path(__file__).parents[1] / "fixtures/research/repair_cases.json"
CORPUS = Path("data/corpus/phase5-v1")


def _state(name="outage_repair"):
    raw = json.loads(FIXTURE.read_text())[name]
    for key in ("unavailable_machines", "unavailable_workers"):
        raw[key] = {resource: tuple(windows) for resource, windows in raw[key].items()}
    raw["material_events"] = tuple(raw["material_events"])
    raw["deferred_starts"] = frozenset(raw["deferred_starts"])
    raw["committed_omissions"] = frozenset(raw["committed_omissions"])
    return ResourceState.model_validate(raw)


def _saved_case(state=None, *, case_id="outage"):
    return study._SavedState(case_id, "a" * 64, "b" * 64, _state() if state is None else state)


def _run(tmp_path, cases, *, ceilings=(1, 2), seeds=(7, 8)):
    out = study.run_repair_study(cases, ceilings=ceilings, seeds=seeds, output=tmp_path / "study.json")
    return json.loads(out.read_text())


def test_classical_sampler_is_seeded_matched_and_every_vector_is_audited():
    neighborhood = build_neighborhood(_state(), policy="direct_impact", ceiling=64)
    counts = study._sample_classical(neighborhood, 50, 17)
    assert counts == study._sample_classical(neighborhood, 50, 17)
    scored = study._score_samples(neighborhood, counts, solve_exact(neighborhood, seconds=2))
    assert scored["shots"] == 50
    assert scored["feasible_shots"] + scored["audit_rejects"] + scored["invalid_bits"] == 50
    assert scored["encoded_feasible_shots"] is scored["encoded_feasible_rate"] is None


def test_sample_ties_are_stable_and_absolute_gap_handles_a_zero_optimum():
    state = _state()
    snapshot = state.snapshot.model_copy(update={
        "operations": tuple(op.model_copy(update={"due": 3}) if op.operation_id == "b" else op
                            for op in state.snapshot.operations)
    })
    neighborhood = build_neighborhood(state.model_copy(update={"snapshot": snapshot}),
                                      policy="direct_impact", ceiling=2)
    optimum = solve_exact(neighborhood, seconds=2)
    assert optimum.status == "OPTIMAL"
    optimum = replace(optimum, weighted_tardiness=0)
    result = study._score_samples(neighborhood, {"01": 4, "10": 5}, optimum)
    assert result == study._score_samples(neighborhood, {"10": 5, "01": 4}, optimum)
    assert result["absolute_tardiness_gap"] == 2
    assert result["qualified_gap"] is None
    assert result["total_absolute_start_shift"] == 0


def test_study_keeps_each_cell_and_separates_references_and_timing(tmp_path, monkeypatch):
    now = 0
    solves = []

    def track_build(*args, **kwargs):
        nonlocal now
        now += 2
        return build_neighborhood(*args, **kwargs)

    def track_solve(neighborhood, *, seconds):
        nonlocal now
        now += 10
        solves.append((neighborhood.policy, neighborhood.allowed_variables))
        return solve_exact(neighborhood, seconds=seconds)

    def fail_calibration(_):
        raise ValueError("no separation")

    monkeypatch.setattr(study, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(study, "build_neighborhood", track_build)
    monkeypatch.setattr(study, "solve_exact", track_solve)
    monkeypatch.setattr(calibration, "calibrate", fail_calibration)
    monkeypatch.setattr(study, "DEPTHS", (1, 2))
    first = _run(tmp_path, [_saved_case()])
    expected_solves = [("full_recovery", 10**9)] + [
        (policy, ceiling) for policy in study.POLICIES for ceiling in (1, 2)
    ]
    assert solves == expected_solves
    assert all(row["neighborhood_seconds"] == 2 for row in first["timings"] if "neighborhood_seconds" in row)
    assert all("seconds" not in key for row in first["references"].values() for key in row)
    assert all("seconds" not in key for row in first["results"] for key in row)

    keys = [(row["case_id"], row["policy"], row["ceiling"], row["method"], row["seed"], row["depth"])
            for row in first["results"]]
    assert len(set(keys)) == len(keys) == 29
    sampled = [row for row in first["results"] if row["seed"] is not None]
    assert {row["status"] for row in sampled if row["ceiling"] == 1} == {"OVER_BUDGET"}
    assert {row["status"] for row in sampled if row["ceiling"] == 2 and row["method"] == "qaoa"} == {
        "CALIBRATION_FAILED"
    }
    assert all(row["shots"] == 0 and row["feasible_rate"] is None
               and row["optimal_hit_rate"] is None and row["encoded_feasible_rate"] is None
               for row in sampled if row["status"] != "OK")
    assert all(row["encoded_feasible_shots"] == study.SHOTS
               for row in sampled if row["status"] == "OK")

    second = _run(tmp_path, [_saved_case()])
    assert first["results"] == second["results"]
    assert first["references"] == second["references"]
    assert first["determinism_hash"] == second["determinism_hash"]


def test_width_zero_infeasible_over_support_and_reference_unknown(tmp_path, monkeypatch):
    source = _state()
    zero_width = source.model_copy(update={"unavailable_machines": {}})
    infeasible = source.model_copy(update={
        "snapshot": source.snapshot.model_copy(update={
            "operations": tuple(op.model_copy(update={"release": source.snapshot.horizon})
                                if op.operation_id == "a" else op for op in source.snapshot.operations)
        })
    })

    def unexpected_calibration(_):
        pytest.fail("unsupported or empty widths must never enter calibration")

    monkeypatch.setattr(calibration, "calibrate", unexpected_calibration)
    monkeypatch.setattr(study, "SOLVE_BUDGET", 0)
    monkeypatch.setattr(study, "AER_MAX_QUBITS", 1, raising=False)
    report = _run(tmp_path, [_saved_case(s, case_id=name) for name, s in
                            (("zero", zero_width), ("infeasible", infeasible), ("wide", source))],
                  ceilings=(2,), seeds=(7,))
    direct = {(row["case_id"], row["method"]): row
              for row in report["results"] if row["policy"] == "direct_impact"}
    assert direct["zero", "qaoa"]["status"] == "DEGENERATE_ZERO_WIDTH"
    assert direct["infeasible", "qaoa"]["status"] == "INFEASIBLE"
    assert direct["infeasible", "classical"]["status"] == "INFEASIBLE"
    assert direct["infeasible", "restricted_cp_sat"]["status"] == "INFEASIBLE"
    assert direct["wide", "qaoa"]["status"] == "UNSUPPORTED"
    assert direct["wide", "restricted_cp_sat"]["status"] == "UNKNOWN"
    assert direct["wide", "classical"]["shots"] == study.SHOTS
    assert direct["wide", "classical"]["optimal_hits"] is None
    assert direct["wide", "classical"]["optimal_hit_rate"] is None


def test_encoding_failure_keeps_independent_classical_and_qaoa_failure_time(tmp_path, monkeypatch):
    def encode(domain):
        if domain.policy == "direct_impact":
            raise ValueError("invalid encoding")
        return encode_qubo(domain)

    def time_out(*args, **kwargs):
        raise TimeoutError("backend")

    monkeypatch.setattr(study, "encode_qubo", encode)
    monkeypatch.setattr(qaoa, "run_depth", time_out)
    report = _run(tmp_path, [_saved_case()], ceilings=(2,), seeds=(7,))
    keyed = {(row["policy"], row["method"]): row for row in report["results"]}
    assert keyed["direct_impact", "qaoa"]["status"] == "ENCODING_FAILED"
    baseline = keyed["direct_impact", "classical"]
    assert baseline["feasible_shots"] == study.SHOTS
    assert baseline["encoded_feasible_shots"] is baseline["encoded_feasible_rate"] is None
    assert keyed["dependency_aware", "qaoa"]["status"] == "TIMEOUT"
    failed_timing = next(row for row in report["timings"] if row.get("method") == "qaoa")
    assert failed_timing["method_wall_seconds"] > 0


def test_audit_rejects_encoded_legal_material_no_goods_by_multiplicity(tmp_path, monkeypatch):
    source = _state()
    snapshot = source.snapshot.model_copy(update={
        "operations": tuple(op.model_copy(update={"requirements": source.snapshot.operations[-1].requirements})
                            if op.operation_id == "a" else op for op in source.snapshot.operations),
    })
    disrupted = source.model_copy(update={
        "snapshot": snapshot,
        "material_events": (Event(event_id="short", kind="material_shortage", at=0, sku="S", quantity=1),),
    })

    def sample(qubo, _calibration, *, shots, **kwargs):
        return qaoa.DepthSamples({"00": 2, "10": shots - 2}, "TEST", 0.01, 0.02, 0.03)

    monkeypatch.setattr(qaoa, "run_depth", sample)
    report = _run(tmp_path, [_saved_case(disrupted)], ceilings=(2,), seeds=(7,))
    row = next(row for row in report["results"] if row["method"] == "qaoa" and row["policy"] == "direct_impact")
    assert row["restricted_reference_status"] == "INFEASIBLE"
    assert report["references"]["outage"]["rejected_candidates"] > 0
    assert row["invalid_bits"] == 2
    assert row["encoded_feasible_shots"] == row["audit_rejects"] == study.SHOTS - 2
    assert row["feasible_shots"] == row["feasible_rate"] == 0
    assert row["optimal_hits"] is row["optimal_hit_rate"] is None
    timing = next(row for row in report["timings"] if row.get("method") == "qaoa")
    assert timing["solve_seconds"] == 0.02
    assert timing["audit_seconds"] > 0


@pytest.mark.parametrize("announcement", [0, 2])
def test_directory_cases_use_occurrence_and_only_the_selected_outage(tmp_path, monkeypatch, announcement):
    source = load_cases(CORPUS, split="development")[0]
    outage = Event(event_id="chosen", kind="machine_down", at=1, known_at=announcement,
                   resource_id=source.snapshot.machines[0], start=1, end=3)
    unrelated = Event(event_id="bystander", kind="worker_absent", at=1,
                      resource_id=source.snapshot.workers[0], start=1, end=2)
    case = source.model_copy(update={"events": (outage, unrelated)})
    monkeypatch.setattr(study, "SOLVE_BUDGET", 0)
    first = _run(tmp_path, (case,), ceilings=(1,), seeds=(7,))["results"][0]
    assert first["evaluation_minute"] == first["truth_through"] == 1
    assert first["outage_event"] == outage.model_dump(mode="json")
    assert len(first["state_sha256"]) == 64
    without_bystander = case.model_copy(update={"events": (outage,)})
    assert _run(tmp_path, (without_bystander,), ceilings=(1,), seeds=(7,))["results"][0] == first
    changed_outage = case.model_copy(update={"events": (outage.model_copy(update={"end": 4}),)})
    assert _run(tmp_path, (changed_outage,), ceilings=(1,), seeds=(7,))["results"][0]["state_sha256"] != first["state_sha256"]


def test_loads_original_fixture_without_rewriting_the_incumbent(tmp_path, monkeypatch):
    domain_states = []

    def capture(state, **kwargs):
        domain_states.append(state)
        return build_neighborhood(state, **kwargs)

    monkeypatch.setattr(study, "build_neighborhood", capture)
    monkeypatch.setattr(calibration, "calibrate", lambda _: None)
    monkeypatch.setattr(study, "AER_MAX_QUBITS", 1, raising=False)
    report = json.loads(study.run_corpus(FIXTURE, seed=7, output=tmp_path / "study.json").read_text())
    assert all(state == _state() for state in domain_states)
    assert report["provenance"]["corpus"]["source_sha256"] == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()


def test_directory_provenance_uses_validated_cases_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(study, "SOLVE_BUDGET", 0)
    monkeypatch.setattr(calibration, "calibrate", lambda _: None)
    output = study.run_corpus(CORPUS, seed=7, output=tmp_path / "directory.json")
    report = json.loads(output.read_text())
    provenance = report["provenance"]
    assert provenance["corpus"] == {
        "corpus_id": "phase5-v1",
        "version": 1,
        "split": "development",
        "cases_sha256": hashlib.sha256((CORPUS / "cases.jsonl").read_bytes()).hexdigest(),
    }
    assert len(provenance["revision"]) == 40
    assert provenance["corpus_path"] == str(CORPUS)
    assert report["environment"]["timestamp_utc"]


def test_versioned_aer_fixture_carries_the_exact_snapshot_and_proven_absolute_gap(tmp_path, monkeypatch):
    fixture = FIXTURE.with_name("repair_study_v1.json")
    payload = json.loads(fixture.read_text())
    monkeypatch.setattr(study, "AER_MAX_QUBITS", 1)
    report = json.loads(study.run_corpus(fixture, seed=7, output=tmp_path / "aer.json").read_text())
    full, = [row for row in report["results"] if row["method"] == "full_cp_sat"]
    assert full["snapshot_sha256"] == study._hash(payload["state"]["snapshot"])
    assert full["outage_event"]["event_id"] == payload["outage_event"]["event_id"]
    assert full["outage_intervals"] == payload["state"]["unavailable_machines"]
    assert report["provenance"]["corpus"]["version"] == payload["schema_version"]
    assert report["provenance"]["aer_max_qubits"] == 1
    direct, = [row for row in report["results"] if row["method"] == "restricted_cp_sat"
               and row["policy"] == "direct_impact" and row["ceiling"] == 32]
    assert direct["restricted_to_full_absolute_tardiness_gap"] == 2
    assert direct["restricted_to_full_gap"] is None


def test_missing_aer_module_retains_attempts_and_classical_control(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "coe.quantum.qaoa", None)
    report = _run(tmp_path, [_saved_case()], ceilings=(2,), seeds=(7,))
    qaoa_rows = [row for row in report["results"] if row["method"] == "qaoa"]
    assert len(qaoa_rows) == 2
    assert all(row["status"] == "SAMPLER_FAILED" and row["shots"] == 0 for row in qaoa_rows)
    assert all(row["shots"] == study.SHOTS for row in report["results"] if row["method"] == "classical")


@pytest.mark.parametrize("change", [
    {"kind": "worker_absent"},
    {"resource_id": "missing"},
    {"start": None},
    {"end": 3},
])
def test_versioned_fixture_rejects_inconsistent_outage_metadata(tmp_path, change):
    fixture = FIXTURE.with_name("repair_study_v1.json")
    payload = json.loads(fixture.read_text())
    payload["outage_event"].update(change)
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="fixture outage"):
        study._load_fixture(invalid)


@pytest.mark.parametrize(("section", "change"), [
    ("state", {"truth_through": 7}),
    ("state", {"minute": -1}),
    ("state", {"minute": 2, "truth_through": 1}),
    ("outage_event", {"at": 7}),
    ("outage_event", {"known_at": 7}),
    ("outage_event", {"at": 1, "known_at": 1}),
])
def test_versioned_fixture_rejects_inconsistent_outage_clock(tmp_path, section, change):
    fixture = FIXTURE.with_name("repair_study_v1.json")
    payload = json.loads(fixture.read_text())
    payload[section].update(change)
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="fixture outage"):
        study._load_fixture(invalid)
