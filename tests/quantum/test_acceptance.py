import json
from pathlib import Path

import pytest

FIXTURE = Path("tests/fixtures/quantum/micro_instance.json")


@pytest.mark.quantum
@pytest.mark.slow
def test_canonical_benchmark_repeats_with_stable_results(tmp_path):
    pytest.importorskip("qiskit_aer")
    from coe.config import get_settings
    from coe.quantum.benchmark import benchmark

    settings = get_settings()
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    report1 = benchmark(FIXTURE, settings=settings, depths=(1, 2, 3), output=first)
    report2 = benchmark(FIXTURE, settings=settings, depths=(1, 2, 3), output=second)
    for report in (report1, report2):
        results = report["results"]
        assert results["reference"] == {
            "status": "OPTIMAL", "weighted_tardiness": 1, "makespan": 2}
        assert results["fixture"]["variable_count"] == 9
        assert [row["p"] for row in results["depths"]] == [1, 2, 3]
        assert any(row["feasible_rate"] > 0 for row in results["depths"])
    assert report1["results"] == report2["results"]
    assert report1["determinism_hash"] == report2["determinism_hash"]
    assert json.loads(first.read_text())["determinism_hash"] == report1["determinism_hash"]
