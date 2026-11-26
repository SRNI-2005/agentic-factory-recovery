"""Unit tests for the dashboard's AI Recovery Pipeline page."""
import sys
import types
from unittest.mock import MagicMock, Mock

import pytest

from coe.agents.state import RecoveryState


@pytest.fixture
def st(monkeypatch):
    """Streamlit stub that records rendering calls without starting a server."""
    module = types.ModuleType("streamlit")
    module.session_state = {"instance": "demo"}
    for name in ("warning", "error", "info", "markdown", "caption",
                 "empty", "progress", "slider", "plotly_chart"):
        setattr(module, name, Mock())
    module.stop = Mock(side_effect=SystemExit)
    module.chat_input = Mock(return_value=None)
    module.chat_message = Mock(return_value=MagicMock())
    status = MagicMock()
    status.__enter__.return_value = status
    module.status = Mock(return_value=status)
    module.columns = Mock(side_effect=lambda count: [Mock() for _ in range(count)])
    monkeypatch.setitem(sys.modules, "streamlit", module)
    return module


@pytest.fixture
def page(monkeypatch):
    from coe.agents import llm_client
    from coe.dashboard.pages import recovery

    monkeypatch.setattr(llm_client, "require_llm_config", Mock())
    monkeypatch.setattr(recovery, "_render_resource_status", Mock())
    monkeypatch.setattr(recovery, "_fetch_active_entries", Mock(return_value=[]))
    monkeypatch.setattr(recovery, "_derive_reference_clock", Mock(return_value=0))
    return recovery


@pytest.fixture
def stream(monkeypatch):
    from coe.agents import graph

    execute = Mock()
    monkeypatch.setattr(graph, "execute_recovery_streaming", execute)
    return execute


def _result(status, **state_fields):
    return {
        "status": status,
        "state": RecoveryState(instance_name="demo", **state_fields),
        "run_id": 1,
    }


def test_recovery_uses_real_settings_bindings():
    """CLI preflight tests must not leave mocks bound to recovery modules."""
    from coe.agents import llm_client
    from coe.agents.nodes import manager
    from coe.config import get_settings

    assert llm_client.get_settings is get_settings
    assert manager.get_settings is get_settings


def test_recovery_page_imports():
    from coe.dashboard.pages.recovery import render

    assert callable(render)


def test_render_no_instance(st, page):
    st.session_state.clear()

    with pytest.raises(SystemExit):
        page.render()
    st.warning.assert_called_once()
    st.chat_input.assert_not_called()


def test_render_no_llm_config(st, page):
    from coe.agents.llm_client import LLMConfigError, require_llm_config

    require_llm_config.side_effect = LLMConfigError("no key")

    with pytest.raises(SystemExit):
        page.render()
    assert any("LLM Configuration Required" in call.args[0]
               and "no key" in call.args[0]
               for call in st.markdown.call_args_list)
    st.chat_input.assert_not_called()


def test_render_idle_no_input(st, page, stream):
    page.render()

    st.chat_input.assert_called_once()
    st.status.assert_not_called()
    stream.assert_not_called()


def test_render_committed_recovery(st, page, stream, monkeypatch):
    explanation = Mock()
    monkeypatch.setattr(page, "_render_explanation", explanation)
    st.chat_input.return_value = "Machine M1 failed"
    result = _result(
        "COMMITTED",
        solution={"makespan": 120, "total_tardiness": 5, "status": "OPTIMAL"},
        committed_version_id=7,
        explanation="Reassigned ops due to M1 failure.",
    )
    stream.return_value = iter([{"node": "commit_node"}, result])

    page.render()

    stream.assert_called_once_with(
        "demo", trigger="CLI", narrative="Machine M1 failed", reference_clock=0,
    )
    explanation.assert_called_once_with(result["state"])
    messages = st.session_state["cockpit_messages"]
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert "Reassigned ops due to M1 failure." in messages[1]["content"]


def test_render_unknown_outcome(st, page, stream):
    st.chat_input.return_value = "Worker absent"
    stream.return_value = iter([_result(
        "UNKNOWN", solution={"status": "UNKNOWN", "makespan": None},
    )])

    page.render()

    st.info.assert_called_once()
    assert "budget-starved" in st.info.call_args.args[0]


