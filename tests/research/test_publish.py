import csv
import hashlib
import json
import os
from pathlib import Path

import pytest

from coe.research.publish import publish


FIXTURE = Path("tests/fixtures/quantum/micro_instance.json")


def stamp_quantum(quantum):
    canonical = json.dumps(quantum["results"], sort_keys=True, separators=(",", ":"))
    quantum["determinism_hash"] = hashlib.sha256(canonical.encode()).hexdigest()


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
    stamp_quantum(quantum)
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
    os.utime(src["replay"], (0, 0))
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
    c = {"case_id": "c", "policy": "hold", "reply_draw": 0}
    clarification.write_text(json.dumps({"schema_version": "clarification-study-v1",
                                        "rows": [{**c, "decisions": ["hold"]}],
                                        "timings": [{**c, "solve_seconds": 0.2}]}))
    r = {"case_id": "r", "policy": "direct_impact", "ceiling": 32}
    full = {"case_id": "r", "policy": "full_recovery", "ceiling": None,
            "method": "full_cp_sat", "seed": None, "depth": None, "status": "UNKNOWN"}
    repair.write_text(json.dumps({
        "schema_version": 1,
        "results": [full, {**r, "method": "restricted_cp_sat", "seed": None, "depth": None,
                     "status": "OPTIMAL", "allowed_placements": [{"machine_id": "M1"}]}],
        "timings": [{"case_id": "r", "kind": "full_reference", "solve_seconds": 0.0},
                    {**r, "kind": "restricted_reference", "solve_seconds": 0.3,
                     "validation_seconds": 0.1},
                    {**r, "kind": "qubo_encoding", "preparation_seconds": 0.4}]}))
    output = tmp_path / "publication"
    publish(replay=src["replay"], fidelity=src["fidelity"], quantum=src["quantum"], output=output,
            clarification=clarification, repair=repair)
    assert {p.name for p in output.iterdir()} == {
        "solver_comparison.csv", "fidelity_metrics.csv", "latency_by_stage.csv",
        "interpretation_recovery.csv", "clarification_deadlines.csv",
        "quantum_repair_comparison.csv", "manifest.json"}
    with (output / "clarification_deadlines.csv").open() as stream:
        result, = csv.DictReader(stream)
    assert result["solve_seconds"] == "0.2"
    assert json.loads(result["decisions"]) == ["hold"]
    with (output / "quantum_repair_comparison.csv").open() as stream:
        rows = {row["record_type"]: row for row in csv.DictReader(stream) if row["method"] != "full_cp_sat"}
    assert rows["result"]["validation_seconds"] == "0.1"
    assert rows["shared_timing"]["preparation_seconds"] == "0.4"

    unrelated = output / "notes.txt"
    unrelated.write_text("keep")
    publish(**src, output=output)
    assert unrelated.read_text() == "keep"
    assert not (output / "clarification_deadlines.csv").exists()
    assert not (output / "quantum_repair_comparison.csv").exists()



def test_invalid_provenance_keeps_existing_bundle(tmp_path):
    src = inputs(tmp_path)
    output = tmp_path / "publication"
    output.mkdir()
    manifest = output / "manifest.json"
    manifest.write_text("previous")
    fidelity = json.loads(src["fidelity"].read_text())
    fidelity["environment"] = "invalid"
    src["fidelity"].write_text(json.dumps(fidelity))
    with pytest.raises(ValueError, match="fidelity.json"):
        publish(**src, output=output)
    assert manifest.read_text() == "previous"
    assert set(output.iterdir()) == {manifest}


@pytest.mark.parametrize("missing", ["max_p", "shared_build_calibration_seconds", "decoded_tardiness"])
def test_rejects_incomplete_comparison(tmp_path, missing):
    src = inputs(tmp_path)
    quantum = json.loads(src["quantum"].read_text())
    for section in (quantum["results"]["settings"], quantum["timings"], quantum["results"]["depths"][0]):
        section.pop(missing, None)
    src["quantum"].write_text(json.dumps(quantum))
    output = tmp_path / "publication"
    with pytest.raises(ValueError, match="quantum.json"):
        publish(**src, output=output)
    assert not output.exists()


