from pathlib import Path

import pytest

from coe.quantum.fixture import Fixture, load_fixture
from coe.quantum.qubo import build_qubo
from coe.quantum.schedule import Placement, enumerate_schedules, score_schedule


MICRO = Path("tests/fixtures/quantum/micro_instance.json")


def _bits(qubo, *placements):
    selected = {(p.operation_id, p.machine_id, p.start) for p in placements}
    return tuple(int((p.operation_id, p.machine_id, p.start) in selected)
                 for p in qubo.placements)


def test_canonical_pruning():
    fixture = load_fixture(MICRO)
    qubo = build_qubo(fixture, horizon=2, ceiling=9)
    assert len(qubo.placements) == 9
    with pytest.raises(ValueError, match="ceiling"):
        build_qubo(fixture, horizon=2, ceiling=8)

    touching = _bits(qubo, Placement("A-1", "M1", 0), Placement("A-2", "M2", 1),
                     Placement("B-1", "M1", 1), Placement("C-1", "M2", 0))
    assert qubo.components(touching)[1:] == (0, 0)


def test_penalty_components():
    fixture = load_fixture(MICRO)
    qubo = build_qubo(fixture, horizon=2, ceiling=9)
    assert qubo.components((0,) * 9)[1:] == (4, 0)  # one missing start per operation

    two_starts = _bits(qubo, Placement("A-1", "M1", 0), Placement("A-2", "M1", 1),
                       Placement("A-2", "M2", 1), Placement("B-1", "M2", 0),
                       Placement("C-1", "M2", 1))
    assert qubo.components(two_starts)[1:] == (1, 1)

    # A slower selected predecessor can overrun the pruned minimum head.
    data = load_fixture(MICRO).model_dump()
    data["jobs"][0]["operations"][0]["alternatives"] = {"M1": 2, "M2": 1}
    delayed = Fixture.model_validate(data)
    reversed_qubo = build_qubo(delayed, horizon=3, ceiling=24)
    reversed_bits = _bits(reversed_qubo, Placement("A-1", "M1", 0),
                          Placement("A-2", "M2", 1), Placement("B-1", "M1", 2),
                          Placement("C-1", "M2", 0))
    assert reversed_qubo.components(reversed_bits)[1:] == (0, 1)

    overlap = _bits(qubo, Placement("A-1", "M1", 0), Placement("A-2", "M2", 1),
                    Placement("B-1", "M1", 0), Placement("C-1", "M2", 0))
    assert qubo.components(overlap)[1:] == (0, 1)


def test_tardiness_uses_selected_machine_duration():
    data = load_fixture(MICRO).model_dump()
    data["jobs"][0]["deadline"] = 2
    data["jobs"][0]["weight"] = 2
    data["jobs"][0]["operations"][0]["alternatives"] = {"M1": 1}
    data["jobs"][0]["operations"][1]["alternatives"] = {"M1": 1, "M2": 2}
    fixture = Fixture.model_validate(data)
    qubo = build_qubo(fixture, horizon=4, ceiling=24)
    short = _bits(qubo, Placement("A-1", "M1", 0), Placement("A-2", "M1", 1),
                  Placement("B-1", "M2", 0), Placement("C-1", "M2", 0))
    long = _bits(qubo, Placement("A-1", "M1", 0), Placement("A-2", "M2", 1),
                 Placement("B-1", "M1", 0), Placement("C-1", "M2", 0))
    assert qubo.components(short)[0] == 0
    assert qubo.components(long)[0] == 2


def test_sparse_energy_matches_legal_schedule():
    fixture = load_fixture(MICRO)
    qubo = build_qubo(fixture, horizon=2, ceiling=9)
    for schedule in enumerate_schedules(fixture, horizon=2):
        bits = _bits(qubo, *schedule)
        assert qubo.components(bits)[0] == score_schedule(
            fixture, schedule, horizon=2
        ).weighted_tardiness
        assert qubo.components(bits)[1:] == (0, 0)
        assert qubo.energy(bits, 1, 1) == qubo.components(bits)[0]


def test_binary_string_uses_placement_index_order():
    qubo = build_qubo(load_fixture(MICRO), horizon=2, ceiling=9)
    assert qubo.components("100000000") == qubo.components((1, 0, 0, 0, 0, 0, 0, 0, 0))


@pytest.mark.parametrize("bits", [(0,) * 8, (0,) * 10, (0, 0, 0, 0, 0, 0, 0, 0, 2),
                                   (0, 0, 0, 0, 0, 0, 0, 0, True), "0000000x0"])
def test_components_reject_malformed_bit_vectors(bits):
    qubo = build_qubo(load_fixture(MICRO), horizon=2, ceiling=9)
    with pytest.raises(ValueError):
        qubo.components(bits)
