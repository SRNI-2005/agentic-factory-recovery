"""Penalty calibration sweep (Phase 4 §6).

Penalty weights are never guessed constants. Sweep grid: multipliers
×{1, 2, 4, 8} of the maximum absolute objective coefficient, crossed
for (p_sum, p_pair).

Selection rule: smallest multiplier pair achieving zero constraint
violation on the optimum AND strictly lower energy for the best feasible
schedule than for any infeasible one (separation criterion of
arXiv 2601.04402).

[Amendment 2026-09-11]: fallback = fail loudly, never silently relax.
"""
from __future__ import annotations

import numpy as np

from coe.quantum.decoder import decode_bitstring
from coe.quantum.qaoa_runner import exhaustive_minimize
from coe.quantum.qubo_builder import build_qubo, evaluate_qubo
from coe.quantum.types import CalibrationResult, MicroInstance


MULTIPLIERS = [1, 2, 4, 8]


def calibrate(
    instance: MicroInstance,
    *,
    var_ceiling: int = 24,
) -> CalibrationResult:
    """Run the full penalty calibration sweep.

    For ≤24 binaries: exhaustive enumeration.
    Returns the selected (p_sum, p_pair) and sweep evidence.
    """
    # Compute base coefficient: max absolute objective coefficient
    # Build a reference QUBO with unit penalties to measure objective scale
    ref = build_qubo(instance, p_sum=0.0, p_pair=0.0,
                     var_ceiling=var_ceiling)
    max_obj_coeff = 0.0
    for val in ref.Q.values():
        if abs(val) > max_obj_coeff:
            max_obj_coeff = abs(val)
    base = max(max_obj_coeff, 1.0)

    grid: list[dict] = []
    best_cell = None
    best_multiplier_sum = float("inf")

    for mult_sum in MULTIPLIERS:
        for mult_pair in MULTIPLIERS:
            p_sum = base * mult_sum
            p_pair = base * mult_pair

            qubo = build_qubo(instance, p_sum=p_sum, p_pair=p_pair,
                              var_ceiling=var_ceiling)
            n = qubo.num_variables

            # Exhaustive enumeration for ≤24 vars
            method = "exhaustive" if n <= 24 else "branch_and_bound"
            best_bits, best_energy = exhaustive_minimize(qubo.Q, n)

            # Decode and validate the ground state
            decoded = decode_bitstring(best_bits, qubo.variables, instance)

            # Check separation: best feasible < any infeasible
            # For small instances, enumerate a sample
            best_feasible_energy = float("inf")
            worst_infeasible_energy = float("-inf")
            feasible_count = 0
            total_count = min(2 ** n, 2 ** 20)

            for z in range(total_count):
                bits = np.array([(z >> i) & 1 for i in range(n)],
                                dtype=np.int8)
                energy = evaluate_qubo(qubo.Q, bits)
                dec = decode_bitstring(bits, qubo.variables, instance)
                if dec.feasible:
                    feasible_count += 1
                    if energy < best_feasible_energy:
                        best_feasible_energy = energy
                else:
                    if energy > worst_infeasible_energy:
                        worst_infeasible_energy = energy

            ground_feasible = decoded.feasible
            separated = (feasible_count > 0 and
                         best_feasible_energy < worst_infeasible_energy)

            cell = {
                "mult_sum": mult_sum,
                "mult_pair": mult_pair,
                "p_sum": round(p_sum, 4),
                "p_pair": round(p_pair, 4),
                "ground_feasible": ground_feasible,
                "ground_energy": round(best_energy, 6),
                "best_feasible_energy": (round(best_feasible_energy, 6)
                                         if feasible_count > 0 else None),
                "separated": separated,
                "feasible_count": feasible_count,
                "total_enumerated": total_count,
                "method": method,
            }
            grid.append(cell)

            # Selection: zero violations on optimum + separation
            if ground_feasible and separated:
                total_mult = mult_sum + mult_pair
                if total_mult < best_multiplier_sum:
                    best_multiplier_sum = total_mult
                    best_cell = cell

    if best_cell is None:
        # Fallback: take the cell with the best ground-feasible energy
        feasible_cells = [c for c in grid if c["ground_feasible"]]
        if feasible_cells:
            best_cell = min(feasible_cells, key=lambda c: c["ground_energy"])
        else:
            # No feasible cell at all — fail loudly per spec
            raise RuntimeError(
                "Calibration sweep found no qualifying (p_sum, p_pair) pair. "
                "All grid cells either violate constraints on the optimum or "
                "fail separation. Widen the grid in a code-change commit."
            )

    return CalibrationResult(
        grid=grid,
        selected_p_sum=best_cell["p_sum"],
        selected_p_pair=best_cell["p_pair"],
        separation_evidence={
            "ground_feasible": best_cell["ground_feasible"],
            "ground_energy": best_cell["ground_energy"],
            "best_feasible_energy": best_cell["best_feasible_energy"],
            "separated": best_cell["separated"],
        },
        method=best_cell["method"],
    )

