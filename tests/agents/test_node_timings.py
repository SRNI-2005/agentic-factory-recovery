import time
from contextlib import nullcontext
from typing import TypedDict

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
    from langgraph.graph import END, START, StateGraph

    from coe.agents.timing import NodeTimings

    class StubState(TypedDict):
        count: int

    def increment(state: StubState) -> StubState:
        return {"count": state["count"] + 1}

    nodes = ("one", "two", "three", "four")
    repetitions = 16

    def compile_graph(timings=None):
        builder = StateGraph(StubState)
        for name in nodes:
            builder.add_node(name, timings.wrap(name, increment) if timings else increment)
        path = (START, *nodes, END)
        for source, target in zip(path, path[1:]):
            builder.add_edge(source, target)
        return builder.compile()

    timings = NodeTimings()
    plain = compile_graph()
    timed = compile_graph(timings)
    initial = {"count": 0}

    # Warm both graphs before measuring their invocations.
    assert plain.invoke(initial) == timed.invoke(initial) == {"count": len(nodes)}

    def elapsed_ns(app):
        started = time.perf_counter_ns()
        app.invoke(initial)
        return time.perf_counter_ns() - started

    differences = []
    for repetition in range(repetitions):
        if repetition % 2 == 0:
            plain_ns, timed_ns = elapsed_ns(plain), elapsed_ns(timed)
        else:
            timed_ns, plain_ns = elapsed_ns(timed), elapsed_ns(plain)
        differences.append(timed_ns - plain_ns)

    assert len(timings.rows()) == (repetitions + 1) * len(nodes)
    # Count every slowdown so faster pairs cannot cancel a regression.
    overhead_ns = sum(max(0, difference) for difference in differences)
    assert overhead_ns < 10_000_000, f"{overhead_ns / 1e6:.3f} ms over {repetitions} pairs"


@pytest.mark.parametrize("streaming", [False, True], ids=["regular", "streaming"])
def test_node_offsets_include_client_setup(monkeypatch, streaming):
    from coe.agents import graph, llm_client
    from coe.agents.timing import NodeTimings

    now_ns = 0
    recorded = {}

    def make_client():
        nonlocal now_ns
        now_ns += 2_000_000_000
        return object()

    def fail_translate(*args, **kwargs):
        raise RuntimeError("injected graph failure")

    def capture_run(instance_name, **run):
        recorded.update(run)
        return 1

    monkeypatch.setattr(llm_client, "make_llm_client", make_client)
    monkeypatch.setattr(graph, "NodeTimings", lambda: NodeTimings(clock=lambda: now_ns))
    monkeypatch.setattr(graph, "run_translate", fail_translate)
    monkeypatch.setattr(graph, "InstanceRunLock", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(graph, "record_run", capture_run)

    if streaming:
        output = list(graph.execute_recovery_streaming("test", trigger="CLI"))[-1]
    else:
        output = graph.execute_recovery("test", trigger="CLI")

    assert output["status"] == "STREAMING_ERROR"
    entry = recorded["node_timings_json"][0]
    assert entry == {"node": "entry", "started_at": 2.0, "ended_at": 2.0}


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

    def fail_translate(*args, **kwargs):
        raise RuntimeError("injected graph failure")

    monkeypatch.setattr(graph_mod, "run_translate", fail_translate)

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
    assert [row["node"] for row in saved] == ["entry", "translate"]
    entry, translate = saved
    assert (0 <= entry["started_at"] <= entry["ended_at"]
            <= translate["started_at"] <= translate["ended_at"])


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
