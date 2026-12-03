import json
from pathlib import Path

from coe.research.clarification_study import run_clarification_study


FIXTURE = Path(__file__).parents[1] / "fixtures/research/clarification_study.json"


def _cases():
    return json.loads(FIXTURE.read_text())


def test_late_and_unmodeled_truth_stop_affected_starts_and_audit_independently(tmp_path):
    output = run_clarification_study(_cases(), seed=7, output=tmp_path)
    result = json.loads(output.read_text())
    rows = [row for row in result["rows"] if row["reply_delay"] == 4]
    assert {row["policy"] for row in rows} == {
        "top_interpretation", "immediate_question_hold", "robust_schedule",
        "shared_work_continuation",
    }
    for row in rows:
        assert row["reply_time"] == 4
        assert row["deadline"] is None or row["stopped_at"] <= row["deadline"]
        assert row["true_hypothesis_covered"] is False
    guessing = next(row for row in rows if row["policy"] == "top_interpretation")
    assert guessing["invalid_starts"] > 0
    shared = next(row for row in rows if row["policy"] == "shared_work_continuation")
    assert shared["invalid_starts"] == 0
    assert shared["productive_machine_minutes"] > 0


def test_same_answer_and_reveal_time_are_paired_across_policies(tmp_path):
    result = json.loads(run_clarification_study(_cases(), seed=11, output=tmp_path).read_text())
    grouped = {}
    for row in result["rows"]:
        grouped.setdefault((row["case_id"], row["reply_draw"]), set()).add(
            (row["answer"], row["reply_time"])
        )
    assert grouped and all(len(values) == 1 for values in grouped.values())


def test_repeated_runs_have_stable_rows_and_separate_solve_timing(tmp_path):
    first = json.loads(run_clarification_study(_cases(), seed=23, output=tmp_path / "a").read_text())
    second = json.loads(run_clarification_study(_cases(), seed=23, output=tmp_path / "b").read_text())
    assert first["rows"] == second["rows"]
    assert first["timings"] != first["rows"]
    assert all("solve_seconds" not in row for row in first["rows"])
