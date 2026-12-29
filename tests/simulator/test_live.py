# tests/simulator/test_live.py
"""Live-day engine (spec 2026-09-13 §3/§7)."""
import pytest

pytestmark = pytest.mark.db


def _no_factory():
    return None


def test_live_day_walks_completions_no_interruptions(sim_factory_instance):
    """Spec AC 1: zero queued disruptions -> zero solves, honest ticks."""
    from coe.simulator.live import live_day

    items = list(live_day(sim_factory_instance, speed="instant"))
    assert not any(str(i.get("event", "")).startswith("recovery")
                   for i in items)
    ticks = [i for i in items if i["event"] == "tick"]
    assert ticks, "no completion boundaries recorded"
    import math
    prev = -math.inf
    for i in ticks:
        assert i["t"] > prev          # strictly advancing clock
        prev = i["t"]
        assert isinstance(i["completed"], int)
        assert isinstance(i["stock"], dict)
    assert items[-1]["event"] == "day_end"
    # determinism: identical (start, empty queue) -> identical chunk seq
    keys1 = [(i["event"], i["t"]) for i in items]
    items2 = list(live_day(sim_factory_instance, speed="instant"))
    assert keys1 == [(i["event"], i["t"]) for i in items2]


def test_live_day_requires_baseline(clean_db):
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope
    from coe.simulator.live import LiveDayError, live_day

    with session_scope() as s:
        s.add(Instance(name="live-no-base", source_name="synthetic"))
    with pytest.raises(LiveDayError, match="baseline"):
        list(live_day("live-no-base", speed="instant"))


def test_unidentified_disruption_holds_playback_at_report_minute(clean_db):
    from coe.agents.degraded_client import DegradedLLMClient
    from coe.simulator.live import InterruptQueue, live_day
    from tests.agents.worlds import build_g_world

    build_g_world(clean_db)
    queue = InterruptQueue()
    queue.push("A workstation stopped.")
    chunks = list(live_day("g-world", start_clock=2, interrupt_queue=queue,
                           llm_client_factory=DegradedLLMClient))
    assert chunks[-1]["status"] == "CLARIFICATION_REQUIRED"
    assert chunks[-1]["t"] == 2
    assert "resource ID" in chunks[-1]["question"]


def test_lowercase_machine_failure_switches_board_to_recovery(clean_db):
    from coe.agents.degraded_client import DegradedLLMClient
    from coe.dashboard.pages.simulate import _feed_line, _fetch_active_entries
    from coe.db.models.fjsp import Machine
    from coe.db.session import session_scope
    from coe.simulator.live import InterruptQueue, live_day
    from tests.agents.worlds import build_g_world

    build_g_world(clean_db)
    with session_scope() as session:
        machines = {m.name: m for m in session.query(Machine)}
        machines["M1"].name = "M3"
        machines["M2"].name = "M0"

    before = _fetch_active_entries("g-world")
    assert {entry["machine_name"] for entry in before} == {"M3"}

    queue = InterruptQueue()
    queue.push("m3 is not working")
    chunks = list(live_day("g-world", start_clock=2,
                           llm_client_factory=DegradedLLMClient,
                           interrupt_queue=queue))
    outcome = next(chunk for chunk in chunks if chunk["event"] == "recovery")
    assert outcome["status"] == "COMMITTED"

    after = _fetch_active_entries("g-world")
    assert len(after) == len(before)
    assert {entry["version_id"] for entry in after}.isdisjoint(
        entry["version_id"] for entry in before)
    assert {entry["machine_name"] for entry in after} == {"M0"}
    assert all(entry["start_time"] >= 2 for entry in after)
    line = _feed_line(outcome)
    assert "✓ COMMITTED" in line
    assert "J-A-O1 M3 → M0" in line
    assert "J-B-O1 M3 → M0" in line


