"""QUBO builder for the FJSP micro-instance (Phase 4 §5).

Time-indexed one-hot encoding with head/tail pruning.
Penalty terms: one-start, precedence, no-overlap (core triad).
Objective: weighted-tardiness surrogate (Lopez-Ruiz et al. 2025).

Variables: x[o, m, t] = 1 iff operation o starts on machine m at slot t.
Slots pruned to [head(o), T - tail(o)].

[Amendment 2026-09-11]: tail(o) includes o's own minimum duration.
[Amendment 2026-09-11]: ceiling lowered to 24 (from 32).
"""
from __future__ import annotations

import numpy as np

from coe.quantum.types import MicroInstance, QUBOResult, QUBOVariable


def build_qubo(
    instance: MicroInstance,
    *,
    p_sum: float = 10.0,
    p_pair: float = 10.0,
    var_ceiling: int = 24,
) -> QUBOResult:
    """Build a sparse QUBO matrix from the micro-instance.

    Returns the QUBO as a dict {(i,j): coefficient} plus variable metadata.
    Asserts variable count ≤ var_ceiling after pruning.
    """
    T = instance.horizon
    machines = instance.machines

    # Compute head/tail bounds for each operation
    ops_flat = []
    for job in instance.jobs:
        for op in job.operations:
            ops_flat.append((job, op))

    head = {}   # earliest feasible start
    tail = {}   # min duration of o + all successors

    for job in instance.jobs:
        # Forward pass: head
        cum = 0
        for op in job.operations:
            head[op.op_id] = cum
            min_dur = min(a["processing_time"] for a in op.alternatives)
            cum += min_dur

        # Backward pass: tail (includes o's own duration)
        cum = 0
        for op in reversed(job.operations):
            min_dur = min(a["processing_time"] for a in op.alternatives)
            cum += min_dur
            tail[op.op_id] = cum

    # Build variables with pruning
    variables: list[QUBOVariable] = []
    var_index = 0
    var_lookup: dict[tuple[str, str, int], int] = {}

    for job in instance.jobs:
        for op in job.operations:
            h = head[op.op_id]
            latest_start = T - tail[op.op_id]
            for alt in op.alternatives:
                m = alt["machine_id"]
                for t in range(h, latest_start + 1):
                    var = QUBOVariable(
                        op_id=op.op_id,
                        machine_id=m,
                        time_slot=t,
                        index=var_index,
                    )
                    variables.append(var)
                    var_lookup[(op.op_id, m, t)] = var_index
                    var_index += 1

    n = len(variables)
    assert n <= var_ceiling, (
        f"Post-pruning variable count {n} exceeds ceiling {var_ceiling}. "
        f"Reduce the micro-instance or increase QUANTUM_VAR_CEILING."
    )

    Q: dict[tuple[int, int], float] = {}

    def _add(i: int, j: int, val: float):
        """Add val to Q[min(i,j), max(i,j)] (upper-triangular QUBO)."""
        if abs(val) < 1e-12:
            return
        key = (min(i, j), max(i, j))
        Q[key] = Q.get(key, 0.0) + val

    # ----- 1. One-start constraint (§5.2.1) -----
    # For each operation: p_sum * (Σ x[o,m,t] - 1)²
    # = p_sum * (Σ x² - 2Σ x + 1 + 2 Σ_{i<j} x_i x_j)
    # Since x²=x: p_sum * (Σ x - 2Σ x + 1 + 2Σ x_i x_j)
    # = p_sum * (-Σ x + 1 + 2Σ x_i x_j)
    for job in instance.jobs:
        for op in job.operations:
            op_vars = [
                v.index for v in variables if v.op_id == op.op_id
            ]
            # Diagonal: -p_sum * x_i (from x² = x expansion)
            for vi in op_vars:
                _add(vi, vi, -p_sum)
            # Off-diagonal: 2 * p_sum * x_i * x_j
            for a in range(len(op_vars)):
                for b in range(a + 1, len(op_vars)):
                    _add(op_vars[a], op_vars[b], 2.0 * p_sum)

    # ----- 2. Precedence constraint (§5.2.2) -----
    # For consecutive ops (o_prev, o_next) in same job:
    # start(o_next) >= start(o_prev) + duration(o_prev)
    for job in instance.jobs:
        for idx in range(len(job.operations) - 1):
            op_prev = job.operations[idx]
            op_next = job.operations[idx + 1]
            for v_prev in variables:
                if v_prev.op_id != op_prev.op_id:
                    continue
                dur_prev = next(
                    a["processing_time"] for a in op_prev.alternatives
                    if a["machine_id"] == v_prev.machine_id
                )
                for v_next in variables:
                    if v_next.op_id != op_next.op_id:
                        continue
                    # Violation: next starts before prev finishes
                    if v_next.time_slot < v_prev.time_slot + dur_prev:
                        _add(v_prev.index, v_next.index, p_pair)

    # ----- 3. No-overlap constraint (§5.2.3) -----
    # For each machine, pairwise penalties for overlapping operations
    for m in machines:
        m_vars = [v for v in variables if v.machine_id == m]
        for a in range(len(m_vars)):
            va = m_vars[a]
            dur_a = next(
                alt["processing_time"]
                for job in instance.jobs
                for op in job.operations
                if op.op_id == va.op_id
                for alt in op.alternatives
                if alt["machine_id"] == m
            )
            for b in range(a + 1, len(m_vars)):
                vb = m_vars[b]
                if va.op_id == vb.op_id:
                    continue  # same operation, handled by one-start
                dur_b = next(
                    alt["processing_time"]
                    for job in instance.jobs
                    for op in job.operations
                    if op.op_id == vb.op_id
                    for alt in op.alternatives
                    if alt["machine_id"] == m
                )
                # Overlap: [t_a, t_a+dur_a) ∩ [t_b, t_b+dur_b) ≠ ∅
                if (va.time_slot < vb.time_slot + dur_b and
                        vb.time_slot < va.time_slot + dur_a):
                    _add(va.index, vb.index, p_pair)

    # ----- 4. Objective: weighted-tardiness surrogate (§5.3) -----
    # C_obj(x) = Σ_j w'_j * t * x[j_last, m, t] - offset
    # Linear terms on diagonal
    for job in instance.jobs:
        last_op = job.operations[-1]
        last_vars = [v for v in variables if v.op_id == last_op.op_id]
        if not last_vars:
            continue

        # Feasible completion window for normalization
        t_slots = [v.time_slot for v in last_vars]
        durs = [
            next(a["processing_time"] for a in last_op.alternatives
                 if a["machine_id"] == v.machine_id)
            for v in last_vars
        ]
        completions = [t + d for t, d in zip(t_slots, durs)]
        t_min = min(completions) if completions else 0
        t_max = max(completions) if completions else 1
        window = max(t_max - t_min, 1)
        w_prime = job.weight / window

        for v, completion in zip(last_vars, completions):
            # Linear cost: w' * completion_time (on diagonal, x²=x)
            _add(v.index, v.index, w_prime * completion)

    return QUBOResult(
        Q=Q,
        variables=variables,
        num_variables=n,
        horizon=T,
        p_sum=p_sum,
        p_pair=p_pair,
    )


