"""Focused live-graph replay integration on the dedicated test database."""
import pytest

pytestmark = pytest.mark.db


def _remove_instance(instance_id):
    from sqlalchemy import delete

    from coe.db.base import Base
    from coe.db.models.provenance import Instance
    from coe.db.session import make_engine

    tables = list(reversed(Base.metadata.sorted_tables))
    with make_engine().begin() as connection:
        for table in tables:
            if table.name == "instances":
                continue
            if "instance_id" in table.c:
                connection.execute(delete(table).where(table.c.instance_id == instance_id))
            elif table.name == "scenario_sources":
                connection.execute(delete(table).where(table.c.scenario_id == instance_id))
        connection.execute(delete(Instance.__table__).where(Instance.id == instance_id))


def test_clone_runs_regular_and_streaming_recovery_with_timings_and_no_source_mutation(clean_db):
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from coe.agents.graph import execute_recovery, execute_recovery_streaming
    from coe.db.models.downtime import MachineDowntimeWindow
    from coe.db.models.fjsp import Job, Machine, Operation
    from coe.db.models.provenance import Instance
    from coe.db.models.recovery import RecoveryRun
    from coe.db.models.schedule import ScheduleVersion
    from coe.db.session import make_engine
    from coe.services.fork import fork_instance
    from tests.agents.worlds import build_g_world
    from tests.fixtures.llm.fake_client import FakeLLMClient

    build_g_world(clean_db)
    with Session(make_engine()) as session:
        source = session.query(Instance).filter_by(name="g-world").one()
        source_id = source.id
        source_version = session.query(ScheduleVersion).filter_by(
            instance_id=source_id, version_number=1).one().id
        clone = fork_instance(session, source, new_name="g-world-replay")
        clone_id = clone.id
        assert session.query(Machine).filter_by(instance_id=source_id).order_by(
            Machine.name).all()[0].id != session.query(Machine).filter_by(
                instance_id=clone_id).order_by(Machine.name).all()[0].id
        assert session.query(Job).filter_by(instance_id=source_id).order_by(
            Job.name).first().id != session.query(Job).filter_by(
                instance_id=clone_id).order_by(Job.name).first().id
        assert session.query(Operation).filter_by(instance_id=source_id).order_by(
            Operation.id).first().id != session.query(Operation).filter_by(
                instance_id=clone_id).order_by(Operation.id).first().id
        session.commit()

    def record(machine, message_id, at):
        return {"kind": "MACHINE", "instance_id": "g-world-replay",
                "machine_id": machine, "event_type": "FAILURE",
                "occurred_at": at, "severity": "HIGH",
                "estimated_downtime": 20, "narrative_excerpt": "fixture outage"}

    client = FakeLLMClient(["regular path completed", "streaming path completed"])
    try:
        regular = execute_recovery(
            "g-world-replay", trigger="CLI", record=record("M1", "regular", 0),
            source_message_id="replay-regular", reference_clock=0, client=client,
            pre_ingest=lambda state: True,
            policy_options={"strategy_enabled": False},
        )
        streamed = list(execute_recovery_streaming(
            "g-world-replay", trigger="CLI", record=record("M2", "stream", 1),
            source_message_id="replay-stream", reference_clock=1, client=client,
            pre_ingest=lambda state: True,
            policy_options={"strategy_enabled": False},
        ))
        terminal = streamed[-1]
        assert "pre_ingest" in [item.get("node") for item in streamed[:-1]]
        assert regular["run_id"] != terminal["run_id"]
        with Session(make_engine()) as session:
            runs = session.scalars(select(RecoveryRun).where(
                RecoveryRun.instance_id == clone_id).order_by(RecoveryRun.id)).all()
            assert len(runs) == 2
            assert all(any(row["node"] == "solve_node" for row in (run.node_timings_json or []))
                       for run in runs)
            assert session.query(ScheduleVersion).filter_by(
                instance_id=source_id).count() == 1
            assert session.query(ScheduleVersion).filter_by(
                instance_id=source_id, id=source_version).one()
            assert session.query(MachineDowntimeWindow).filter_by(
                instance_id=source_id).count() == 0
            assert session.query(MachineDowntimeWindow).filter_by(
                instance_id=clone_id).count() >= 1
    finally:
        _remove_instance(clone_id)


