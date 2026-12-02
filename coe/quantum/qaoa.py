"""Seeded, locally simulated QAOA runner for sparse scheduling QUBOs."""

from dataclasses import dataclass
from math import isfinite
from time import monotonic
from typing import Callable

from .calibration import Calibration
from .qubo import Qubo


@dataclass(frozen=True)
class DepthSamples:
    counts: dict[str, int]
    optimizer_status: str
    build_seconds: float
    optimize_seconds: float
    sample_seconds: float


class _BudgetStop(Exception):
    def __init__(self, status: str):
        self.status = status


def qubo_to_ising(qubo: Qubo, p_sum: int, p_pair: int):
    """Return the diagonal Ising operator and omitted global offset."""
    from qiskit.quantum_info import SparsePauliOp

    coefficients = {}
    constant = 0.0
    for polynomial, scale in ((qubo.objective, 1), (qubo.one_start, p_sum),
                              (qubo.pair_penalty, p_pair)):
        constant += scale * polynomial.constant
        for key, value in polynomial.coefficients.items():
            coefficients[key] = coefficients.get(key, 0) + scale * value
    paulis = {}
    for (i, j), value in sorted(coefficients.items()):
        if not value:
            continue
        if i == j:
            constant += value / 2
            key = ("Z", (i,))
            paulis[key] = paulis.get(key, 0) - value / 2
        else:
            constant += value / 4
            for qubit in (i, j):
                key = ("Z", (qubit,))
                paulis[key] = paulis.get(key, 0) - value / 4
            key = ("ZZ", (i, j))
            paulis[key] = paulis.get(key, 0) + value / 4
    terms = [(label, list(indices), value)
             for (label, indices), value in sorted(paulis.items()) if value]
    operator = (SparsePauliOp.from_sparse_list(terms, num_qubits=len(qubo.placements))
                if terms else SparsePauliOp("I" * len(qubo.placements), coeffs=[0]))
    return operator.simplify(), constant


def _counts_in_index_order(counts: dict[str, int], width: int) -> dict[str, int]:
    output = {}
    for bits, count in counts.items():
        bits = bits.replace(" ", "")
        if len(bits) != width or any(bit not in "01" for bit in bits):
            raise ValueError(f"invalid sampled bitstring {bits!r}")
        output[bits[::-1]] = output.get(bits[::-1], 0) + int(count)
    return output


def _run_optimizer(fun, x0, *, max_iter: int, seconds: float,
                   clock: Callable[[], float] = monotonic):
    import numpy as np
    from scipy.optimize import minimize
    from qiskit_algorithms.optimizers import OptimizerResult

    start = clock()
    incumbent_x = None
    incumbent_fun = float("inf")
    evaluations = 0

    def guarded(x):
        nonlocal incumbent_x, incumbent_fun, evaluations
        if evaluations:
            if clock() - start >= seconds:
                raise _BudgetStop("TIME_LIMIT")
            if evaluations >= max_iter:
                raise _BudgetStop("ITERATION_LIMIT")
        value = float(fun(x))
        evaluations += 1
        if value < incumbent_fun:
            incumbent_x, incumbent_fun = np.asarray(x, dtype=float).copy(), value
        return value

    try:
        result = minimize(guarded, np.asarray(x0, dtype=float), method="COBYLA",
                          options={"maxiter": max(max_iter + 1, len(x0) + 2), "rhobeg": 0.5})
        if not result.success:
            raise RuntimeError(f"COBYLA failed: {result.message}")
        status = "TIME_LIMIT" if clock() - start >= seconds else "CONVERGED"
    except _BudgetStop as stop:
        status = stop.status
    if incumbent_x is None:
        raise RuntimeError("optimizer stopped before its first evaluation")
    result = OptimizerResult()
    result.x = incumbent_x.copy()
    result.fun = incumbent_fun
    result.nfev = evaluations
    return result, status


def run_depth(qubo: Qubo, calibration: Calibration, *, depth: int, shots: int,
              seed: int, max_iter: int, seconds: float) -> DepthSamples:
    import numpy as np

    if any(type(value) is not int or value < 1 for value in (depth, shots, max_iter)):
        raise ValueError("depth, shots, and max_iter must be positive integers")
    if type(seed) is not int or seed < 0 or not isfinite(seconds) or seconds <= 0:
        raise ValueError("seed must be nonnegative and seconds must be positive")

    from qiskit_aer import Aer
    from qiskit_aer.primitives import SamplerV2
    from qiskit_algorithms import QAOA
    from qiskit.transpiler import generate_preset_pass_manager

    build_start = monotonic()
    operator, _ = qubo_to_ising(qubo, calibration.p_sum, calibration.p_pair)
    backend = Aer.get_backend("aer_simulator")
    pass_manager = generate_preset_pass_manager(optimization_level=0, backend=backend,
                                                seed_transpiler=seed)
    sampler = SamplerV2(default_shots=shots, seed=seed,
                        options={"backend_options": {"method": "statevector",
                                                       "max_parallel_threads": 1}})
    initial = np.random.default_rng(seed).uniform(-np.pi / 2, np.pi / 2, 2 * depth)
    state = {"build_seconds": 0.0, "optimize_seconds": 0.0,
             "returned_at": None, "status": "CONVERGED"}

    def optimizer(fun, x0, jac=None, bounds=None):
        start = monotonic()
        state["build_seconds"] = start - build_start
        result, status = _run_optimizer(fun, x0, max_iter=max_iter, seconds=seconds)
        state["optimize_seconds"] = monotonic() - start
        state["returned_at"] = monotonic()
        state["status"] = status
        return result

    qaoa = QAOA(sampler, optimizer, reps=depth, initial_point=initial,
                transpiler=pass_manager)
    result = qaoa.compute_minimum_eigenvalue(operator)
    sample_seconds = max(0.0, monotonic() - state["returned_at"])
    counts = {bits: int(round(probability * shots))
              for bits, probability in result.eigenstate.items()}
    counts = _counts_in_index_order(counts, len(qubo.placements))
    if sum(counts.values()) != shots:
        raise ValueError("rounded QAOA eigenstate counts do not sum to requested shots")
    return DepthSamples(counts, state["status"], state["build_seconds"],
                        state["optimize_seconds"], sample_seconds)