def test_timed_machine_maintenance_commits_bounded_downtime(clean_db):
    from coe.agents.degraded_client import DegradedLLMClient
    from coe.dashboard.pages.simulate import _fetch_active_entries
    from coe.db.models.downtime import MachineDowntimeWindow
    from coe.db.models.fjsp import Machine
    from coe.db.models.recovery import RecoveryRun
    from coe.db.session import session_scope
    from coe.simulator.live import InterruptQueue, live_day
    from tests.agents.worlds import build_g_world

    build_g_world(clean_db)
    queue = InterruptQueue()
    queue.push("m1 maintenance for 30 minutes")
    chunks = list(live_day("g-world", start_clock=2,
                           llm_client_factory=DegradedLLMClient,
                           interrupt_queue=queue))
    assert next(c for c in chunks if c["event"] == "recovery")["status"] == "COMMITTED"
    with session_scope() as session:
        record = session.query(RecoveryRun).one().disruption_record_json
        assert (record["event_type"], record["estimated_downtime"]) == ("MAINTENANCE", 30)
        assert session.query(Machine).filter_by(name="M1").one().status == "ACTIVE"
        window = session.query(MachineDowntimeWindow).one()
        assert (window.downtime_from, window.downtime_until) == (2, 32)
    assert all(entry["machine_name"] != "M1" or not 2 <= entry["start_time"] < 32
               for entry in _fetch_active_entries("g-world"))


@pytest.mark.parametrize(("report", "absence_until"), [
    ("w3 called in sick", None),
    ("w3 is unavailable again for 30 minutes", 32),
])
def test_lowercase_worker_absence_preserves_history_and_reassigns_future_work(
        clean_db, report, absence_until):
    from coe.agents.degraded_client import DegradedLLMClient
    from coe.dashboard.pages.simulate import _fetch_active_entries
    from coe.db.models.downtime import WorkerAbsenceWindow
    from coe.db.models.fjsp import OperationMachineAlternative
    from coe.db.models.schedule import ScheduleEntry
    from coe.db.models.workers import (
        OperationMachineWorkerTime, Worker, WorkerAvailabilityWindow,
    )
    from coe.db.session import session_scope
    from coe.simulator.live import InterruptQueue, live_day
    from tests.agents.worlds import build_g_world

    build_g_world(clean_db)
    with session_scope() as session:
        alternatives = session.query(OperationMachineAlternative).all()
        instance_id = alternatives[0].instance_id
        absent = Worker(instance_id=instance_id, name="W3")
        replacement = Worker(instance_id=instance_id, name="W4")
        session.add_all([absent, replacement])
        session.flush()
        for worker in (absent, replacement):
            session.add(WorkerAvailabilityWindow(
                instance_id=instance_id, worker_id=worker.id, available_from=0,
                available_until=100, source_pattern="test"))
            for alt in alternatives:
                session.add(OperationMachineWorkerTime(
                    instance_id=instance_id, operation_id=alt.operation_id,
                    machine_id=alt.machine_id, worker_id=worker.id,
                    processing_time=alt.processing_time))
        for entry in session.query(ScheduleEntry).filter_by(instance_id=instance_id):
            entry.worker_id = absent.id

    queue = InterruptQueue()
    queue.push(report)
    chunks = list(live_day("g-world", start_clock=2,
                           llm_client_factory=DegradedLLMClient,
                           interrupt_queue=queue))
    outcome = next(chunk for chunk in chunks if chunk["event"] == "recovery")
    assert outcome["status"] == "COMMITTED"

    board = {entry["job_name"]: entry for entry in _fetch_active_entries("g-world")}
    assert set(board) == {"J-A", "J-B"}
    assert board["J-A"]["is_frozen"]
    assert (board["J-A"]["worker_name"], board["J-A"]["start_time"]) == ("W3", 0)
    assert (board["J-B"]["worker_name"], board["J-B"]["is_frozen"]) == ("W4", False)
    assert board["J-B"]["start_time"] >= 2
    with session_scope() as session:
        assert session.query(Worker).filter_by(name="W3").one().status == "UNAVAILABLE"
        assert session.query(Worker).filter_by(name="W4").one().status == "AVAILABLE"
        window = session.query(WorkerAbsenceWindow).one()
        assert (window.absence_from, window.absence_until) == (2, absence_until)


@pytest.mark.parametrize(("receipt_at", "stock"), [(None, 5), (200, 5), (None, 10)],
                         ids=["permanent-shortfall", "late-receipt", "stock-sufficient"])