def test_run_replay_executes_authored_case_on_a_fresh_database_clone(clean_db, tmp_path):
    import json
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay import DatabaseReplayAdapter, run_replay

    corpus = Path(__file__).parents[2] / "data/corpus/phase5-v1"
    case = next(c for c in load_cases(corpus, split="development")
                if c.case_id == "smoke-m3-m2")
    # Make M3 uniquely fastest while ensuring the chosen operation would
    # overlap the true window if the translated M2 outage were trusted.
    operation, = case.snapshot.operations
    alternatives = tuple(alt.model_copy(update={"processing_time": 5 if alt.machine_id == "M3" else 15})
                         for alt in operation.alternatives)
    operation = operation.model_copy(update={"release": 5, "alternatives": alternatives})
    case = case.model_copy(update={"snapshot": case.snapshot.model_copy(
        update={"operations": (operation,)})})
    output = run_replay((case,), repeats=1, seed=17, client_mode="scripted",
        output=tmp_path / "recovery_replay.json", adapter=DatabaseReplayAdapter())
    attempts = json.loads(output.read_text())["attempts"]
    assert {row["policy"] for row in attempts} == {
        "structured", "deterministic_text", "llm_translation", "full_llm"}
    assert all(row["outcome"] == "COMMITTED" for row in attempts), attempts
    assert all(row["internal_gate"] is True for row in attempts)
    assert next(row for row in attempts if row["policy"] == "structured")[
        "independent_valid"] is True
    wrong = next(row for row in attempts if row["policy"] == "llm_translation")
    full = next(row for row in attempts if row["policy"] == "full_llm")
    assert wrong["independent_valid"] is False, attempts
    assert wrong["translated"]["machine_id"] == "M2"
    assert full["weighted_tardiness"] > wrong["weighted_tardiness"]
    assert full["strategy_verdicts"][0]["verdict"] == "VALID"
    assert all(row["independent_valid"] is not None for row in attempts)
    assert all(row["solver_calls"] == 1 for row in attempts)
    assert all(any(t["node"] == "solve_node" for t in row["node_timings"])
               for row in attempts)


@pytest.mark.parametrize("stream", [False, True])
def test_rejected_draft_persists_and_never_ingests(clean_db, stream):
    from coe.agents.graph import execute_recovery, execute_recovery_streaming
    from coe.db.models.downtime import MachineDowntimeWindow
    from coe.db.models.recovery import RecoveryRun
    from coe.db.session import session_scope
    from tests.agents.worlds import build_g_world
    from tests.fixtures.llm.fake_client import FakeLLMClient

    build_g_world(clean_db)
    record = {"kind": "MACHINE", "instance_id": "g-world", "machine_id": "M1",
              "event_type": "FAILURE", "occurred_at": 0, "severity": "HIGH",
              "estimated_downtime": 10, "narrative_excerpt": "M1 failed"}
    runner = execute_recovery_streaming if stream else execute_recovery
    result = runner("g-world", trigger="CLI", record=record, source_message_id="held",
                    reference_clock=0, client=FakeLLMClient([]), pre_ingest=lambda _: False)
    if stream:
        result = list(result)[-1]
    assert result["status"] == "TRANSLATION_FAILED"
    with session_scope() as session:
        run = session.get(RecoveryRun, result["run_id"])
        assert run.disruption_record_json["evidence_hold"] is True
        assert "pre_ingest" in [row["node"] for row in run.node_timings_json]
        assert session.query(MachineDowntimeWindow).count() == 0


@pytest.mark.parametrize("evidence_enabled", [False, True])
def test_replay_applies_effective_material_deltas_and_uses_real_draft(clean_db, evidence_enabled):
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-material-loss")
    adapter = DatabaseReplayAdapter()
    rows = adapter.run_trajectory(case, policy="llm_translation", repeat=0, seed=17,
                                  evidence_enabled=evidence_enabled)
    lost, receipt = rows
    assert lost["translated"]["quantity"] == 2, rows
    assert lost["physical_events"] == [{"event_type": "MATERIAL_SHORTAGE", "sku": "RESIN",
                                        "quantity": 2, "effective_minute": 3}]
    assert receipt["clock_minute"] == 6
    assert receipt["physical_events"] == [{"event_type": "MATERIAL_RESTOCK", "sku": "RESIN",
                                           "quantity": 2, "effective_minute": 12}]
    assert receipt["compiled_inventory"]["material_receipts"] == [
        {"sku": "RESIN", "quantity": 2, "available_at": 12}]
    assert all(row["solver_configuration"]["random_seed"] == 17 for row in rows)
    if evidence_enabled:
        assert lost["evidence"]["sources"]["quantity"] == case.public_case.observations[0].observation_id
        assert receipt["evidence"]["sources"]["occurred_at"] == f"report:{receipt['variant_id']}"


