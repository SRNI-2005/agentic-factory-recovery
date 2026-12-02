from __future__ import annotations

import pytest
from types import SimpleNamespace
from math import inf, nan

from coe.quantum.calibration import Calibration
from coe.quantum.qubo import Polynomial, Qubo
from coe.quantum.schedule import Placement


def _qubo(coefficients, constant=3):
    return Qubo(
        placements=(Placement("a", "M1", 0), Placement("b", "M1", 0)),
        objective=Polynomial(coefficients, constant),
        one_start=Polynomial({}), pair_penalty=Polynomial({}),
    )


@pytest.mark.quantum
def test_ising_matches_every_classical_bitstring():
    pytest.importorskip("qiskit")
    from coe.quantum.qaoa import qubo_to_ising

    qubo = _qubo({(0, 0): 2, (1, 1): -4, (0, 1): 6}, constant=5)
    operator, offset = qubo_to_ising(qubo, p_sum=0, p_pair=0)
    for bits in ((0, 0), (0, 1), (1, 0), (1, 1)):
        basis = int("".join(map(str, bits[::-1])), 2)
        eigenvalue = operator.to_matrix()[basis, basis].real
        assert eigenvalue + offset == qubo.energy(bits, 0, 0)
    assert offset == 5 + 1 - 2 + 1.5


def test_count_bit_order():
    from coe.quantum.qaoa import _counts_in_index_order

    assert _counts_in_index_order({"10": 64}, 2) == {"01": 64}


@pytest.mark.parametrize("seconds", [nan, inf, -inf])
def test_run_depth_rejects_nonfinite_time_limit(seconds):
    from coe.quantum.qaoa import run_depth

    with pytest.raises(ValueError, match="seconds must be positive"):
        run_depth(None, None, depth=1, shots=64, seed=42, max_iter=2, seconds=seconds)


@pytest.mark.quantum
def test_optimizer_wall_timeout_keeps_incumbent():
    pytest.importorskip("qiskit")
    pytest.importorskip("scipy")
    from coe.quantum.qaoa import _run_optimizer

    ticks = iter((0.0, 0.0, 0.0, 2.0))
    seen = []
    def objective(x):
        seen.append(tuple(x))
        return float(sum(v * v for v in x))
    result, status = _run_optimizer(objective, [1.0, 1.0], max_iter=10,
                                    seconds=1, clock=lambda: next(ticks))
    assert status == "TIME_LIMIT"
    assert tuple(result.x) == tuple(seen[0])


@pytest.mark.quantum
def test_optimizer_iteration_limit_keeps_incumbent():
    pytest.importorskip("qiskit")
    pytest.importorskip("scipy")
    from coe.quantum.qaoa import _run_optimizer

    seen = []
    def objective(x):
        seen.append(tuple(x))
        return float(sum(v * v for v in x))
    result, status = _run_optimizer(objective, [1.0, 1.0], max_iter=1,
                                    seconds=100, clock=lambda: 0.0)
    assert status == "ITERATION_LIMIT"
    assert tuple(result.x) == tuple(seen[0])


@pytest.mark.quantum
def test_optimizer_returns_best_not_last_evaluation(monkeypatch):
    pytest.importorskip("qiskit")
    pytest.importorskip("scipy")
    import scipy.optimize
    from coe.quantum.qaoa import _run_optimizer

    def fake_minimize(fun, x0, **kwargs):
        fun(x0)
        fun([2.0])
        fun([3.0])
        return SimpleNamespace(success=True, message="ok", x=[3.0], fun=3.0)

    monkeypatch.setattr(scipy.optimize, "minimize", fake_minimize)
    result, status = _run_optimizer(lambda x: (x[0] - 2.0) ** 2, [1.0], max_iter=5,
                                    seconds=10, clock=lambda: 0.0)
    assert status == "CONVERGED"
    assert tuple(result.x) == (2.0,)
    assert result.fun == 0.0