def test_replay_latency_and_study_keep_saved_boundaries(tmp_path):
    src = inputs(tmp_path)
    replay = json.loads(src["replay"].read_text())
    replay["settings"]["client_mode"] = "live"
    row = replay["attempts"][0]
    row.update(attempt_id="one", trajectory_id="variant", repeat=0, match_id="pair",
               event_id="down", deferred_count=2, operations_moved=3)
    row["node_timings"].append({"node": "solve_node", "started_at": 1, "ended_at": 2})
    replay["attempts"].append({**row, "attempt_id": "two", "event_id": "restore",
                               "recovery_eligible": False})
    pair = {"underlying_case_id": "underlying-a", "case_id": "case-a", "trajectory_id": "variant",
            "repeat": 0, "event_id": "pair"}
    replay["paired"] = [{**pair, "evidence_enabled": False,
                         "match_status": {"structured": "reference"},
                         "differences_vs_structured": {"weighted_tardiness": {"structured": 0}}}]
    replay["evidence_pairs"] = [{**pair, "policy": "structured",
                                 "differences": {"lost_productive_minutes": {"structured": 0}}}]
    replay["paired_by_case"] = [{"metric": "weighted_tardiness", "case_means": {"a": 1}}]
    src["replay"].write_text(json.dumps(replay))
    output = publish(**src, output=tmp_path / "publication")
    with (output / "latency_by_stage.csv").open() as stream:
        assert stream.readline().strip() == "# client_mode=live"
        latency = list(csv.DictReader(stream))
    all_events = [item for item in latency if item["aggregation"] == "all_events"]
    assert {item["stage"]: item["runs"] for item in all_events} == {"instance": "1", "solve_node": "1"}
    node = next(item for item in all_events if item["stage"] == "solve_node")
    assert node["visits"] == "2"
    assert float(node["run_stage_median_seconds"]) == 1.2
    with (output / "interpretation_recovery.csv").open() as stream:
        result = next(item for item in csv.DictReader(stream) if item["attempt_id"] == "one")
    assert result["match_id"] == "pair" and result["operations_moved"] == "3"
    assert result["paired_match_status"] == "reference"
    assert json.loads(result["paired_differences_vs_structured"]) == {"weighted_tardiness": 0}
    assert json.loads(result["evidence_pair_differences"]) == {"lost_productive_minutes": 0}
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["inputs"]["replays"][0]["paired_by_case"] == replay["paired_by_case"]
    assert manifest["inputs"]["replays"][0]["source_timestamp"] is None
    assert manifest["inputs"]["quantum"]["environment"]["packages"] == {"ortools": "test"}


def test_regeneration_uses_saved_controls_and_hash_bound_provenance(tmp_path):
    src = inputs(tmp_path)
    replay = json.loads(src["replay"].read_text())
    replay["settings"].update(client_mode="scripted", repeats=2, evidence_modes=[True])
    replay["attempts"][0]["solver_configuration"] = {"time_limit_seconds": 10}
    src["replay"].write_text(json.dumps(replay))
    quantum = json.loads(src["quantum"].read_text())
    quantum["results"]["settings"].update(shots=80, seed=11, seconds=7, max_iter=5, ceiling=20)
    quantum["environment"]["fixture_path"] = str(FIXTURE)
    stamp_quantum(quantum)
    src["quantum"].write_text(json.dumps(quantum))
    sidecar = tmp_path / "provenance.json"
    sidecar.write_text(json.dumps({hashlib.sha256(src["replay"].read_bytes()).hexdigest(): {
        "corpus_path": "a path with spaces", "split": "development", "case_limit": 1,
        "evidence_note": "Pre-prompt snapshot.",
    }}))
    output = publish(**src, provenance=sidecar, output=tmp_path / "publication")
    manifest = json.loads((output / "manifest.json").read_text())
    assert any("--corpus 'a path with spaces'" in command and "--evidence-check on" in command
               and "--solve-budget 10" in command and "--case-limit 1" in command
               and "--split development" in command for command in manifest["commands"])
    assert any("QUANTUM_SEED=11" in command and "QUANTUM_MAX_P=2" in command
               for command in manifest["commands"])
    assert manifest["evidence_notes"][-1] == "Pre-prompt snapshot."

    src["replay"].write_text(json.dumps(replay, indent=2))
    publish(**src, provenance=sidecar, output=output)
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["regeneration_provenance_missing"] == ["replay 1"]
    assert "Pre-prompt snapshot." not in manifest["evidence_notes"]