def test_evidence_conflict_prevents_loss_and_later_same_minute_report_is_processed(clean_db):
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-material-loss")
    loss, receipt = case.public_case.observations
    public = case.public_case.model_copy(update={"observations": (
        loss.model_copy(update={"quantity": 4}), receipt.model_copy(update={"reveal_at": 3}))})
    case = case.model_copy(update={"public_case": public})
    lost, restocked = DatabaseReplayAdapter().run_trajectory(
        case, policy="llm_translation", repeat=0, seed=17, evidence_enabled=True)
    assert lost["outcome"] == "CLARIFICATION"
    assert lost["evidence"]["conflicting_fields"] == ("quantity",)
    assert lost["physical_events"] == []
    assert lost["solver_calls"] == 0
    assert restocked["physical_events"][0]["effective_minute"] == 12


@pytest.mark.parametrize("evidence_enabled", [False, True])
def test_structured_truth_replays_unreported_restoration(clean_db, evidence_enabled):
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-small-restock")
    rows = DatabaseReplayAdapter().run_trajectory(case, policy="structured", repeat=0, seed=17,
                                                  evidence_enabled=evidence_enabled)
    assert [row["event_id"] for row in rows] == [event.event_id for event in case.events]
    restored = rows[-1]
    assert restored["outcome"] == "RESTORATION_APPLIED", rows
    assert restored["physical_events"][0]["effective_minute"] == 12
    assert restored["physical_events"][0]["resource_id"] == "M1"
    assert restored["observation_id"] is None
    assert restored["solver_calls"] == 0
    assert restored["recovery_eligible"] is False


@pytest.mark.parametrize("evidence_enabled", [False, True])
def test_restoration_respects_conflicting_same_report_evidence(clean_db, evidence_enabled):
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-ambiguity-restoration")
    *earlier, restoration = case.public_case.observations
    public = case.public_case.model_copy(update={"observations": (
        *earlier, restoration.model_copy(update={"resource_id": "M2"}))})
    case = case.model_copy(update={"public_case": public})
    rows = DatabaseReplayAdapter().run_trajectory(case, policy="llm_translation", repeat=0, seed=17,
                                                  evidence_enabled=evidence_enabled)
    restored = rows[-1]
    assert restored["translated"]["machine_id"] == "M1", rows
    assert restored["recovery_eligible"] is False
    if evidence_enabled:
        assert restored["outcome"] == "CLARIFICATION"
        assert restored["evidence"]["conflicting_fields"] == ("machine_id",)
        assert restored["physical_events"] == []
    else:
        assert restored["outcome"] == "RESTORATION_APPLIED"
        assert restored["physical_events"][0]["resource_id"] == "M1"
        assert restored["physical_events"][0]["windows_closed"] == 1


@pytest.mark.parametrize("evidence_enabled", [False, True])
def test_deterministic_incomplete_identity_reaches_targeted_evidence(clean_db, evidence_enabled):
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-ambiguity-restoration")
    incomplete, *_ = DatabaseReplayAdapter().run_trajectory(
        case, policy="deterministic_text", repeat=0, seed=17, evidence_enabled=evidence_enabled)
    assert incomplete["physical_events"] == []
    assert incomplete["solver_calls"] == 0
    if evidence_enabled:
        assert incomplete["outcome"] == "CLARIFICATION"
        assert incomplete["translated"]["machine_id"] is None
        assert incomplete["evidence"]["question"] == "Which machine is affected?"
        assert incomplete["hold_latency_seconds"] is not None
    else:
        assert incomplete["outcome"] == "ABSTENTION"


def test_invalid_observed_material_delta_cannot_change_inventory(clean_db):
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-material-loss")
    loss, receipt = case.public_case.observations
    loss_variant, receipt_variant = case.public_case.variants
    report = "RESIN was discarded at minute 3"
    public = case.public_case.model_copy(update={
        "observations": (loss.model_copy(update={"quantity": -2, "text": report}), receipt),
        "variants": (loss_variant.model_copy(update={"text": report}), receipt_variant),
    })
    case = case.model_copy(update={"public_case": public})
    held, next_step = DatabaseReplayAdapter().run_trajectory(
        case, policy="deterministic_text", repeat=0, seed=17, evidence_enabled=True)
    assert held["outcome"] == "CLARIFICATION"
    assert held["evidence"]["invalid_fields"] == ("quantity",)
    assert held["physical_events"] == []
    assert all(row["capacity"] <= 3 for row in next_step["compiled_inventory"]["materials"])


def test_unmodified_worker_return_uses_end_of_attached_absence(clean_db):
    from pathlib import Path

    from coe.research.cases import load_cases
    from coe.research.replay_db import DatabaseReplayAdapter

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-small-restock")
    rows = DatabaseReplayAdapter().run_trajectory(case, policy="llm_translation", repeat=0, seed=17,
                                                  evidence_enabled=True)
    worker_return = next(row for row in rows if row["event_id"] == "eval-small-restock-o2")
    assert worker_return["outcome"] == "RESTORATION_APPLIED", rows
    assert worker_return["physical_events"][0]["effective_minute"] == 18
    assert worker_return["evidence"]["sources"]["occurred_at"] == "eval-small-restock-o2"


