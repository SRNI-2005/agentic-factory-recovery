import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from coe.research.clarification_study import load_study_cases, run_clarification_study


CORPUS = Path(__file__).parents[2] / "data/corpus/clarification-v1"
SHARED = "shared_work_continuation"
HOLD = "immediate_question_hold"
TOP = "top_interpretation"
ROBUST = "robust_schedule"


def _op(name, machines, *, duration=2, **kwargs):
    return {
        "operation_id": name, "job_id": name, "sequence": 0, **kwargs,
        "alternatives": [
            {"machine_id": machine, "processing_time": duration} for machine in machines
        ],
    }


def _assignment(name, machine, start, end, *, frozen=False):
    return {
        "operation_id": name, "job_id": name, "machine_id": machine,
        "start": start, "end": end, "setup_start": start, "setup_end": start,
        "processing_time": end - start, "setup_time": 0, "frozen": frozen,
    }


def _case(*, draws=(1, 3), minimum=2):
    return {
        "case_id": "nonzero-machine-ambiguity",
        "split": "development",
        "clarification": {
            "event_time": 10, "reply_min": 11, "reply_max": 12, "horizon": 18,
            "max_weighted_tardiness": 20, "min_productive_minutes": minimum,
            "hypotheses": ["m1-down", "m3-down"],
            "unavailable_machines": {
                "m1-down": {"M1": [[10, 18]]},
                "m3-down": {"M3": [[10, 18]]},
            },
            "snapshot": {
                "horizon": 18, "machines": ["M1", "M2", "M3", "M4"], "workers": [],
                "operations": [
                    _op("common", ["M2"]),
                    _op("ambiguous", ["M1", "M3"], release=12, due=14),
                ],
                "assignments": [],
            },
        },
        "reply": {"kind": "modeled", "hypothesis": "m3-down"},
        "truth": {"hypothesis": "m3-down", "unavailable_machines": {"M3": [[10, 18]]}},
        "reply_draws": list(draws),
    }


def _run(tmp_path, case):
    return json.loads(run_clarification_study([case], seed=7, output=tmp_path).read_text())


def _rows(result):
    return {(row["policy"], row["reply_delay"]): row for row in result["rows"]}


def _placements(row):
    return {
        a["operation_id"]: (a["machine_id"], a["setup_start"], a["start"], a["end"])
        for a in row["assignments"]
    }


def test_timely_and_late_modeled_replies_on_absolute_clock(tmp_path):
    case = _case(draws=(1, 2, 3))
    # Force the timely continuation to start at the expiry minute, and make a
    # late replan feasible only at/after the actual reply.
    case["clarification"]["snapshot"]["operations"][1]["due"] = 15
    case["clarification"]["max_weighted_tardiness"] = 0
    rows = _rows(_run(tmp_path, case))
    timely, late = rows[SHARED, 1], rows[SHARED, 3]

    assert timely["deadline"] == late["deadline"] == 12
    assert [timely["reply_time"], late["reply_time"]] == [11, 13]
    assert timely["clarification_deadline_missed"] is False
    assert late["clarification_deadline_missed"] is True
    assert _placements(timely)["common"] == _placements(late)["common"] == ("M2", 10, 10, 12)
    assert _placements(timely)["ambiguous"][:3] == ("M1", 12, 12)
    assert _placements(late)["ambiguous"] == ("M1", 13, 13, 15)
    assert [step["reason"] for step in timely["decisions"]] == ["prefix", "continuation"]
    assert [step["reason"] for step in late["decisions"]] == ["prefix", "deadline", "reply"]
    assert [step["reason"] for step in rows[SHARED, 2]["decisions"]] == ["prefix", "continuation"]
    assert late["weighted_tardiness"] == 0
    assert late["job_due_date_misses"] == 0


def test_no_productive_prefix_falls_back_to_hold_and_uses_full_feasible_proof(tmp_path):
    rows = _rows(_run(tmp_path, _case(draws=(1,), minimum=3)))
    hold = rows[HOLD, 1]
    fallback = rows[SHARED, 1]
    assert fallback["deadline"] is None
    assert fallback["deadline_status"] == "NO_FEASIBLE_TIME"
    for row in (hold, fallback):
        assert {name for name in _placements(row)} == {"common", "ambiguous"}
        assert all(placement[1] >= 11 for placement in _placements(row).values())
        assert row["no_plan"] is False
        assert row["audit_valid"] is True
        assert row["productive_machine_minutes"] == 0