def test_scripted_fidelity_recipe_has_clean_checkout_setup(tmp_path):
    src = inputs(tmp_path)
    fidelity = json.loads(src["fidelity"].read_text())
    fidelity.update(settings={"client_mode": "scripted", "seed": 42, "solve_budget_seconds": 60,
                              "translation_accuracy": 0.9},
                    provenance={"corpus_path": "data/corpus/fidelity-seed42",
                                "scripted_fixture": "corpus-truth-v1"})
    src["fidelity"].write_text(json.dumps(fidelity))
    output = publish(**src, output=tmp_path / "publication")
    manifest = json.loads((output / "manifest.json").read_text())
    commands = manifest["commands"]
    assert commands[:2] == [
        "docker compose up -d",
        "uv run --locked --python 3.14 python -m coe.cli db migrate",
    ]
    assert not any("scenario build" in command for command in commands)
    assert any("benchmark fidelity" in command and "--client-mode scripted" in command
               for command in commands)


@pytest.mark.parametrize("missing", ["full_reference", "restricted_reference"])
def test_requires_reference_timings(tmp_path, missing):
    src = inputs(tmp_path)
    repair = tmp_path / "repair.json"
    case = {"case_id": "repair-a"}
    full = {**case, "policy": "full_recovery", "ceiling": None, "method": "full_cp_sat",
            "seed": None, "depth": None, "status": "UNKNOWN"}
    restricted = {**case, "policy": "direct_impact", "ceiling": 1, "method": "restricted_cp_sat",
                  "seed": None, "depth": None, "status": "OVER_BUDGET"}
    skipped = {**restricted, "method": "qaoa", "seed": 42, "depth": 1}
    times = [
        {**case, "kind": "full_reference", "solve_seconds": 0.1},
        {**case, "policy": "direct_impact", "ceiling": 1,
         "kind": "restricted_reference", "solve_seconds": 0.0},
    ]
    record = {"schema_version": 1, "results": [full, restricted, skipped],
              "timings": [row for row in times if row["kind"] != missing]}
    repair.write_text(json.dumps(record))
    output = tmp_path / "publication"

    with pytest.raises(ValueError, match=f"repair.json.*missing .*{missing}"):
        publish(**src, repair=repair, output=output)
    assert not output.exists()

    record["timings"] = times
    repair.write_text(json.dumps(record))
    publish(**src, repair=repair, output=output)
    with (output / "quantum_repair_comparison.csv").open() as stream:
        rows = {row["method"]: row for row in csv.DictReader(stream)}
    assert rows["qaoa"]["solve_seconds"] == ""


@pytest.mark.parametrize("mutation", ["stale", "missing", "schema", "impossible"])
def test_phase4_integrity_keeps_existing_bundle(tmp_path, mutation):
    src = inputs(tmp_path)
    output = publish(**src, output=tmp_path / "publication")
    previous = {path.name: path.read_bytes() for path in output.iterdir()}
    quantum = json.loads(src["quantum"].read_text())
    if mutation == "stale":
        quantum["results"]["depths"][0]["decoded_tardiness"] += 1
    elif mutation == "missing":
        quantum.pop("determinism_hash")
    elif mutation == "schema":
        quantum["schema_version"] = 2
    else:
        quantum["results"]["depths"][0]["decoded_tardiness"] = 3
        stamp_quantum(quantum)
    src["quantum"].write_text(json.dumps(quantum))
    match = {"stale": "determinism hash", "missing": "determinism hash",
             "schema": "schema", "impossible": "below the OPTIMAL reference"}[mutation]
    with pytest.raises(ValueError, match=match):
        publish(**src, output=output)
    assert {path.name: path.read_bytes() for path in output.iterdir()} == previous