def test_audit_failure_preserves_commit_and_next_incumbent(clean_db, monkeypatch):
    from pathlib import Path

    from coe.research import replay_db
    from coe.research.cases import load_cases

    case = next(case for case in load_cases(Path("data/corpus/phase5-v1"), split="evaluation")
                if case.case_id == "eval-small-restock")
    original = replay_db.audit_schedule
    audit_incumbents = []

    def audit(state, assignments):
        audit_incumbents.append(state.snapshot.assignments)
        if len(audit_incumbents) == 1:
            raise RuntimeError("audit unavailable")
        return original(state, assignments)

    monkeypatch.setattr(replay_db, "audit_schedule", audit)
    first, *later = replay_db.DatabaseReplayAdapter().run_trajectory(
        case, policy="structured", repeat=0, seed=17, evidence_enabled=False)
    assert first["outcome"] == "COMMITTED"
    assert first["committed"] is True
    assert first["independent_valid"] is None
    assert first["audit_error"] == "RuntimeError: audit unavailable"
    assert any(row["outcome"] == "COMMITTED" for row in later)
    assert [row.model_dump() for row in audit_incumbents[1]] == first["persisted_assignments"]


@pytest.mark.parametrize("mutate", ["assignment", "window", "receipt", "worker_status"])
def test_factory_replay_rejects_changed_start_with_same_payload(clean_db, mutate, tmp_path):
    import json

    from coe.db.models.downtime import MachineDowntimeWindow
    from coe.db.models.fjsp import Machine
    from coe.db.models.materials import Material, MaterialReceipt
    from coe.db.models.provenance import Instance
    from coe.db.models.schedule import ScheduleEntry, ScheduleVersion
    from coe.db.models.workers import Worker
    from coe.db.session import session_scope
    from coe.research.replay import run_replay
    from coe.research.replay_db import _fork, _remove_instances
    from coe.research.replay_factory import FactoryReplayAdapter
    from tests.agents.worlds import build_g_world

    build_g_world(clean_db)
    with session_scope() as session:
        iid = session.query(Instance).filter_by(name="g-world").one().id
        stock = Material(instance_id=iid, sku="MAT-1", initial_stock=10)
        worker = Worker(instance_id=iid, name="W1")
        session.add_all([stock, worker])
        session.flush()
        stock_id, worker_id = stock.id, worker.id

    adapter = FactoryReplayAdapter(source="g-world", solve_budget=10)
    digest = adapter.factory_start["state_sha256"]
    initial_fork = _fork("g-world", "factory-state-unchanged", factory_state_sha256=digest)
    _remove_instances([initial_fork])

    with session_scope() as session:
        baseline = session.query(ScheduleVersion).filter_by(instance_id=iid).one()
        if mutate == "assignment":
            entry = session.query(ScheduleEntry).filter_by(instance_id=iid).order_by(
                ScheduleEntry.start_time.desc()).first()
            entry.start_time += 1
            entry.end_time += 1
        elif mutate == "window":
            machine = session.query(Machine).filter_by(instance_id=iid, name="M1").one()
            session.add(MachineDowntimeWindow(instance_id=iid, machine_id=machine.id,
                                             downtime_from=40, downtime_until=50, reason="MAINTENANCE"))
        elif mutate == "receipt":
            session.add(MaterialReceipt(instance_id=iid, material_id=stock_id,
                                        quantity=2, available_at=50, source="fixture"))
        else:
            session.get(Worker, worker_id).status = "UNAVAILABLE"
        assert baseline.payload_hash == adapter.baseline_hash

    with pytest.raises(ValueError, match="factory start state changed"):
        _fork("g-world", "factory-state-mismatch", factory_state_sha256=digest)
    with session_scope() as session:
        assert not session.query(Instance).filter_by(name="factory-state-mismatch").count()
    assert FactoryReplayAdapter(source="g-world").factory_start["state_sha256"] != digest

    case = {"case_id": "g", "narrative": "M1 is down", "ground_truth": {
        "kind": "MACHINE", "machine_id": "M1", "occurred_at": 0}}
    path = run_replay((case,), repeats=1, seed=17, client_mode="scripted",
                      output=tmp_path / "replay.json", adapter=adapter, policies=("structured",))
    report = json.loads(path.read_text())
    assert report["factory_start"] == adapter.factory_start
    attempt, = report["attempts"]
    assert attempt["outcome"] == "ADAPTER_FAILURE"
    assert attempt["scope"] == "factory"
    assert attempt["factory_state_sha256"] == digest
