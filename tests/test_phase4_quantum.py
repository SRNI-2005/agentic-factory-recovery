"""Phase 4: Quantum Formulation tests (spec §12)."""
from pathlib import Path
import pytest

from coe.config import Settings
from coe.quantum.extractor import load_micro_instance
from coe.quantum.qubo_builder import build_qubo, evaluate_qubo, qubo_to_matrix
from coe.quantum.qaoa_runner import run_qaoa, exhaustive_minimize
from coe.quantum.decoder import decode_bitstring, validate_schedule
from coe.quantum.calibration import calibrate
from coe.quantum.benchmark import run_benchmark


def test_quantum_settings_defaults():
    s = Settings(_env_file=None)
    assert s.quantum_max_p == 3
    assert s.quantum_shots == 1024
    assert s.quantum_seed == 42
    assert s.quantum_time_limit_seconds == 300
    assert s.quantum_optimizer_max_iter == 1000
    assert s.quantum_var_ceiling == 24


def test_qubo_builder_on_brute_force_fixture():
    fixture_path = Path("tests/fixtures/quantum/brute_force.json")
    assert fixture_path.exists(), "brute_force.json fixture missing"

    micro = load_micro_instance(fixture_path)
    assert len(micro.jobs) == 2
    assert len(micro.machines) == 2

    qubo = build_qubo(micro)
    assert qubo.num_variables <= 24, f"Variables {qubo.num_variables} exceed ceiling 24"
    assert qubo.num_variables > 0

    # Convert to matrix
    M = qubo_to_matrix(qubo)
    assert M.shape == (qubo.num_variables, qubo.num_variables)


def test_brute_force_cross_validation():
    """Tier 2: Brute-force enumeration on short 2x2 fixture."""
    fixture_path = Path("tests/fixtures/quantum/brute_force.json")
    micro = load_micro_instance(fixture_path)
    qubo = build_qubo(micro)

    best_bits, min_energy = exhaustive_minimize(qubo.Q, qubo.num_variables)

    # Check evaluate_qubo gives identical cost
    eval_energy = evaluate_qubo(qubo.Q, best_bits)
    assert abs(min_energy - eval_energy) < 1e-6

    # Decode bitstring
    decoded = decode_bitstring(best_bits, qubo.variables, micro)
    validation = validate_schedule(decoded, micro)

    # Optimum must pass symbolic validation
    assert validation["one_start_violations"] == 0
    assert validation["precedence_violations"] == 0
    assert validation["overlap_violations"] == 0
    assert validation["is_feasible"] is True


def test_qaoa_runner_execution():
    """Test QAOA statevector simulation runs and returns expected structure."""
    fixture_path = Path("tests/fixtures/quantum/brute_force.json")
    micro = load_micro_instance(fixture_path)
    qubo = build_qubo(micro)

    result = run_qaoa(qubo, p=1, seed=42, shots=64, max_iter=25)
    assert result.p == 1
    assert len(result.samples) > 0
    assert len(result.samples[0][0]) == qubo.num_variables
    assert result.optimize_seconds >= 0.0
    assert result.sample_seconds >= 0.0


def test_calibration_sweep():
    """Test penalty calibration on brute-force fixture."""
    fixture_path = Path("tests/fixtures/quantum/brute_force.json")
    micro = load_micro_instance(fixture_path)

    calib = calibrate(micro)
    assert calib.selected_p_sum > 0
    assert calib.selected_p_pair > 0
    assert len(calib.grid) == 16  # 4x4 grid


def test_benchmark_smoke(tmp_path):
    """Tier 4: benchmark smoke on brute-force fixture."""
    fixture_path = Path("tests/fixtures/quantum/brute_force.json")
    out_file = tmp_path / "quantum_benchmark.json"

    report = run_benchmark(
        fixture_path,
        max_p=1,
        shots=32,
        max_iter=10,
        output_path=out_file,
    )
    assert out_file.exists()
    assert report.determinism_hash != ""
    assert len(report.depth_rows) == 1
    assert report.depth_rows[0]["p"] == 1
