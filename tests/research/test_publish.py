import csv
import hashlib
import json
from pathlib import Path

import pytest

from coe.research.publish import publish


FIXTURE = Path("tests/fixtures/quantum/micro_instance.json")


def inputs(tmp_path):
    quantum = {
        "schema_version": 1,
        "environment": {"timestamp_utc": "2026-12-02T18:55:11+00:00", "packages": {"ortools": "test"}},
        "results": {"settings": {"max_p": 2},
                    "fixture": {"fixture_id": "coe-research-v1",
                                 "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest()},
                    "reference": {"status": "OPTIMAL", "weighted_tardiness": 4, "makespan": 8},
                    "depths": [{"p": 1, "feasible_rate": 0.5, "decoded_tardiness": 6,
                                "decoded_makespan": 10, "optimizer_status": "CONVERGED"},
                               {"p": 2, "feasible_rate": 0, "decoded_tardiness": None,
                                "decoded_makespan": None, "optimizer_status": "CONVERGED"}]},
        "timings": {"cp_sat_seconds": 0.2, "shared_build_calibration_seconds": 0.4,
                    "depths": [{"p": 1, "build_seconds": 1, "optimize_seconds": 2, "sample_seconds": 3},
                               {"p": 2, "build_seconds": 4, "optimize_seconds": 5, "sample_seconds": 6}]}}
    fidelity = json.loads(Path("tests/research/fixtures/publish/fidelity_unmeasured.json").read_text())
    replay = {"scope": "authored", "settings": {"seed": 17}, "attempts": [
        {"case_id": "case-a", "underlying_case_id": "underlying-a", "policy": "structured",
         "evidence_enabled": False, "outcome": "committed", "committed": True,
         "internal_gate": True, "independent_valid": True, "solver_status": "FEASIBLE",
         "llm_calls": 0, "time_to_commit_seconds": 0.8, "weighted_tardiness": 7,
         "wall_seconds": 1.0, "node_timings": [{"node": "solve_node", "started_at": 0.1, "ended_at": 0.3}]}]}
    paths = {}
    for name, content in (("quantum", quantum), ("fidelity", fidelity), ("replay", replay)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(content))
        paths[name] = path
    return paths


def test_publish_is_stable_and_preserves_unmeasured_and_zero_feasible(tmp_path):
    src = inputs(tmp_path)
    out1, out2 = tmp_path / "one", tmp_path / "two"
    publish(replay=src["replay"], fidelity=src["fidelity"], quantum=src["quantum"], output=out1)
    publish(replay=src["replay"], fidelity=src["fidelity"], quantum=src["quantum"], output=out2)
    files1 = {p.name: p.read_bytes() for p in out1.iterdir()}
    files2 = {p.name: p.read_bytes() for p in out2.iterdir()}
    assert files1 == files2
    with (out1 / "solver_comparison.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["seconds_sample_or_solve"] == "0.2"
    assert rows[-1]["makespan"] == "" and rows[-1]["weighted_tardiness"] == ""
    assert rows[-1]["cp_sat_gap_tardiness"] == ""
    with (out1 / "fidelity_metrics.csv").open() as f:
        strategy = next(r for r in csv.DictReader(f) if r["metric"] == "non_degradation_rate")
    assert strategy["measured"] == "False" and strategy["value"] == ""
    assert strategy["excluded_baseline_infeasible"] == "2"
    assert (out1 / "interpretation_recovery.csv").is_file()
    assert "shared_build_calibration_seconds" in (out1 / "manifest.json").read_text()


@pytest.mark.parametrize("mutation", ["duplicate", "mismatch", "missing", "fixture", "identity"])
def test_rejects_invalid_phase4_before_creating_output(tmp_path, mutation):
    src = inputs(tmp_path)
    q = json.loads(src["quantum"].read_text())
    if mutation == "duplicate":
        q["results"]["depths"].append(q["results"]["depths"][0])
    elif mutation == "mismatch":
        q["timings"]["depths"].pop()
    elif mutation == "missing":
        q["timings"]["depths"].pop()
        q["results"]["depths"].pop()
    else:
        if mutation == "identity":
            q["results"]["fixture"]["fixture_id"] = "wrong-fixture"
        else:
            q["results"]["fixture"]["fixture_sha256"] = "0" * 64
    src["quantum"].write_text(json.dumps(q))
    output = tmp_path / "must-not-exist"
    with pytest.raises(ValueError):
        publish(replay=src["replay"], fidelity=src["fidelity"], quantum=src["quantum"], output=output)
    assert not output.exists()


def test_optional_studies_add_only_their_tables(tmp_path):
    src = inputs(tmp_path)
    clarification = tmp_path / "clarification.json"
    repair = tmp_path / "repair.json"
    clarification.write_text(json.dumps({"rows": [{"case_id": "c", "policy": "hold"}]}))
    repair.write_text(json.dumps({"results": [{"case_id": "r", "method": "cp-sat"}]}))
    output = tmp_path / "publication"
    publish(replay=src["replay"], fidelity=src["fidelity"], quantum=src["quantum"], output=output,
            clarification=clarification, repair=repair)
    assert {p.name for p in output.iterdir()} == {
        "solver_comparison.csv", "fidelity_metrics.csv", "latency_by_stage.csv",
        "interpretation_recovery.csv", "clarification_deadlines.csv",
        "quantum_repair_comparison.csv", "manifest.json"}