def test_render_infeasible_outcome(st, page, stream):
    st.chat_input.return_value = "Critical failure"
    stream.return_value = iter([_result(
        "SOLVE_INFEASIBLE", solution={"status": "INFEASIBLE"},
    )])

    page.render()

    assert any("SOLVE_INFEASIBLE" in call.args[0]
               for call in st.markdown.call_args_list)
    st.info.assert_not_called()


def test_render_no_explanation(st, page, stream):
    st.chat_input.return_value = "Another disruption"
    stream.return_value = iter([_result("COMMITTED")])

    page.render()

    assert all("Recovery Explanation & Root Cause" not in call.args[0]
               for call in st.markdown.call_args_list)


def test_outcome_text_committed_with_explanation():
    from coe.dashboard.pages.recovery import _outcome_text

    state = _result(
        "COMMITTED",
        solution={"makespan": 120, "total_tardiness": 5, "status": "OPTIMAL"},
        explanation="M1 failure handled.",
    )["state"]

    text = _outcome_text("COMMITTED", state)
    assert "COMMITTED" in text
    assert "M1 failure handled." in text
    assert "120" in text


def test_outcome_text_unknown():
    from coe.dashboard.pages.recovery import _outcome_text

    state = _result("UNKNOWN", solution={"status": "UNKNOWN"})["state"]

    text = _outcome_text("UNKNOWN", state)
    assert "UNKNOWN" in text
    assert "budget-exhausted" in text


def test_node_labels_cover_all_graph_nodes():
    from coe.dashboard.pages.recovery import _NODE_LABELS

    assert set(_NODE_LABELS) == {
        "entry", "translate", "ingest",
        "machine_agent", "production_agent", "inventory_agent", "worker_agent",
        "strategy", "manager_compile", "solve_node",
        "gate_node", "commit_node", "verify_node", "explain_node", "quantum_shadow",
    }


def test_solve_label_sets_duration_expectation():
    from coe.dashboard.pages.recovery import _NODE_LABELS

    assert "2 min" in _NODE_LABELS["solve_node"][1]


def test_streaming_feed_renders_progressive_lines(st, page, stream):
    st.chat_input.return_value = "Tool break"
    stream.return_value = iter([
        {"node": "entry"}, {"node": "translate"}, {"node": "solve_node"},
        _result("COMMITTED"),
    ])
    diagram, details = Mock(), Mock()
    st.empty.side_effect = [diagram, details]

    page.render()

    assert diagram.markdown.call_count == 3
    labels = [call.args[0] for call in details.markdown.call_args_list]
    assert len(labels) == 3
    assert "Initializing" in labels[0]
    assert "translating" in labels[1]
    assert "CP-SAT solving schedule" in labels[2]
    progress = [call.args[0]
                for call in st.progress.return_value.progress.call_args_list]
    assert len(progress) == 4
    assert 0 < progress[0] < progress[1] < progress[2] < progress[3] == 1


def test_streaming_unknown_preserves_budget_starved_info(st, page, stream):
    st.chat_input.return_value = "Budget exhaustion"
    stream.return_value = iter([
        {"node": "entry"}, {"node": "solve_node"},
        _result("UNKNOWN", solution={"status": "UNKNOWN"}),
    ])

    page.render()

    assert "budget-starved" in st.info.call_args.args[0]
    assert "budget-exhausted" in st.session_state["cockpit_messages"][-1]["content"]


def test_render_diff_animation_uses_slider_not_sleep(st, page, monkeypatch):
    from plotly.graph_objects import Figure

    from coe.dashboard import diff

    before = [{"job_name": "J1", "machine_name": "M1", "start_time": 0,
               "end_time": 10, "sequence_number": 1}]
    after = [dict(before[0], machine_name="M2")]
    frames = [Figure(), Figure()]
    page._fetch_active_entries.return_value = after
    schedule_frames = Mock(return_value=frames)
    monkeypatch.setattr(diff, "schedule_frames", schedule_frames)
    st.slider.return_value = 1

    page._render_diff_animation("demo", before)

    schedule_frames.assert_called_once_with(before, after)
    st.slider.assert_called_once_with("Recovery move", 1, 2, 2)
    assert [call.args[0] for call in st.plotly_chart.call_args_list] == frames[::-1]
