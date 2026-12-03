from coe.research.evidence import check_evidence


def test_evidence_rejects_conflicting_machine_sources_with_targeted_question():
    decision = check_evidence(
        {"machine_id": "M3", "occurred_at": 5, "estimated_downtime": 15},
        [
            {"machine_id": "M3", "occurred_at": 5, "estimated_downtime": 15},
            {"machine_id": "M2", "occurred_at": 5, "estimated_downtime": 15},
        ],
    )

    assert decision.accepted is False
    assert decision.question == "Which machine is affected?"
    assert decision.conflicting_fields == ("machine_id",)


def test_evidence_returns_field_sources_when_values_agree():
    decision = check_evidence(
        {"machine_id": "M3", "occurred_at": 5},
        [{"machine_id": "M3", "occurred_at": 5}],
    )

    assert decision.accepted is True
    assert decision.sources == {"machine_id": 0, "occurred_at": 0}


def test_evidence_hold_blocks_ingest_before_any_schedule_write():
    from coe.agents.graph import make_pre_ingest_node
    from coe.agents.state import RecoveryState

    calls = []
    state = RecoveryState(instance_name="trial", narrative="M3 down")
    held = make_pre_ingest_node(lambda current: calls.append(current) or False)(state)

    assert calls == [state]
    assert held.ingest_allowed is False


def test_run_replay_keeps_failed_and_clarification_attempts_and_independent_verdicts(tmp_path):
    from coe.research.replay import run_replay

    class FakeAdapter:
        def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled, client_mode):
            return [
                {"event_id": "e1", "outcome": "COMMITTED", "internal_gate": True,
                 "independent_valid": False, "node_timings": {"solve_node": 0.2}},
                {"event_id": "e2", "outcome": "SOLVE_INFEASIBLE", "internal_gate": None,
                 "independent_valid": None, "node_timings": {}},
                {"event_id": "e3", "outcome": "CLARIFICATION", "internal_gate": None,
                 "independent_valid": None, "node_timings": {}},
            ]

    output = tmp_path / "replay.json"
    run_replay([{"case_id": "c1", "underlying_case_id": "u1"}], repeats=1,
               seed=9, client_mode="scripted", output=output,
               adapter=FakeAdapter(), policies=("structured",))

    import json
    saved = json.loads(output.read_text())
    assert len(saved["attempts"]) == 3
    assert sum(row["outcome"] == "COMMITTED" for row in saved["attempts"]) == 1
    assert sum(row["independent_valid"] is False for row in saved["attempts"]) == 1
    assert saved["summary"]["incorrect_per_attempt"] == 1 / 3
    assert saved["summary"]["incorrect_per_commit"] == 1


def test_benchmark_e2e_cli_defaults_to_scripted_mode_and_configured_repeats():
    from coe.cli import build_parser
    from coe.config import Settings

    settings = Settings(_env_file=None)
    args = build_parser().parse_args([
        "benchmark", "e2e", "--corpus", "data/corpus/phase5-v1",
    ])

    assert settings.e2e_repeats == 10
    assert args.client_mode == "scripted"
    assert args.repeats == 10
    assert args.evidence_check == "both"


def test_pre_ingest_node_uses_evidence_decision_accepted_flag():
    from coe.agents.graph import make_pre_ingest_node
    from coe.agents.state import RecoveryState

    held = make_pre_ingest_node(
        lambda _: check_evidence({"machine_id": "M3"}, [])
    )(RecoveryState(instance_name="trial"))
    assert held.ingest_allowed is False


def test_latency_output_keeps_missing_stages_absent_and_counts_visits(tmp_path):
    import csv
    import json

    from coe.research.replay import run_replay

    class Timed:
        def run_trajectory(self, *args, **kwargs):
            return [{"event_id": "e", "outcome": "NOOP", "wall_seconds": 2,
                     "node_timings": [
                         {"node": "translate", "started_at": 0.1, "ended_at": 0.3},
                         {"node": "translate", "started_at": 0.4, "ended_at": 0.5},
                     ]}]

    output = run_replay([{"case_id": "c"}], repeats=1, seed=1,
                        client_mode="scripted", output=tmp_path / "replay.json",
                        adapter=Timed(), policies=("structured",))
    rows = list(csv.DictReader(output.with_name("latency_by_stage.csv").open()))
    translate, instance = next(r for r in rows if r["stage"] == "translate"), next(
        r for r in rows if r["stage"] == "instance")
    assert translate["visits"] == "2"
    assert translate["visit_median_seconds"] == "0.150000"
    assert instance["wall_median_seconds"] == "2.000000"
    assert json.loads(output.read_text())["attempts"][0]["node_timings"]


def test_graph_builds_with_and_without_pre_ingest_branch():
    from coe.agents.graph import build_graph

    class Client:
        def complete(self, **kwargs):
            return ""

    client = Client()
    build_graph(client)
    build_graph(client, pre_ingest=lambda _: True)


def test_replay_schedule_maps_database_job_sequence_to_authored_operation_id():
    from pathlib import Path
    from coe.research.cases import load_cases
    from coe.research.replay_db import _normalize_schedule

    case = next(c for c in load_cases(
        Path(__file__).parents[2] / "data/corpus/phase5-v1", split="development")
        if c.case_id == "smoke-m3-m2")
    persisted = case.snapshot.assignments[0].model_copy(update={
        "operation_id": f"{case.snapshot.assignments[0].job_id}:0"})
    normalized = _normalize_schedule(case, [persisted], case.snapshot.assignments, 0)
    assert normalized[0].operation_id == "op-m3"
    assert normalized[0].frozen is False


