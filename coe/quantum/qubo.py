"""Sparse integer QUBO for the time-indexed research fixture."""

from dataclasses import dataclass, field
from itertools import combinations, pairwise, product
from types import MappingProxyType
from typing import Iterable, Mapping

from .fixture import Fixture
from .schedule import Placement


@dataclass(frozen=True)
class Polynomial:
    """An integer polynomial on binary variables, stored in upper-triangle form."""

    coefficients: Mapping[tuple[int, int], int]
    constant: int = 0

    def evaluate(self, bits: tuple[int, ...]) -> int:
        return self.constant + sum(value * bits[i] * bits[j]
                                   for (i, j), value in self.coefficients.items())


@dataclass
class _PolynomialBuilder:
    coefficients: dict[tuple[int, int], int] = field(default_factory=dict)
    constant: int = 0

    def add_constant(self, value: int) -> None:
        self.constant += value

    def add(self, i: int, j: int, value: int) -> None:
        key = (min(i, j), max(i, j))
        self.coefficients[key] = self.coefficients.get(key, 0) + value

    def freeze(self) -> Polynomial:
        return Polynomial(MappingProxyType({key: value for key, value in self.coefficients.items()
                                            if value}), self.constant)


@dataclass(frozen=True)
class Qubo:
    """Placement-indexed QUBO with objective and two additive violation terms.

    Bit vectors and binary strings use placement-index order, with index zero
    represented by the first string character.
    """

    placements: tuple[Placement, ...]
    objective: Polynomial
    one_start: Polynomial
    pair_penalty: Polynomial

    def _bits(self, bits: Iterable[int] | str) -> tuple[int, ...]:
        if isinstance(bits, str):
            if any(character not in "01" for character in bits):
                raise ValueError("binary string must contain only 0 and 1")
            normalized = tuple(int(character) for character in bits)
        else:
            try:
                normalized = tuple(bits)
            except TypeError as exc:
                raise ValueError("bits must be a bit vector or binary string") from exc
            if any(type(bit) is not int or bit not in (0, 1) for bit in normalized):
                raise ValueError("bits must contain only integer 0 or 1 values")
        if len(normalized) != len(self.placements):
            raise ValueError(f"expected {len(self.placements)} bits, got {len(normalized)}")
        return normalized

    def components(self, bits: Iterable[int] | str) -> tuple[int, int, int]:
        normalized = self._bits(bits)
        return (self.objective.evaluate(normalized), self.one_start.evaluate(normalized),
                self.pair_penalty.evaluate(normalized))

    def energy(self, bits: Iterable[int] | str, p_sum: int, p_pair: int) -> int:
        if type(p_sum) is not int or type(p_pair) is not int:
            raise ValueError("penalty weights must be integers")
        objective, one_start, pair_penalty = self.components(bits)
        return objective + p_sum * one_start + p_pair * pair_penalty


def build_qubo(fixture: Fixture, *, horizon: int, ceiling: int) -> Qubo:
    """Build a deterministic, head/tail-pruned sparse QUBO."""
    if type(horizon) is not int or horizon < 1:
        raise ValueError("horizon must be a positive integer")
    if type(ceiling) is not int or ceiling < 1:
        raise ValueError("variable ceiling must be a positive integer")

    placements: list[Placement] = []
    indices_by_operation: dict[str, list[int]] = {}
    operation_by_id = {op.operation_id: op for job in fixture.jobs for op in job.operations}
    ends: list[int] = []
    for job in sorted(fixture.jobs, key=lambda row: row.job_id):
        operations = job.operations
        minimums = [min(op.alternatives.values()) for op in operations]
        for position, operation in enumerate(operations):
            head = sum(minimums[:position])
            successor_tail = sum(minimums[position + 1:])
            indices = indices_by_operation.setdefault(operation.operation_id, [])
            for machine, duration in sorted(operation.alternatives.items()):
                latest = horizon - duration - successor_tail
                for start in range(head, latest + 1):
                    if len(placements) == ceiling:
                        raise ValueError(f"variable count exceeds ceiling {ceiling}")
                    indices.append(len(placements))
                    placements.append(Placement(operation.operation_id, machine, start))
                    ends.append(start + duration)
            if not indices:
                raise ValueError(f"empty placement domain for operation {operation.operation_id}")

    one_start = _PolynomialBuilder()
    pair_penalty = _PolynomialBuilder()
    objective = _PolynomialBuilder()
    # (sum(x) - 1)^2 = 1 - sum(x) + 2 * sum(x_i * x_j), since x_i^2 = x_i.
    for indices in indices_by_operation.values():
        one_start.add_constant(1)
        for i in indices:
            one_start.add(i, i, -1)
        for i, j in combinations(indices, 2):
            one_start.add(i, j, 2)

    for job in fixture.jobs:
        final_ids = indices_by_operation[job.operations[-1].operation_id]
        for i in final_ids:
            objective.add(i, i, job.weight * max(0, ends[i] - job.deadline))
        for prior, following in pairwise(job.operations):
            for i, j in product(indices_by_operation[prior.operation_id],
                                indices_by_operation[following.operation_id]):
                if ends[i] > placements[j].start:
                    pair_penalty.add(i, j, 1)

    for i, j in combinations(range(len(placements)), 2):
        a, b = placements[i], placements[j]
        if (a.operation_id != b.operation_id and a.machine_id == b.machine_id
                and a.start < ends[j] and b.start < ends[i]):
            pair_penalty.add(i, j, 1)

    return Qubo(tuple(placements), objective.freeze(), one_start.freeze(), pair_penalty.freeze())
