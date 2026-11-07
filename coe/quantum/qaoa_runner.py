"""QAOA runner using hand-rolled statevector simulation (Phase 4 §7).

[Amendment 2026-09-11]: uses hand-rolled QAOA ansatz optimized by
scipy.optimize.COBYLA — reproduces the same circuit semantics as
qiskit_algorithms.QAOA with zero extra dependencies.

The QAOA circuit for a QUBO/Ising problem:
1. Start with |+⟩^n (equal superposition)
2. Apply cost unitary: exp(-i γ C) where C is the Ising Hamiltonian
3. Apply mixer unitary: exp(-i β Σ X_i)
4. Repeat for p layers
5. Sample from |ψ|²

Determinism contract: identical fixture + seed + parameters → identical results.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize

from coe.quantum.qubo_builder import qubo_to_ising, evaluate_qubo
from coe.quantum.types import QUBOResult


@dataclass
class QAOARun:
    """Result of a single QAOA run."""
    p: int
    optimal_params: list[float]
    samples: list[tuple[np.ndarray, float]]  # (bitstring, probability)
    optimizer_status: str
    optimize_seconds: float
    sample_seconds: float
    fun: float


def _cost_diagonal(h: np.ndarray, J: np.ndarray, n: int) -> np.ndarray:
    """Compute the diagonal of the cost Hamiltonian in the computational basis.

    For the Ising model H_C = Σ h_i Z_i + Σ J_ij Z_i Z_j,
    in the computational basis |z⟩, Z_i|z⟩ = (-1)^{z_i}|z⟩.
    """
    N = 2 ** n
    diag = np.zeros(N, dtype=np.float64)

    for z in range(N):
        # Convert integer to spin values: s_i = (-1)^{bit_i}
        bits = np.array([(z >> i) & 1 for i in range(n)], dtype=np.float64)
        spins = 1 - 2 * bits  # 0 → +1, 1 → -1

        energy = np.dot(h, spins)
        for i in range(n):
            for j in range(i + 1, n):
                if abs(J[i, j]) > 1e-12:
                    energy += J[i, j] * spins[i] * spins[j]

        diag[z] = energy

    return diag


def _apply_cost_unitary(statevector: np.ndarray, cost_diag: np.ndarray,
                        gamma: float) -> np.ndarray:
    """Apply exp(-i γ H_C) to the statevector (diagonal in comp. basis)."""
    return statevector * np.exp(-1j * gamma * cost_diag)


def _apply_mixer_unitary(statevector: np.ndarray, n: int,
                         beta: float) -> np.ndarray:
    """Apply exp(-i β Σ X_i) to the statevector.

    Each X_i acts independently: exp(-i β X_i) = cos(β)I - i sin(β)X_i.
    Apply sequentially for each qubit.
    """
    N = 2 ** n
    sv = statevector.copy()

    cos_b = np.cos(beta)
    sin_b = np.sin(beta)

    for qubit in range(n):
        new_sv = np.zeros(N, dtype=np.complex128)
        mask = 1 << qubit
        for z in range(N):
            z_flip = z ^ mask
            new_sv[z] += cos_b * sv[z] - 1j * sin_b * sv[z_flip]
        sv = new_sv

    return sv


def _qaoa_statevector(params: np.ndarray, n: int, p: int,
                      cost_diag: np.ndarray) -> np.ndarray:
    """Compute the QAOA statevector for given parameters.

    params = [γ_1, ..., γ_p, β_1, ..., β_p]
    """
    gammas = params[:p]
    betas = params[p:]

    N = 2 ** n
    # Start with |+⟩^n
    sv = np.full(N, 1.0 / np.sqrt(N), dtype=np.complex128)

    for layer in range(p):
        sv = _apply_cost_unitary(sv, cost_diag, gammas[layer])
        sv = _apply_mixer_unitary(sv, n, betas[layer])

    return sv


def _expectation(params: np.ndarray, n: int, p: int,
                 cost_diag: np.ndarray) -> float:
    """Compute ⟨ψ(params)|H_C|ψ(params)⟩."""
    sv = _qaoa_statevector(params, n, p, cost_diag)
    probs = np.abs(sv) ** 2
    return float(np.dot(probs, cost_diag))


def run_qaoa(
    qubo_result: QUBOResult,
    *,
    p: int = 1,
    shots: int = 1024,
    seed: int = 42,
    max_iter: int = 1000,
    time_limit: float = 300.0,
) -> QAOARun:
    """Run QAOA at a given depth on the QUBO.

    Uses statevector simulation (exact for ≤24 qubits) with COBYLA optimizer.
    """
    n = qubo_result.num_variables
    h, J, offset = qubo_to_ising(qubo_result.Q, n)

    # Precompute cost diagonal
    t_build = time.monotonic()
    cost_diag = _cost_diagonal(h, J, n)
    build_time = time.monotonic() - t_build

    # Optimize
    rng = np.random.RandomState(seed + p)
    initial_params = rng.uniform(-np.pi, np.pi, 2 * p)

    t_opt = time.monotonic()
    opt_status = "CONVERGED"

    result = minimize(
        _expectation,
        initial_params,
        args=(n, p, cost_diag),
        method="COBYLA",
        options={"maxiter": max_iter, "rhobeg": 0.5},
    )

    optimize_time = time.monotonic() - t_opt

    if not result.success:
        if result.nfev >= max_iter:
            opt_status = "ITERATION_LIMIT"
        else:
            opt_status = "COBYLA_FAIL"

    # Sample
    t_sample = time.monotonic()
    sv = _qaoa_statevector(result.x, n, p, cost_diag)
    probs = np.abs(sv) ** 2

    # Seed-pinned sampling
    sample_rng = np.random.RandomState(seed + p + 1000)
    counts: dict[int, int] = {}
    N = 2 ** n
    indices = sample_rng.choice(N, size=shots, p=probs)
    for idx in indices:
        counts[idx] = counts.get(idx, 0) + 1

    # Convert to bitstrings with probabilities
    samples = []
    for z, count in sorted(counts.items(), key=lambda x: -x[1]):
        bits = np.array([(z >> i) & 1 for i in range(n)], dtype=np.int8)
        samples.append((bits, count / shots))

    sample_time = time.monotonic() - t_sample

    return QAOARun(
        p=p,
        optimal_params=result.x.tolist(),
        samples=samples,
        optimizer_status=opt_status,
        optimize_seconds=round(optimize_time, 6),
        sample_seconds=round(sample_time, 6),
        fun=float(result.fun),
    )


def exhaustive_minimize(Q: dict[tuple[int, int], float],
                        n: int) -> tuple[np.ndarray, float]:
    """Exhaustive enumeration of all 2^n bitstrings (§6, ≤24 vars)."""
    best_bits = np.zeros(n, dtype=np.int8)
    best_energy = float("inf")

    for z in range(2 ** n):
        bits = np.array([(z >> i) & 1 for i in range(n)], dtype=np.int8)
        energy = evaluate_qubo(Q, bits)
        if energy < best_energy:
            best_energy = energy
            best_bits = bits.copy()

    return best_bits, best_energy