@pytest.mark.quantum
@pytest.mark.parametrize("seed", [42])
def test_aer_fixed_seed(seed):
    pytest.importorskip("qiskit_aer")
    from qiskit_algorithms.optimizers import OptimizerResult
    from coe.quantum import qaoa
    from coe.quantum.calibration import Calibration

    qubo = _qubo({(0, 0): 1, (1, 1): 2, (0, 1): -1}, constant=0)
    calibration = Calibration(1, "enumeration", (), (1, 1), 1, 1, 0, 1.0)
    def fixed(fun, x0, *, max_iter, seconds):
        result = OptimizerResult()
        result.x = [0.2, -0.3]
        result.fun = float(fun(result.x))
        result.nfev = 1
        return result, "CONVERGED"
    original = qaoa._run_optimizer
    qaoa._run_optimizer = fixed
    try:
        first = qaoa.run_depth(qubo, calibration, depth=1, shots=64, seed=seed,
                               max_iter=10, seconds=30)
        second = qaoa.run_depth(qubo, calibration, depth=1, shots=64, seed=seed,
                                max_iter=10, seconds=30)
    finally:
        qaoa._run_optimizer = original
    assert sum(first.counts.values()) == 64
    assert first.counts == second.counts


@pytest.mark.quantum
def test_run_depth_keeps_budget_status_and_samples():
    pytest.importorskip("qiskit_aer")
    from coe.quantum.qaoa import run_depth

    qubo = _qubo({(0, 0): 1, (1, 1): 2, (0, 1): -1}, constant=0)
    calibration = Calibration(1, "enumeration", (), (1, 1), 1, 1, 0, 1.0)
    samples = run_depth(qubo, calibration, depth=1, shots=64, seed=42,
                        max_iter=2, seconds=30)
    assert samples.optimizer_status == "ITERATION_LIMIT"
    assert sum(samples.counts.values()) == 64


@pytest.mark.quantum
@pytest.mark.parametrize(
    ("status", "max_iter", "seconds"),
    [("TIME_LIMIT", 10, 1), ("ITERATION_LIMIT", 2, 30)],
)
def test_run_depth_budget_guards_sample_best_parameters(
    monkeypatch, status, max_iter, seconds
):
    pytest.importorskip("qiskit_aer")
    import qiskit_algorithms
    from coe.quantum import qaoa

    sampled_parameters = []

    class FakeQAOA:
        def __init__(self, sampler, optimizer, *, reps, initial_point, transpiler):
            self.optimizer = optimizer
            self.initial_point = initial_point

        def compute_minimum_eigenvalue(self, operator):
            result = self.optimizer(
                lambda x: {tuple(self.initial_point): 5.0,
                           (0.25, -0.25): 1.0, (0.9, 0.9): 8.0}.get(tuple(x), 5.0),
                self.initial_point, jac=None, bounds=None,
            )
            # Captured at the mocked sampler boundary, immediately before result creation.
            sampled_parameters.append(tuple(result.x))
            return SimpleNamespace(eigenstate={"00": 0.5, "11": 0.5})

    def fake_minimize(fun, x0, **kwargs):
        fun(x0)
        fun([0.25, -0.25])
        fun([0.9, 0.9])
        return SimpleNamespace(success=True, message="ok", x=[0.9, 0.9], fun=8.0)

    monkeypatch.setattr(qiskit_algorithms, "QAOA", FakeQAOA)
    monkeypatch.setattr("scipy.optimize.minimize", fake_minimize)
    real_optimizer = qaoa._run_optimizer
    clock = iter((0.0, 0.0, 2.0)) if status == "TIME_LIMIT" else iter((0.0,) * 8)
    monkeypatch.setattr(
        qaoa, "_run_optimizer",
        lambda fun, x0, *, max_iter, seconds: real_optimizer(
            fun, x0, max_iter=max_iter, seconds=seconds, clock=lambda: next(clock)
        ),
    )

    qubo = _qubo({(0, 0): 1, (1, 1): 2, (0, 1): -1}, constant=0)
    calibration = Calibration(1, "enumeration", (), (1, 1), 1, 1, 0, 1.0)
    samples = qaoa.run_depth(qubo, calibration, depth=1, shots=64, seed=42,
                             max_iter=max_iter, seconds=seconds)

    assert samples.optimizer_status == status
    assert sampled_parameters == [(0.25, -0.25)]
    assert sum(samples.counts.values()) == 64
