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
    output = run_replay((case,), repeats=1, seed=17, client_mode="scripted",
        output=tmp_path / "recovery_replay.json", adapter=DatabaseReplayAdapter())
    attempts = json.loads(output.read_text())["attempts"]
    assert {row["policy"] for row in attempts} == {
        "structured", "deterministic_text", "llm_translation", "full_llm"}
    assert all(row["outcome"] == "COMMITTED" for row in attempts), attempts
    assert all(row["internal_gate"] is True for row in attempts)
    assert next(row for row in attempts if row["policy"] == "structured")[
        "independent_valid"] is True
    assert all(row["independent_valid"] is not None for row in attempts)
    assert all(row["solver_calls"] == 1 for row in attempts)
    assert all(any(t["node"] == "solve_node" for t in row["node_timings"])
               for row in attempts)