def test_observations_before_and_after_reply_invalidate_at_their_reveal(tmp_path):
    case = _case(draws=(1, 4))
    case["new_event"] = {"at": 13, "unavailable_machines": {"M4": [[13, 18]]}}
    case["truth"]["additional_outages"] = {"M4": [[13, 18]]}
    case["clarification"]["snapshot"]["operations"].append(
        _op("later", ["M2", "M4"], release=13)
    )
    rows = _rows(_run(tmp_path, case))
    timely, late = rows[SHARED, 1], rows[SHARED, 4]

    assert [step["reason"] for step in timely["decisions"]] == ["prefix", "continuation", "new_event"]
    assert [step["reason"] for step in late["decisions"]] == ["prefix", "deadline", "new_event", "reply"]
    assert _placements(timely)["ambiguous"][1] < 13
    assert _placements(late)["ambiguous"][1] >= 14
    for row in rows.values():
        assert _placements(row)["later"][0] == "M2"


def test_boundary_replan_retains_incumbents_and_known_outages(tmp_path):
    case = _case(draws=(3,))
    spec = case["clarification"]
    spec["max_weighted_tardiness"] = 0
    case["new_event"] = {"at": 11, "unavailable_machines": {"M2": [[11, 14]]}}
    case["truth"]["hypothesis"] = "m1-down"
    case["truth"]["unavailable_machines"] = {"M1": [[10, 18]]}
    case["truth"]["additional_outages"] = {"M2": [[11, 14]]}
    case["reply"] = {"kind": "modeled", "hypothesis": "m1-down"}
    snapshot = spec["snapshot"]
    snapshot["operations"] = [
        _op("history", ["M1"], duration=2),
        _op("frozen", ["M4"], duration=1),
        _op("boundary", ["M2"], release=11, due=16),
        _op("ambiguous", ["M1", "M3"], release=12, due=16),
    ]
    snapshot["assignments"] = [
        _assignment("history", "M1", 8, 10),
        _assignment("frozen", "M4", 14, 15, frozen=True),
    ]

    rows = _rows(_run(tmp_path, case))
    for policy in (TOP, HOLD, SHARED):
        row = rows[policy, 3]
        placements = _placements(row)
        assert placements.pop("ambiguous")[0] == "M3"
        assert placements == {
            "history": ("M1", 8, 8, 10),
            "frozen": ("M4", 14, 14, 15),
            "boundary": ("M2", 14, 14, 16),
        }
        assert row["audit_valid"] is True
        if policy != TOP:
            assert _placements(row)["ambiguous"][1] >= 13
            assert row["productive_machine_minutes"] == 0


@pytest.mark.parametrize("report", [None, {"M3": [[10, 17]]}])
def test_out_of_set_reply_invalidates_future_starts_with_or_without_resolving_windows(tmp_path, report):
    case = _case(draws=(1,))
    case["truth"] = {"hypothesis": "different-duration", "unavailable_machines": {"M3": [[10, 17]]}}
    case["reply"] = {"kind": "out_of_set", "unavailable_machines": report}
    rows = _rows(_run(tmp_path, case))
    for policy in (TOP, SHARED):
        row = rows[policy, 1]
        assert row["true_hypothesis_covered"] is False
        assert _placements(row)["common"] == ("M2", 10, 10, 12)
        if report is None:
            assert "ambiguous" not in _placements(row)
            assert row["missing_operations"] == ["ambiguous"]
            assert row["unfinished_operations"] == ["ambiguous"]
            assert row["overdue_jobs"] == ["ambiguous"]
            assert row["weighted_tardiness"] is None
            assert row["job_due_date_misses"] == 1
            assert row["audit_valid"] is False
        else:
            assert _placements(row)["ambiguous"][0] == "M1"
            assert row["audit_valid"] is True


@pytest.mark.parametrize(("window", "invalid", "interrupted", "productive", "code"), [
    ([10, 11], 1, 0, 0, "SETUP_UNAVAILABLE"),
    ([13, 14], 0, 1, 1, "MACHINE_UNAVAILABLE"),
])
def test_exact_independent_execution_scores(tmp_path, window, invalid, interrupted, productive, code):
    case = _case(draws=(6,))
    spec = case["clarification"]
    spec["max_weighted_tardiness"] = 0
    spec["snapshot"]["operations"] = [
        _op("history", ["M2"], duration=3),
        _op("with-setup", ["M1"], family="A", release=12, due=14),
    ]
    spec["snapshot"]["assignments"] = [_assignment("history", "M2", 7, 10)]
    spec["snapshot"]["setups"] = [
        {"machine_id": "M1", "from_family": None, "to_family": "A", "duration": 2},
    ]
    spec["unavailable_machines"] = {"m1-down": {}, "m3-down": {"M3": [[10, 18]]}}
    case["truth"] = {"hypothesis": "omitted", "unavailable_machines": {"M1": [window]}}
    row = _rows(_run(tmp_path, case))[TOP, 6]

    assert _placements(row)["with-setup"] == ("M1", 10, 12, 14)
    assert row["invalid_starts"] == invalid
    assert row["interrupted_operations"] == interrupted
    assert row["productive_machine_minutes"] == productive
    assert row["weighted_tardiness"] is None
    assert row["audit_valid"] is False
    assert row["missing_operations"] == []
    assert row["unfinished_operations"] == ["with-setup"]
    assert row["overdue_jobs"] == ["with-setup"]
    assert [violation["code"] for violation in row["audit_violations"]] == [code]


