"""Exact penalty calibration for the sparse scheduling QUBO."""

from dataclasses import dataclass
from typing import TypeAlias

from .qubo import Polynomial, Qubo


@dataclass(frozen=True)
class GridCell:
    sum_multiplier: int
    pair_multiplier: int
    p_sum: int
    p_pair: int
    best_feasible: int | None
    feasible_count: int
    best_infeasible: int | None
    infeasible_count: int
    feasible_ground_state_share: float


@dataclass(frozen=True)
class Calibration:
    base: int
    method: str
    grid: tuple[GridCell, ...]
    selected: tuple[int, int]
    p_sum: int
    p_pair: int
    minimum_energy: int
    feasible_ground_state_share: float


_Minima: TypeAlias = tuple[int | None, int, int | None, int]


def _base(qubo: Qubo) -> int:
    return max(1, max((abs(value) for value in qubo.objective.coefficients.values()), default=0))


def _method(width: int) -> str:
    return "enumeration" if width <= 24 else "branch_and_bound"


def _terms(qubo: Qubo, p_sum: int, p_pair: int) -> tuple[int, dict[tuple[int, int], int]]:
    coefficients: dict[tuple[int, int], int] = {}
    constant = (qubo.objective.constant + p_sum * qubo.one_start.constant
                + p_pair * qubo.pair_penalty.constant)
    for polynomial, scale in ((qubo.objective, 1), (qubo.one_start, p_sum),
                              (qubo.pair_penalty, p_pair)):
        for key, value in polynomial.coefficients.items():
            coefficients[key] = coefficients.get(key, 0) + scale * value
    return constant, {key: value for key, value in coefficients.items() if value}


def _record(current: tuple[int | None, int], energy: int) -> tuple[int, int]:
    best, count = current
    if best is None or energy < best:
        return energy, 1
    if energy == best:
        return best, count + 1
    return best, count


def _enumerate_many(qubo: Qubo, weights: tuple[tuple[int, int], ...]) -> tuple[_Minima, ...]:
    """Scan vectors once in Gray order and update every requested grid cell."""
    width = len(qubo.placements)
    bits = [0] * width
    polys = (qubo.objective, qubo.one_start, qubo.pair_penalty)
    values = [poly.constant for poly in polys]
    incidences: list[list[tuple[int, int, int]]] = [[] for _ in range(width)]
    for kind, poly in enumerate(polys):
        for (i, j), coeff in poly.coefficients.items():
            incidences[i].append((kind, j, coeff))
            if i != j:
                incidences[j].append((kind, i, coeff))

    stats = [[None, 0, None, 0] for _ in weights]
    for step in range(1 << width):
        if step:
            bit = (step & -step).bit_length() - 1
            old, new = bits[bit], 1 - bits[bit]
            for kind, other, coeff in incidences[bit]:
                delta = coeff * (new - old) * (1 if other == bit else bits[other])
                values[kind] += delta
            bits[bit] = new
        obj, one, pair = values
        feasible = one == pair == 0
        for index, (p_sum, p_pair) in enumerate(weights):
            row = stats[index]
            energy = obj + p_sum * one + p_pair * pair
            offset = 0 if feasible else 2
            row[offset], row[offset + 1] = _record((row[offset], row[offset + 1]), energy)
    return tuple(tuple(row) for row in stats)


def _enumerate(qubo: Qubo, p_sum: int, p_pair: int) -> _Minima:
    """Exact single-cell enumeration, also useful for independent checks."""
    return _enumerate_many(qubo, ((p_sum, p_pair),))[0]


def _enumerate_grid(qubo: Qubo, base: int) -> list[tuple[int, int, int, int, _Minima]]:
    cells = [(s, p, base * s, base * p) for s in range(1, 5) for p in range(1, 5)]
    results = _enumerate_many(qubo, tuple((row[2], row[3]) for row in cells))
    return [(*cell, result) for cell, result in zip(cells, results)]


def _branch_and_bound(qubo: Qubo, p_sum: int, p_pair: int) -> _Minima:
    """Exact binary branch-and-bound; strict pruning preserves all minimizer ties."""
    width = len(qubo.placements)
    constant, terms = _terms(qubo, p_sum, p_pair)
    bits = [-1] * width
    best_f = best_i = None
    count_f = count_i = 0

    def lower_bound() -> int:
        bound = constant
        for (i, j), coefficient in terms.items():
            left, right = bits[i], bits[j]
            if left == 0 or right == 0:
                continue
            if left == 1 and right == 1:
                bound += coefficient
            elif left == -1 and right == -1 and i == j:
                bound += min(0, coefficient)
            else:
                bound += min(0, coefficient)
        return bound

    def visit(index: int) -> None:
        nonlocal best_f, best_i, count_f, count_i
        bound = lower_bound()
        if best_f is not None and best_i is not None and bound > best_f and bound > best_i:
            return
        if index == width:
            vector = tuple(bits)
            obj, one, pair = qubo.components(vector)
            energy = obj + p_sum * one + p_pair * pair
            if one == pair == 0:
                best_f, count_f = _record((best_f, count_f), energy)
            else:
                best_i, count_i = _record((best_i, count_i), energy)
            return
        bits[index] = 0
        visit(index + 1)
        bits[index] = 1
        visit(index + 1)
        bits[index] = -1

    visit(0)
    return best_f, count_f, best_i, count_i


def _ground_share(result: _Minima) -> float:
    best_f, count_f, best_i, count_i = result
    if best_f is None:
        return 0.0
    if best_i is None or best_f < best_i:
        return 1.0
    if best_f > best_i:
        return 0.0
    return count_f / (count_f + count_i)


def calibrate(qubo: Qubo) -> Calibration:
    """Choose the simplest grid weights that strictly separate feasible states."""
    base = _base(qubo)
    method = _method(len(qubo.placements))
    if method == "enumeration":
        raw = _enumerate_grid(qubo, base)
    else:
        raw = [(s, p, base * s, base * p,
                _branch_and_bound(qubo, base * s, base * p))
               for s in range(1, 5) for p in range(1, 5)]
    cells = tuple(GridCell(s, p, p_sum, p_pair, result[0], result[1], result[2],
                           result[3], _ground_share(result))
                  for s, p, p_sum, p_pair, result in raw)
    eligible = [cell for cell in cells if cell.best_feasible is not None
                and cell.best_infeasible is not None
                and cell.best_feasible < cell.best_infeasible]
    if not eligible:
        raise ValueError("checked 4x4 calibration grid: no strict feasible/infeasible separation")
    selected_cell = min(eligible, key=lambda cell: (cell.sum_multiplier + cell.pair_multiplier,
                                                     cell.sum_multiplier))
    return Calibration(base, method, cells,
                       (selected_cell.sum_multiplier, selected_cell.pair_multiplier),
                       selected_cell.p_sum, selected_cell.p_pair,
                       selected_cell.best_feasible,
                       selected_cell.feasible_ground_state_share)
