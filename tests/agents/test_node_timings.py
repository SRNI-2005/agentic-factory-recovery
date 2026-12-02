import time

import pytest

def test_node_timings_records_repeated_nodes_and_exceptions():
    from coe.agents.timing import NodeTimings

    ticks = iter((0, 10, 20, 30, 40, 50, 60))
    timings = NodeTimings(clock=lambda: next(ticks))

    def okay(value):
        return value + 1

    def broken(_value):
        raise RuntimeError("node failed")

    assert timings.wrap("repeat", okay)(1) == 2
    assert timings.wrap("repeat", okay)(2) == 3
    with pytest.raises(RuntimeError, match="node failed"):
        timings.wrap("broken", broken)(None)

    rows = timings.rows()
    assert [row["node"] for row in rows] == ["repeat", "repeat", "broken"]
    assert [(row["started_at"], row["ended_at"]) for row in rows] == [
        (1e-08, 2e-08), (3e-08, 4e-08), (5e-08, 6e-08)]
    assert all(a["ended_at"] <= b["started_at"]
               for a, b in zip(rows, rows[1:]))


def test_instrumentation_overhead_stays_below_ten_milliseconds():
    from coe.agents.timing import NodeTimings

    count = 1000

    def invoke(wrapped):
        fn = (NodeTimings().wrap("noop", lambda n: n) if wrapped
              else lambda n: n)
        for i in range(count):
            fn(i)

    samples = []
    for _ in range(10):
        start = time.perf_counter_ns()
        invoke(False)
        plain = time.perf_counter_ns() - start
        start = time.perf_counter_ns()
        invoke(True)
        timed = time.perf_counter_ns() - start
        samples.append(timed - plain)

    assert min(samples) < 10_000_000


@pytest.fixture
def timing_world(clean_db):
    from tests.agents.worlds import build_g_world

    build_g_world(clean_db)
    return "g-world"


@pytest.mark.parametrize("streaming", [False, True], ids=["regular", "streaming"])
@pytest.mark.db
def test_recorded_failure_persists_node_timings(
        timing_world, monkeypatch, streaming):
    import coe.agents.graph as graph_mod
    from sqlalchemy import text
    from coe.db.session import make_engine

    class FailingApp:
        def __init__(self, timings):
            self.timings = timings

        def _fail(self, _state):
            raise RuntimeError("injected graph failure")

        def invoke(self, initial):
            return self.timings.wrap("translate", self._fail)(initial)

        def stream(self, initial, stream_mode=None):
            self.timings.wrap("translate", self._fail)(initial)
            yield {"translate": None}

    monkeypatch.setattr(
        graph_mod, "build_graph",
        lambda client, *, max_retries=None, timings=None: FailingApp(timings))

    if streaming:
        output = list(graph_mod.execute_recovery_streaming(
            timing_world, trigger="CLI", narrative="failure", client=object(),
            lock_wait=5))[-1]
    else:
        output = graph_mod.execute_recovery(
            timing_world, trigger="CLI", narrative="failure", client=object(),
            lock_wait=5)

    assert output["status"] == "STREAMING_ERROR"
    with make_engine().begin() as conn:
        saved = conn.execute(text(
            "SELECT node_timings_json FROM recovery_runs WHERE id=:id"),
            {"id": output["run_id"]}).scalar_one()
    assert [row["node"] for row in saved] == ["translate"]
    assert 0 <= saved[0]["started_at"] <= saved[0]["ended_at"]


@pytest.mark.db
def test_successful_graph_persists_all_node_timings(timing_world):
    from coe.agents.graph import execute_recovery
    from sqlalchemy import text
    from coe.db.session import make_engine
    from tests.fixtures.llm.fake_client import FakeLLMClient

    translate_ok = ('{"kind": "MACHINE", "instance_id": "g-world", '
                    '"machine_id": "M2", "event_type": "FAILURE", '
                    '"occurred_at": 30, "severity": "HIGH", '
                    '"estimated_downtime": 200, "narrative_excerpt": "boom"}')
    client = FakeLLMClient([
        translate_ok,
        '{"candidates": [], "final": true}',
        "Rerouted affected work.",
    ])
    output = execute_recovery(
        timing_world, trigger="CLI", narrative="boom", reference_clock=30,
        client=client, lock_wait=5)
    assert output["status"] == "COMMITTED"

    with make_engine().begin() as conn:
        saved = conn.execute(text(
            "SELECT node_timings_json FROM recovery_runs WHERE id=:id"),
            {"id": output["run_id"]}).scalar_one()
    nodes = [row["node"] for row in saved]
    assert nodes == [
        "entry", "translate", "ingest", "machine_agent", "production_agent",
        "inventory_agent", "worker_agent", "strategy", "manager_compile",
        "solve_node", "gate_node", "commit_node", "verify_node", "explain_node",
    ]
    assert all(0 <= row["started_at"] <= row["ended_at"] for row in saved)