def test_lowercase_material_shortage_uses_recorded_supply(clean_db, receipt_at, stock):
    from coe.agents.degraded_client import DegradedLLMClient
    from coe.dashboard.pages.simulate import _fetch_active_entries
    from coe.db.models.materials import Material
    from coe.db.models.recovery import RecoveryRun
    from coe.db.session import session_scope
    from coe.simulator.live import InterruptQueue, live_day
    from tests.agents.worlds import build_shortage_world

    name = build_shortage_world("live-material", receipt_at)
    with session_scope() as session:
        material = session.query(Material).filter_by(sku="MAT-X").one()
        material.sku = "MAT-001"
        material.initial_stock = stock

    before = _fetch_active_entries(name)
    queue = InterruptQueue()
    queue.push("mat-001 shortage, delivery is stuck")
    chunks = list(live_day(name, start_clock=5, llm_client_factory=DegradedLLMClient,
                           interrupt_queue=queue))
    outcome = next(chunk for chunk in chunks if chunk["event"] == "recovery")
    assert outcome["status"] == "COMMITTED"
    after = _fetch_active_entries(name)
    assert after[0]["version_id"] != before[0]["version_id"]
    assert min(entry["start_time"] for entry in after) >= 5

    with session_scope() as session:
        record = session.query(RecoveryRun).one().disruption_record_json
        assert (record["kind"], record["event_type"], record["material_sku"]) == (
            "MATERIAL", "MATERIAL_SHORTAGE", "MAT-001")
        assert session.query(Material).filter_by(sku="MAT-001").one().initial_stock == stock

    if stock == 5 and receipt_at is None:
        assert {entry["job_name"] for entry in after} == {"J-A"}
    else:
        assert {entry["job_name"] for entry in after} == {"J-A", "J-B"}
        if receipt_at is not None:
            assert max(entry["start_time"] for entry in after) >= receipt_at


def test_unknown_resource_reports_leave_active_schedule_intact(clean_db):
    from coe.agents.degraded_client import DegradedLLMClient
    from coe.dashboard.pages.simulate import _fetch_active_entries
    from coe.simulator.live import InterruptQueue, live_day
    from tests.agents.worlds import build_g_world

    build_g_world(clean_db)
    before = _fetch_active_entries("g-world")
    queue = InterruptQueue()
    for report in ("m999 is not working", "w999 absent", "mat-999 shortage",
                   "m1 and m2 both failed"):
        queue.push(report)
    chunks = list(live_day("g-world", start_clock=2,
                           llm_client_factory=DegradedLLMClient,
                           interrupt_queue=queue))
    outcomes = [chunk["status"] for chunk in chunks if chunk["event"] == "recovery"]
    assert outcomes == ["TRANSLATION_FAILED"] * 4
    assert _fetch_active_entries("g-world") == before


def test_live_interrupt_solves_commits_resumes(sim_factory_instance):
    """Spec AC §8.2: a pushed narrative resolves at the CURRENT clock; the
    recovered version commits and the board resumes (post-board ticks)."""
    from coe.agents.degraded_client import DegradedLLMClient
    from coe.simulator.live import InterruptQueue, live_day

    q = InterruptQueue()
    q.push("M3 gearbox seized, sparks everywhere")
    items = list(live_day(sim_factory_instance, speed="instant",
                          llm_client_factory=DegradedLLMClient,
                          interrupt_queue=q))
    kinds = [i["event"] for i in items]
    assert kinds.count("recovery_start") == 1
    assert kinds.count("recovery") == 1
    solve_t = next(i["t"] for i in items if i["event"] == "recovery")
    first_tick = next(i["t"] for i in items if i["event"] == "tick")
    # the walk resolves at the CURRENT clock (§8.2); queued before any tick
    # advances, that is start_clock=0 — at or before the first boundary
    assert solve_t <= first_tick, "interrupt fires at the FIRST boundary"
    post = [i for i in items if i["event"] == "tick" and i["t"] > solve_t]
    assert post, "board must resume with ticks after the solve"
    # exactly one RECOVERY version committed on the clone
    from sqlalchemy import text

    from coe.db.session import make_engine
    with make_engine().connect() as c:
        rec_n, base_n = c.execute(text(
            "SELECT SUM(CASE WHEN sv.schedule_type='RECOVERY' THEN 1 ELSE 0 END), "
            "       SUM(CASE WHEN sv.schedule_type='BASELINE' THEN 1 ELSE 0 END) "
            "FROM schedule_versions sv JOIN instances i ON i.id=sv.instance_id "
            "WHERE i.name = :n"), {"n": sim_factory_instance}).fetchone()
    assert base_n >= 1 and rec_n == 1