def test_evidence_can_source_a_missing_quantity_from_public_observation():
    decision = check_evidence(
        {"kind": "MATERIAL", "material_sku": "RESIN", "occurred_at": 12,
         "quantity": None},
        [{"material_sku": "RESIN", "occurred_at": 12, "quantity": 2}],
    )
    assert decision.accepted is True
    assert decision.sources["quantity"] == 0


def test_run_replay_pairs_evidence_on_and_off_with_shared_policy_seed(tmp_path):
    from coe.research.replay import run_replay

    calls = []
    class RecordingAdapter:
        def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled, client_mode):
            calls.append((policy, seed, evidence_enabled))
            return [{"event_id": "e", "outcome": "NOOP"}]

    output = run_replay([{"case_id": "c"}], repeats=1, seed=2,
        client_mode="scripted", output=tmp_path / "replay.json",
        adapter=RecordingAdapter(), policies=("structured", "full_llm"),
        evidence_modes=(False, True))
    assert calls[0][1] == calls[1][1] == calls[2][1] == calls[3][1]
    assert len({row["attempt_id"] for row in __import__("json").loads(
        output.read_text())["attempts"]}) == 4


def test_paired_output_reports_case_level_metric_differences(tmp_path):
    import json
    from coe.research.replay import run_replay

    class Metrics:
        def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled, client_mode):
            return [{"event_id": "e", "outcome": "COMMITTED",
                     "weighted_tardiness": 4 if policy == "structured" else 9,
                     "deferred_count": 0, "operations_moved": 1,
                     "wall_seconds": 2.0}]

    output = run_replay([{"case_id": "c", "underlying_case_id": "u"}],
        repeats=1, seed=5, client_mode="scripted", output=tmp_path / "replay.json",
        adapter=Metrics(), policies=("structured", "llm_translation"))
    pair, = json.loads(output.read_text())["paired"]
    assert pair["underlying_case_id"] == "u"
    assert pair["differences_vs_structured"]["weighted_tardiness"]["llm_translation"] == 5


def test_evidence_reports_stable_source_ids():
    decision = check_evidence(
        {"kind": "MATERIAL", "material_sku": "RESIN", "occurred_at": 12, "quantity": 2},
        [{"source_id": "obs-2", "material_sku": "RESIN", "occurred_at": 12, "quantity": 2}],
    )
    assert decision.sources == dict.fromkeys(("material_sku", "occurred_at", "quantity"), "obs-2")


def test_replay_never_reconstructs_future_setup_from_incumbent():
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import _normalize_schedule

    case = load_cases(Path("data/corpus/phase5-v1"), split="development")[0]
    old, = case.snapshot.assignments
    old = old.model_copy(update={"setup_start": old.start - 2, "setup_time": 2})
    row = old.model_copy(update={"operation_id": f"{old.job_id}:0",
                                 "setup_start": old.start, "setup_time": 0})
    normalized, = _normalize_schedule(case, [row], [old], 0)
    assert normalized.setup_time == 0


def test_paired_replay_retains_variants_and_case_balances_evidence_effect(tmp_path):
    import json

    from coe.research.replay import run_replay

    class VariantReplay:
        def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled, client_mode):
            variants = ("v1", "v2", "v3") if case["case_id"] == "many" else ("v1",)
            wrong = case["case_id"] == "many" and policy != "structured"
            return [{"event_id": f"{policy}-event", "match_id": "e", "variant_id": variant,
                     "outcome": "CLARIFICATION" if wrong and evidence_enabled else "COMMITTED",
                     "internal_gate": True, "independent_valid": not wrong}
                    for variant in variants]

    output = run_replay([{"case_id": "many"}, {"case_id": "one"}], repeats=1, seed=17,
        client_mode="scripted", output=tmp_path / "replay.json", adapter=VariantReplay(),
        policies=("structured", "llm_translation"), evidence_modes=(False, True))
    result = json.loads(output.read_text())
    assert len(result["paired"]) == 8
    assert all(set(pair["outcomes"]) == {"structured", "llm_translation"} for pair in result["paired"])
    estimate = next(row for row in result["evidence_effect_by_case"]
                    if row["policy"] == "llm_translation" and row["metric"] == "incorrect_commits_prevented")
    assert estimate["case_means"] == {"many": 1, "one": 0}
    assert estimate["mean_difference"] == .5
    assert estimate["bootstrap_95"] == [0, 1]


def test_live_mode_is_explicit_and_marked_in_saved_timings(tmp_path):
    from coe.research.replay import run_replay

    class ModeRecorder:
        def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled, client_mode):
            assert client_mode == "live"
            return [{"event_id": "e", "outcome": "COMMITTED", "wall_seconds": 1}]

    output = run_replay([{"case_id": "c"}], repeats=1, seed=8, client_mode="live",
                        output=tmp_path / "x.json", adapter=ModeRecorder())
    assert output.with_name("latency_by_stage.csv").read_text().startswith("# client_mode=live\n")