def qubo_to_matrix(result: QUBOResult) -> np.ndarray:
    """Convert sparse QUBO dict to dense symmetric matrix."""
    n = result.num_variables
    mat = np.zeros((n, n), dtype=np.float64)
    for (i, j), val in result.Q.items():
        mat[i, j] += val
        if i != j:
            mat[j, i] += val
    return mat


def qubo_to_ising(Q: dict[tuple[int, int], float], n: int
                  ) -> tuple[np.ndarray, np.ndarray, float]:
    """Convert QUBO to Ising (h, J, offset).

    QUBO: E(x) = Σ Q_ij x_i x_j  (x ∈ {0,1})
    Ising: E(s) = Σ h_i s_i + Σ J_ij s_i s_j + offset  (s ∈ {-1,+1})

    Substitution: x = (1 + s) / 2
    """
    h = np.zeros(n, dtype=np.float64)
    J = np.zeros((n, n), dtype=np.float64)
    offset = 0.0

    for (i, j), val in Q.items():
        if i == j:
            # Q_ii * x_i = Q_ii * (1+s_i)/2 = Q_ii/2 + Q_ii/2 * s_i
            h[i] += val / 2
            offset += val / 2
        else:
            # Q_ij * x_i * x_j = Q_ij/4 * (1+s_i)(1+s_j)
            # = Q_ij/4 + Q_ij/4 * s_i + Q_ij/4 * s_j + Q_ij/4 * s_i*s_j
            J[i, j] += val / 4
            J[j, i] += val / 4
            h[i] += val / 4
            h[j] += val / 4
            offset += val / 4

    return h, J, offset


def evaluate_qubo(Q: dict[tuple[int, int], float], bitstring: np.ndarray) -> float:
    """Evaluate the QUBO energy for a given bitstring."""
    energy = 0.0
    for (i, j), val in Q.items():
        if i == j:
            energy += val * bitstring[i]
        else:
            energy += val * bitstring[i] * bitstring[j]
    return energy

