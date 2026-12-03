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


def test_negative_observed_quantity_cannot_complete_missing_quantity():
    decision = check_evidence(
        {"kind": "MATERIAL", "material_sku": "RESIN", "occurred_at": 5, "quantity": None},
        [{"material_sku": "RESIN", "occurred_at": 5, "quantity": -2}],
    )
    assert decision.accepted is False
    assert decision.invalid_fields == ("quantity",)
    assert decision.question == "What quantity was lost or restocked?"


def test_clock_mismatch_and_unknown_audit_do_not_become_paired_zeroes():
    from coe.research.replay import _evidence_pairs, _paired

    base = {"underlying_case_id": "c", "case_id": "c", "repeat": 0,
            "trajectory_id": "base", "match_id": "truth:e", "internal_gate": True,
            "outcome": "COMMITTED"}
    control = {**base, "policy": "structured", "clock_minute": 0,
               "evidence_enabled": False, "independent_valid": True}
    delayed = {**base, "policy": "llm_translation", "clock_minute": 1,
               "evidence_enabled": False, "independent_valid": None}
    clarification = {**delayed, "outcome": "CLARIFICATION", "evidence_enabled": True}
    pair, = _paired([control, delayed])
    assert pair["match_status"]["llm_translation"] == "decision_clock_mismatch"
    assert pair["metrics"]["incorrect_commit"]["llm_translation"] is None
    assert pair["differences_vs_structured"]["incorrect_commit"]["llm_translation"] is None
    assert _evidence_pairs([delayed, clarification]) == []


def test_trajectory_bound_rejects_before_materializing(tmp_path):
    from pathlib import Path

    import pytest

    from coe.research.cases import Observation, Variant, load_cases
    from coe.research.replay import run_replay

    case = load_cases(Path("data/corpus/phase5-v1"), split="development")[0]
    obs, = case.public_case.observations
    variant, = case.public_case.variants
    observations = tuple(Observation.model_validate({**obs.model_dump(), "observation_id": f"obs-{i}"})
                         for i in range(10))
    variants = tuple(Variant.model_validate({**variant.model_dump(), "observation_id": item.observation_id,
                                             "variant_id": f"{item.observation_id}-{j}"})
                     for item in observations for j in range(2))
    public = case.public_case.model_copy(update={"observations": observations, "variants": variants})
    case = case.model_copy(update={"public_case": public})
    with pytest.raises(ValueError, match="at most 32 trajectories"):
        run_replay((case,), repeats=1, seed=9, client_mode="scripted", output=tmp_path / "replay.json")


def test_repeat_reports_have_disjoint_keys_and_match_reference_clock():
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import _steps

    case = load_cases(Path("data/corpus/phase5-v1"), split="development")[0]
    event, = case.events
    obs, = case.public_case.observations
    # Give the extra report the same raw ID as the independent truth event.
    early = obs.model_copy(update={"observation_id": event.event_id, "reveal_at": 0})
    matched = obs.model_copy(update={"reveal_at": 1})
    public = case.public_case.model_copy(update={"observations": (early, matched)})
    truth = event.model_copy(update={"known_at": 1})
    case = case.model_copy(update={"public_case": public, "events": (truth,)})
    reference, = _steps(case, "structured", {})
    extra, matched = _steps(case, "llm_translation", {})
    assert extra[0]["match_id"] == f"report:{event.event_id}"
    assert matched[0]["match_id"] == reference[0]["match_id"] == f"truth:{event.event_id}"
    assert matched[0]["clock_minute"] == reference[0]["clock_minute"] == 1


def test_factory_cli_default_uses_latency_only_protocol(tmp_path, monkeypatch):
    from pathlib import Path

    import pytest

    from coe.cli import _run_e2e_benchmark, build_parser
    from coe.research import replay, replay_factory

    constructor_args = []
    results = []
    monkeypatch.setattr(replay_factory, "FactoryReplayAdapter",
                        lambda **options: constructor_args.append(options))
    monkeypatch.setattr(replay, "run_replay", lambda cases, **options: results.append((cases, options)))
    args = build_parser().parse_args(["benchmark", "e2e", "--corpus",
                                     "data/corpus/fidelity-seed42", "--case-limit", "1",
                                     "--output", str(tmp_path / "replay.json")])
    _run_e2e_benchmark(args)
    cases, options = results[0]
    assert len(cases) == 1 and options["evidence_modes"] == (False,)
    assert options["output"] == Path(tmp_path / "replay.json")
    assert len(constructor_args) == 1
    assert options["provenance"]["corpus_path"] == "data/corpus/fidelity-seed42"
    assert options["provenance"]["solve_budget_seconds"] == 180
    assert options["provenance"]["case_limit"] == 1
    assert len(options["provenance"]["cases_sha256"]) == 64
    args.evidence_check = "on"
    with pytest.raises(SystemExit, match="requires an authored"):
        _run_e2e_benchmark(args)


def test_replay_preflight_preserves_both_corpus_splits_and_rejects_job_field_drift():
    from pathlib import Path

    import pytest

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    corpus = Path("data/corpus/phase5-v1")
    development = load_cases(corpus, split="development")
    evaluation = load_cases(corpus, split="evaluation")
    adapter = DatabaseReplayAdapter()
    adapter.validate_cases((*development, *evaluation))

    inert = next(case for case in development if case.case_id == "smoke-precedence")
    outage = next(case.events[0] for case in development if case.case_id == "smoke-m3-m2")
    active = inert.model_copy(update={"events": (outage,)})
    with pytest.raises(ValueError, match="requires a shared family"):
        adapter.validate_cases((active,))


def test_live_translation_prompt_is_identical_in_both_evidence_modes(monkeypatch):
    from pathlib import Path

    import pytest

    from coe.agents import graph
    from coe.research import replay_db
    from coe.research.cases import load_cases
    from coe.research.replay_policy import INCOMPLETE_PROMPT, incomplete_record

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-ambiguity-restoration")
    variants, *_ = replay_db._trajectories(case)
    (meta, event, observation), *_ = replay_db._steps(case, "llm_translation", variants)
    calls = []
    parsers = []

    class CaptureClient:
        def complete(self, *, system, user):
            calls.append((system, user))
            return '{"missing_resource":"MACHINE"}'

    class Captured(Exception):
        pass

    def capture_translation(_instance, *, narrative, policy_options, **kwargs):
        options = policy_options["translation_options"]
        parsers.append(options["incomplete_parser"])
        policy_options["translation_client"].complete(
            system="Translate one report." + options["prompt_addendum"], user=narrative)
        raise Captured

    monkeypatch.setattr(graph, "execute_recovery", capture_translation)
    monkeypatch.setattr(replay_db, "_last_version", lambda _: (1, False))
    adapter = replay_db.DatabaseReplayAdapter()
    for evidence_enabled in (False, True):
        with pytest.raises(Captured):
            adapter._step(case, "replay-clone", meta, event, observation,
                          case.snapshot.assignments, [], "llm_translation", 17,
                          evidence_enabled, (CaptureClient(), {}), 12)

    assert calls[0] == calls[1]
    assert INCOMPLETE_PROMPT in calls[0][0]
    assert parsers == [None, incomplete_record]
