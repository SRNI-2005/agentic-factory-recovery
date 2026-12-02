import builtins
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

FIXTURE = "tests/fixtures/quantum/micro_instance.json"


def test_quantum_cli_routes(monkeypatch, capsys, tmp_path):
    from coe import cli
    from coe.quantum import benchmark as module

    calls = []
    @dataclass
    class Calibration:
        method: str = "enumeration"
        p_sum: int = 1
        p_pair: int = 2

    calibration = Calibration()
    prepared = SimpleNamespace(
        fixture=SimpleNamespace(fixture_id="tiny", sha256="deadbeef"),
        reference=SimpleNamespace(status="OPTIMAL", weighted_tardiness=1, makespan=2),
        qubo=SimpleNamespace(placements=[None] * 9), calibration=calibration)
    monkeypatch.setattr(module, "prepare", lambda path, **kw: calls.append(("prepare", path, kw)) or prepared)

    class Samples:
        counts = {"0" * 9: 1}
        optimizer_status = "CONVERGED"
        build_seconds = optimize_seconds = sample_seconds = 0.0

    monkeypatch.setattr(module, "score_depth", lambda p, depth, samples, **kw: {"p": depth, "feasible_rate": 1.0})
    monkeypatch.setattr(module, "benchmark", lambda path, **kw: calls.append(("benchmark", path, kw)) or {
        "results": {"depths": [{"p": 1}]}, "determinism_hash": "abc"})
    monkeypatch.setattr("coe.quantum.qaoa.run_depth", lambda *a, **kw: calls.append(("run_depth", kw)) or Samples())
    monkeypatch.setattr("coe.quantum.benchmark.run_depth", lambda *a, **kw: Samples(), raising=False)

    cli.main(["quantum", "calibrate", "--fixture", FIXTURE])
    assert json.loads(capsys.readouterr().out)["calibration"] == {
        "method": "enumeration", "p_sum": 1, "p_pair": 2}
    cli.main(["quantum", "solve", "--fixture", FIXTURE, "--p", "2"])
    assert json.loads(capsys.readouterr().out)["result"]["p"] == 2
    output = tmp_path / "report.json"
    cli.main(["quantum", "benchmark", "--fixture", FIXTURE, "--out", str(output)])
    assert str(output) in capsys.readouterr().out
    assert [call[0] for call in calls] == ["prepare", "prepare", "run_depth", "benchmark"]
    assert calls[2][1]["depth"] == 2
    assert calls[3][2]["depths"] == (1, 2, 3)
    assert calls[3][2]["output"] == output


def test_quantum_cli_rejects_invalid_depth(capsys):
    from coe.cli import main

    with pytest.raises(SystemExit) as zero:
        main(["quantum", "solve", "--fixture", FIXTURE, "--p", "0"])
    assert zero.value.code == 2
    assert "positive" in capsys.readouterr().err
    with pytest.raises(SystemExit) as too_large:
        main(["quantum", "solve", "--fixture", FIXTURE, "--p", "4"])
    assert too_large.value.code == 2
    assert "quantum_max_p" in capsys.readouterr().err


def test_calibrate_needs_no_aer(monkeypatch, capsys):
    from coe.cli import main

    original_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name.startswith(("qiskit", "qiskit_aer")):
            raise ModuleNotFoundError("blocked optional runtime", name=name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    main(["quantum", "calibrate", "--fixture", FIXTURE])
    result = json.loads(capsys.readouterr().out)
    assert result["proof"]["reference"]["status"] == "OPTIMAL"
    assert result["calibration"]["method"] == "enumeration"


def test_quantum_settings_defaults_and_bounds():
    from pydantic import ValidationError

    from coe.config import Settings

    settings = Settings()
    assert (settings.quantum_max_p, settings.quantum_shots, settings.quantum_seed,
            settings.quantum_time_limit_seconds, settings.quantum_optimizer_max_iter,
            settings.quantum_var_ceiling) == (3, 1024, 42, 300, 1000, 24)
    with pytest.raises(ValidationError):
        Settings(quantum_shots=0)
    with pytest.raises(ValidationError):
        Settings(quantum_seed=-1)