def test_reply_beyond_horizon_is_never_used_to_dispatch(tmp_path):
    rows = _rows(_run(tmp_path, _case(draws=(20,))))
    assert rows[HOLD, 20]["assignments"] == []
    assert rows[HOLD, 20]["no_plan"] is True
    assert rows[SHARED, 20]["clarification_deadline_missed"] is True
    assert set(_placements(rows[SHARED, 20])) == {"common"}
    assert rows[TOP, 20]["reply_time"] == 30


def test_truth_is_validated_separately_and_never_controls_policy(tmp_path):
    case = _case(draws=(1,))
    first = _rows(_run(tmp_path, case))
    case["truth"]["hypothesis"] = "omitted"
    case["truth"]["unavailable_machines"] = {"M2": [[10, 18]]}
    second = _rows(_run(tmp_path, case))
    for key in first:
        assert first[key]["assignments"] == second[key]["assignments"]
        assert first[key]["decisions"] == second[key]["decisions"]
        assert second[key]["true_hypothesis_covered"] is False
    del case["truth"]["unavailable_machines"]
    with pytest.raises(ValidationError, match="unavailable_machines"):
        _run(tmp_path, case)


def test_same_reveals_are_paired_and_repeated_runs_have_stable_rows(tmp_path):
    case = _case()
    case["new_event"] = {"at": 14, "unavailable_machines": {"M4": [[14, 18]]}}
    first = _run(tmp_path / "a", case)
    second = _run(tmp_path / "b", case)
    assert first["environment"]["timestamp_utc"]
    assert first["rows"] == second["rows"]
    assert first["input_sha256"] == second["input_sha256"]
    for delay in (1, 3):
        rows = [row for row in first["rows"] if row["reply_delay"] == delay]
        assert {row["policy"] for row in rows} == {TOP, HOLD, ROBUST, SHARED}
        assert {(row["answer"], row["reply_time"], row["new_event_at"]) for row in rows} == {
            ("m3-down", 10 + delay, 14),
        }
    assert len(first["timings"]) == len(first["rows"])
    assert all("solve_seconds" not in row for row in first["rows"])


def test_held_out_corpus_has_distinct_case_and_required_protocol_coverage(tmp_path):
    cases = load_study_cases(CORPUS)
    development = [case for case in cases if case.split == "development"]
    heldout = [case for case in cases if case.split == "evaluation"]
    assert heldout and all(
        evaluated.clarification.snapshot != training.clarification.snapshot
        for evaluated in heldout for training in development
    )
    result = json.loads(run_clarification_study(heldout, seed=42, output=tmp_path).read_text())
    shared = [row for row in result["rows"] if row["policy"] == SHARED]
    assert any(step["reason"] == "continuation" for row in shared for step in row["decisions"])
    assert any(row["clarification_deadline_missed"] and row["new_event_at"] is None for row in shared)
    assert any(not row["true_hypothesis_covered"] for row in shared)
    assert any(row["deadline_status"] == "NO_FEASIBLE_TIME" for row in shared)


def test_late_report_cannot_turn_an_interrupted_predecessor_into_completed_work(tmp_path):
    case = _case(draws=(4,))
    spec = case["clarification"]
    spec["max_weighted_tardiness"] = 0
    spec["unavailable_machines"] = {"m1-down": {}, "m3-down": {"M3": [[10, 18]]}}
    predecessor = _op("first", ["M1"], duration=3)
    successor = _op("second", ["M2"], release=14, due=16, weight=1)
    successor.update(job_id="first", sequence=1)
    spec["snapshot"]["operations"] = [predecessor, successor]
    spec["snapshot"]["assignments"] = [_assignment("first", "M1", 9, 12)]
    case["truth"] = {"hypothesis": "surprise", "unavailable_machines": {"M1": [[10, 11]]}}
    case["reply"] = {"kind": "out_of_set", "unavailable_machines": {"M1": [[10, 11]]}}
    row = _rows(_run(tmp_path, case))[TOP, 4]
    assert _placements(row) == {"first": ("M1", 9, 9, 12)}
    assert row["decisions"][-1] == {"at": 14, "reason": "reply", "status": "INFEASIBLE"}
    assert row["interrupted_operations"] == 1
    assert row["unfinished_operations"] == ["first", "second"]
    assert row["overdue_jobs"] == ["first"]


