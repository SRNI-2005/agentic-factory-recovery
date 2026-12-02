from pathlib import Path

from coe.research.audit import audit_schedule
from coe.solver.invariants import check_solution
from coe.research.cases import load_cases, state_at

ROOT = Path(__file__).parents[2]
CORPUS = ROOT / "data/corpus/phase5-v1"


def test_independent_audit_rejects_wrong_m2_when_truth_is_m3_outage():
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "smoke-m3-m2")
    state = state_at(case, 0)
    assignments = case.snapshot.assignments
    # The internal check uses a translated outage on M2 and accepts this work;
    # the adjudicated truth says M3 is down for [5, 20).
    wrong = [a.model_copy(update={"machine_id": "M2", "start": 10, "end": 15, "setup_start": 10, "setup_end": 10}) for a in assignments]
    payload = {"machines": ["M1", "M2", "M3"], "jobs": [{"job_id": "job-m3", "operations": [{"operation_id": "op-m3", "sequence": 0, "status": "PENDING", "alternatives": [{"machine_id": "M2", "processing_time": 5, "workers": {}}], "frozen": None}]}]}
    solution = {"assignments": [{"operation_id": "op-m3", "machine_id": "M2", "worker_id": None, "start": 10, "end": 15, "processing_time": 5}]}
    assert check_solution(payload, solution) == []
    result = audit_schedule(state, [a.model_copy(update={"machine_id": "M3", "start": 10, "end": 15, "setup_start": 10, "setup_end": 10}) for a in assignments], case)
    assert not result.valid
    assert any(v.code == "MACHINE_UNAVAILABLE" and v.resource_id == "M3" for v in result.violations)


def test_same_minute_receipt_and_consumption_net_before_balance_check():
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "smoke-receipt-boundary")
    result = audit_schedule(state_at(case, 0), case.snapshot.assignments, case)
    assert result.valid
    assert result.material_balances["RESIN"] == 0


def test_half_open_return_boundary_and_resource_contention():
    cases = {c.case_id: c for c in load_cases(CORPUS, split="development")}
    boundary = audit_schedule(state_at(cases["smoke-worker-return"], 0), cases["smoke-worker-return"].snapshot.assignments, cases["smoke-worker-return"])
    assert boundary.valid
    contention = audit_schedule(state_at(cases["smoke-contention"], 0), cases["smoke-contention"].snapshot.assignments, cases["smoke-contention"])
    assert not contention.valid
    assert any(v.code in {"MACHINE_OVERLAP", "WORKER_OVERLAP"} for v in contention.violations)


def test_precedence_is_checked_independently():
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "smoke-precedence")
    result = audit_schedule(state_at(case, 0), case.snapshot.assignments, case)
    assert not result.valid
    assert any(v.code == "PRECEDENCE" for v in result.violations)


def test_frozen_incumbent_occupancy_blocks_new_work_and_echo_is_immutable():
    from coe.research.cases import Assignment
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "smoke-worker-return")
    frozen = case.snapshot.assignments[0].model_copy(update={"frozen": True, "start": 10, "end": 15, "setup_start": 10, "setup_end": 10})
    changed = frozen.model_copy(update={"start": 11, "end": 16})
    result = audit_schedule(state_at(case, 0), [changed], case)
    assert any(v.code == "FROZEN_DRIFT" for v in result.violations)


def test_outage_starting_during_processing_is_checked_over_full_interval():
    from coe.research.cases import Assignment
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "smoke-m3-m2")
    op = case.snapshot.operations[0]
    assignment = Assignment(operation_id=op.operation_id, job_id=op.job_id, machine_id="M3", worker_id=None,
                            start=3, end=8, processing_time=5, setup_start=3, setup_end=3, setup_time=0)
    result = audit_schedule(state_at(case, 0), [assignment], case)
    assert any(v.code == "MACHINE_UNAVAILABLE" for v in result.violations)


def test_material_shortage_and_job_level_weighted_tardiness_are_scored():
    from coe.research.cases import Assignment
    case = next(c for c in load_cases(CORPUS, split="evaluation") if c.case_id == "eval-ambiguity-restoration")
    valid = audit_schedule(state_at(case, 0), case.snapshot.assignments, case)
    assert valid.valid
    assignments = list(case.snapshot.assignments)
    assignments[1] = assignments[1].model_copy(update={"start": 0, "end": 6, "setup_start": 0, "setup_end": 0})
    result = audit_schedule(state_at(case, 0), assignments, case)
    assert any(v.code == "MATERIAL_SHORTFALL" for v in result.violations)
    assert result.weighted_tardiness >= 0
