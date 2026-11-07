"""Phase 5: Integration & Benchmarking tests (spec §9)."""
from pathlib import Path
import json
import pytest

from coe.config import Settings
from coe.agents.state import RecoveryState
from coe.dashboard.data import node_latency_summary, quantum_benchmark_report
from coe.benchmark.harness import build_solver_comparison, publish_bundle


def test_phase5_settings_defaults():
    s = Settings(_env_file=None)
    assert s.quantum_shadow_enabled is False
    assert s.e2e_repeats == 10
    assert s.publish_output_dir == "publication/"


def test_recovery_state_phase5_fields():
    state = RecoveryState(instance_name="test_inst")
    assert state.quantum_shadow_json is None
    assert state.node_timings == []

    # Verify custom updates
    state_updated = state.model_copy(update={
        "quantum_shadow_json": {"status": "OK"},
        "node_timings": [{"node": "translate", "elapsed_ms": 120.5}],
    })
    assert state_updated.quantum_shadow_json == {"status": "OK"}
    assert len(state_updated.node_timings) == 1
    assert state_updated.node_timings[0]["node"] == "translate"


def test_node_latency_summary():
    timings = [
        {"node": "translate", "elapsed_ms": 100.0},
        {"node": "strategy", "elapsed_ms": 300.0},
        {"node": "solve_node", "elapsed_ms": 600.0},
    ]
    summary = node_latency_summary(timings)
    assert len(summary) == 3
    # Sorted by elapsed_ms descending
    assert summary[0]["node"] == "solve_node"
    assert summary[0]["pct"] == 60.0
    assert summary[1]["node"] == "strategy"
    assert summary[1]["pct"] == 30.0
    assert summary[2]["node"] == "translate"
    assert summary[2]["pct"] == 10.0


def test_quantum_benchmark_report_loader(tmp_path):
    report_file = tmp_path / "quantum_benchmark.json"
    report_file.write_text('{"num_variables": 12, "optimal_cost": 4.5}')

    rep = quantum_benchmark_report(report_file)
    assert rep is not None
    assert rep["num_variables"] == 12
    assert rep["optimal_cost"] == 4.5

    # Non-existent file returns None
    missing = quantum_benchmark_report(tmp_path / "non_existent.json")
    assert missing is None


def test_solver_comparison_builder(tmp_path):
    report_file = tmp_path / "quantum_benchmark.json"
    sample_report = {
        "cpsat_ground_truth": {
            "status": "OPTIMAL",
            "makespan": 14,
            "tardiness": 0,
            "solve_seconds": 0.05,
        },
        "depth_rows": [
            {
                "p": 1,
                "build_seconds": 0.01,
                "optimize_seconds": 0.1,
                "sample_seconds": 0.02,
                "feasible_rate": 0.8,
                "decoded_makespan": 14,
                "decoded_tardiness": 0,
                "cp_sat_gap_makespan": 0.0,
                "optimizer_status": "CONVERGED",
            }
        ]
    }
    report_file.write_text(json.dumps(sample_report))

    out_csv = tmp_path / "solver_comparison.csv"
    res = build_solver_comparison(report_file, output_path=out_csv)
    assert out_csv.exists()
    content = out_csv.read_text()
    assert "CP-SAT" in content
    assert "QAOA" in content
    assert len(res["rows"]) == 2


def test_publish_bundle(tmp_path):
    out_dir = tmp_path / "publication"
    bundle = publish_bundle(output_dir=out_dir)
    assert out_dir.exists()
    assert (out_dir / "manifest.json").exists()
    assert "manifest" in bundle
