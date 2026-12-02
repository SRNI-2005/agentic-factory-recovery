from __future__ import annotations

import pytest

from coe.quantum.calibration import Calibration
from coe.quantum.qubo import Polynomial, Qubo
from coe.quantum.schedule import Placement


def _qubo(coefficients, constant=3):
    return Qubo(
        placements=(Placement("a", "M1", 0), Placement("b", "M1", 0)),
        objective=Polynomial(coefficients, constant),
        one_start=Polynomial({}), pair_penalty=Polynomial({}),
    )


def test_ising_matches_every_classical_bitstring():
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


def test_optimizer_wall_timeout_keeps_incumbent():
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


def test_optimizer_iteration_limit_keeps_incumbent():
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