@pytest.mark.parametrize("mismatch", [None, "state", "settings", "ortools"])
def test_factory_regeneration_pins_saved_baseline_knobs_and_state(
        tmp_path, monkeypatch, mismatch):
    src = inputs(tmp_path)
    replay = json.loads(src["replay"].read_text())
    replay.update(scope={"factory": 168}, factory_start={
        "state_sha256": "9" * 64, "source": "factory_demo_01", "scenario_seed": 11,
        "replay_deterministic_time_limit": 0.4, "baseline_payload_sha256": "7" * 64,
        "baseline_configuration": {"alpha": 2.5, "beta": 0.5, "time_limit_seconds": 73,
                                   "random_seed": 99, "num_search_workers": 1,
                                   "normalize_objectives": False, "deterministic_time_limit": 1.75},
    }, provenance={"corpus_path": "data/corpus/fidelity-seed42", "solve_budget_seconds": 19})
    from coe.research import publish as publication

    canonical = {key: replay["factory_start"][key] for key in (
        "state_sha256", "source", "scenario_seed", "baseline_payload_sha256", "baseline_configuration")}
    canonical["ortools"] = "9.15.6755"
    replay["environment"] = {"packages": {"ortools": canonical["ortools"]}}
    if mismatch == "state":
        canonical["state_sha256"] = "8" * 64
    elif mismatch == "settings":
        canonical["baseline_configuration"] = {**canonical["baseline_configuration"], "beta": 2.0}
    elif mismatch == "ortools":
        replay["environment"]["packages"]["ortools"] = "99.0.0"
    monkeypatch.setattr(publication, "_CANONICAL_FACTORY_START", canonical, raising=False)
    replay["settings"].update(client_mode="scripted", repeats=1, evidence_modes=[False])
    replay["attempts"][0].update(scope="factory", factory_state_sha256="9" * 64)
    src["replay"].write_text(json.dumps(replay))
    output = publish(**src, output=tmp_path / "publication")
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["inputs"]["replays"][0]["factory_start"] == replay["factory_start"]
    assert manifest["inputs"]["replays"][0]["attempt_settings"][0]["factory_state_sha256"] == "9" * 64
    if mismatch:
        assert "replay 1" in manifest["regeneration_provenance_missing"]
        assert not any("solve baseline" in cmd for cmd in manifest["commands"])
        assert str(src["replay"]) in manifest["saved_input_command"]
        return
    baseline = next(cmd for cmd in manifest["commands"] if "solve baseline" in cmd)
    assert "--alpha 2.5 --beta 0.5 --time-limit 73 --seed 99 --workers 1" in baseline
    assert "--no-normalize" in baseline and "--deterministic-time-limit 1.75" in baseline
    assert any("scenario build --name factory_demo_01 --seed 11" in cmd for cmd in manifest["commands"])
    assert any("--expected-factory-state " + "9" * 64 in cmd
               and "--deterministic-time-limit 0.4" in cmd for cmd in manifest["commands"])



def test_factory_cleanup_failure_is_saved_and_publishable(tmp_path, monkeypatch):
    from coe.research import replay_db, replay_factory
    from coe.research.replay import run_replay

    def fail(*_args):
        raise RuntimeError("forced cleanup failure")

    digest = "a" * 64
    adapter = replay_factory.FactoryReplayAdapter.__new__(replay_factory.FactoryReplayAdapter)
    adapter.source = "fixture"
    adapter.baseline_hash = "b" * 64
    adapter.factory_start = {"state_sha256": digest}
    adapter.resources = {"machines": {"M1"}}
    adapter.operation_count = 1
    monkeypatch.setattr(replay_factory, "_fork", lambda *_args, **_kwargs: 1)
    monkeypatch.setattr(adapter, "_provider", fail)
    monkeypatch.setattr(replay_db, "_remove_instances", fail)
    case = {"case_id": "fixture-event", "narrative": "M1 is down", "ground_truth": {
        "kind": "MACHINE", "machine_id": "M1", "occurred_at": 0}}
    src = inputs(tmp_path)
    src["replay"] = run_replay((case,), repeats=1, seed=17, client_mode="scripted",
                              output=src["replay"], adapter=adapter, policies=("structured",))

    result = json.loads(src["replay"].read_text())
    diagnostic = next(row for row in result["attempts"] if row["outcome"] == "CLEANUP_FAILURE")
    assert diagnostic["scope"] == "factory" and diagnostic["factory_state_sha256"] == digest
    assert diagnostic["recovery_eligible"] is False
    assert "forced cleanup failure" in diagnostic["error"]
    bundle = publish(**src, output=tmp_path / "publication")
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert len(manifest["inputs"]["replays"][0]["attempt_settings"]) == 2