def test_out_of_set_reply_can_hold_until_a_separate_resolving_event(tmp_path):
    case = _case(draws=(1,))
    case["reply"] = {"kind": "out_of_set"}
    case["truth"] = {"hypothesis": "new-duration", "unavailable_machines": {"M3": [[10, 17]]}}
    case["new_event"] = {
        "at": 14, "unavailable_machines": {},
        "resolution": {"kind": "out_of_set", "unavailable_machines": {"M3": [[10, 17]]}},
    }
    row = _rows(_run(tmp_path, case))[SHARED, 1]
    assert row["decisions"][-2:] == [
        {"at": 11, "reason": "reply", "status": "HELD"},
        {"at": 14, "reason": "new_event", "status": "FEASIBLE"},
    ]
    assert _placements(row)["ambiguous"][:2] == ("M1", 14)


def test_absent_reply_holds_after_deadline(tmp_path):
    case = _case(draws=(None,))
    case["reply"] = None
    rows = _rows(_run(tmp_path, case))
    row = rows[SHARED, None]
    assert row["reply_time"] is None
    assert row["clarification_deadline_missed"] is True
    assert set(_placements(row)) == {"common"}
    assert _placements(rows[HOLD, None]) == {}


@pytest.mark.parametrize("later_source", ["reply", "new_event"])
def test_compatible_partial_observation_preserves_resolved_outage(tmp_path, later_source):
    case = _case(draws=(3,))
    spec = case["clarification"]
    spec["max_weighted_tardiness"] = 0
    spec["snapshot"]["operations"][1].update(release=14, due=16)
    resolution = {"kind": "out_of_set", "unavailable_machines": {"M3": [[10, 17]]}}
    partial = {"kind": "out_of_set"}
    case["truth"] = {"hypothesis": "unmodeled", "unavailable_machines": {"M3": [[10, 17]]}}
    case["reply"] = partial if later_source == "reply" else resolution
    case["reply_draws"] = [3 if later_source == "reply" else 1]
    case["new_event"] = {
        "at": 11 if later_source == "reply" else 13,
        "unavailable_machines": {},
        "resolution": resolution if later_source == "reply" else partial,
    }

    for row in _run(tmp_path, case)["rows"]:
        assert _placements(row)["ambiguous"] == ("M1", 14, 14, 16)
        assert row["audit_valid"] is True
        assert row["clarification_time"] == 11


@pytest.mark.parametrize("delay", [3, None])
def test_resolving_event_ends_wait_and_meets_deadline_before_reply(tmp_path, delay):
    case = _case(draws=(delay,))
    case["new_event"] = {
        "at": 11, "unavailable_machines": {},
        "resolution": {"kind": "modeled", "hypothesis": "m3-down"},
    }
    if delay is None:
        case["reply"] = None
    row = _rows(_run(tmp_path, case))[SHARED, delay]

    assert row["deadline"] == 12
    assert row["reply_time"] == (13 if delay else None)
    assert row["clarification_time"] == 11
    assert row["clarification_deadline_missed"] is False
    assert row["productive_machine_minutes"] == 1
    assert row["audit_valid"] is True


def test_hidden_interruption_reports_issued_dependency_blocked_start(tmp_path):
    case = _case(draws=(None,))
    case["reply"] = None
    spec = case["clarification"]
    spec["max_weighted_tardiness"] = 0
    spec["unavailable_machines"] = {"m1-down": {}, "m3-down": {"M3": [[10, 18]]}}
    predecessor = _op("first", ["M1"], duration=2)
    successor = _op("second", ["M2"], release=12, due=14)
    successor.update(job_id="first", sequence=1)
    spec["snapshot"]["operations"] = [predecessor, successor]
    case["truth"] = {"hypothesis": "omitted", "unavailable_machines": {"M1": [[11, 12]]}}

    row = _rows(_run(tmp_path, case))[TOP, None]
    assert _placements(row) == {"first": ("M1", 10, 10, 12), "second": ("M2", 12, 12, 14)}
    assert row["interrupted_operations"] == 1
    assert row["invalid_starts"] == 0
    assert row["dependency_blocked_operations"] == ["second"]
    assert row["unfinished_operations"] == ["first", "second"]
    assert row["productive_machine_minutes"] == 1
