"""Cockpit page — narrative-driven recovery chat with live AI decision feed.

Enhanced with:
- Visual disruption detection and display
- Before/after schedule comparison metrics
- Professional outcome rendering
"""
from __future__ import annotations


def render() -> None:
    import streamlit as st

    from coe.agents.llm_client import LLMConfigError, require_llm_config
    from coe.config import get_settings
    from coe.dashboard.components import disruption_alert_html

    instance_name: str | None = st.session_state.get("instance")
    if not instance_name:
        st.warning("Select an instance in the sidebar.")
        st.stop()

    st.markdown("# 🤖 AI Recovery Cockpit")
    st.caption("Describe a disruption in natural language and watch the AI agents fix the schedule")

    # --- LLM preflight ---
    try:
        require_llm_config(get_settings())
    except LLMConfigError as exc:
        st.markdown(f"""
        <div class="glass-card" style="border-color: rgba(245,158,11,0.4);">
            <div style="display: flex; align-items: center; gap: 1rem;">
                <span style="font-size: 2rem;">⚠️</span>
                <div>
                    <div style="font-weight: 600; color: #f59e0b; font-size: 1.1rem;">
                        LLM Configuration Required
                    </div>
                    <div style="color: #94a3b8; margin-top: 0.3rem;">
                        {exc}<br>
                        Set <code>GOOGLE_API_KEY</code> or <code>OPENAI_API_KEY</code>
                        in your <code>.env</code> file.
                    </div>
                </div>
            </div>
        </div>""", unsafe_allow_html=True)
        st.stop()

    # --- Show active disruptions ---
    _show_active_disruptions(instance_name)

    # --- How it works ---
    with st.expander("💡 How the AI Recovery Works", expanded=False):
        st.markdown("""
        <div style="color: #cbd5e1; line-height: 1.8;">
            <strong>1. You describe the problem</strong> — "Machine M3 is broken" or "Worker W2 is sick"<br>
            <strong>2. LLM translates</strong> your natural language into structured disruption data<br>
            <strong>3. Four AI agents investigate</strong> — Machine, Production, Inventory, and Worker agents<br>
            <strong>4. LLM formulates strategy</strong> — proposes which operations to move and where<br>
            <strong>5. CP-SAT solver</strong> computes the mathematically optimal new schedule<br>
            <strong>6. Quality gate validates</strong> the solution meets all constraints<br>
            <strong>7. Schedule committed</strong> and LLM explains what changed and why
        </div>""", unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # --- chat history ---
    if "cockpit_messages" not in st.session_state:
        st.session_state["cockpit_messages"] = []

    _render_history(st.session_state["cockpit_messages"])

    # --- user input ---
    prompt = st.chat_input("Describe the disruption to recover from…")
    if not prompt:
        return

    st.session_state["cockpit_messages"].append({"role": "user", "content": prompt})
    _render_user_bubble(prompt)

    with st.chat_message("assistant"):
        _run_recovery(instance_name, prompt)


def _show_active_disruptions(instance_name: str) -> None:
    """Show any currently detected disruptions."""
    import streamlit as st
    from sqlalchemy import text
    from coe.dashboard.data import machines_overview, workers_overview
    from coe.dashboard.components import disruption_alert_html
    from coe.db.session import session_scope

    with session_scope() as session:
        row = session.execute(
            text("SELECT id FROM instances WHERE name = :n"),
            {"n": instance_name},
        ).mappings().first()
        if row is None:
            return
        iid = row["id"]
        machines = machines_overview(session, iid)
        workers = workers_overview(session, iid)

    failed = [
        m for m in machines
        if (m.get("status") if isinstance(m, dict) else m.status) in ("FAILED", "MAINTENANCE")
    ]
    absent = [
        w for w in workers
        if (w.get("status") if isinstance(w, dict) else w.status) == "UNAVAILABLE"
        or (w.get("absent_since") if isinstance(w, dict) else w.absent_since) is not None
    ]

    if failed or absent:
        st.markdown("### ⚡ Active Disruptions")
        for m in failed:
            name = m.get("name") if isinstance(m, dict) else m.name
            status = m.get("status") if isinstance(m, dict) else m.status
            st.markdown(
                disruption_alert_html(
                    f"Machine {name} Disrupted",
                    f"Machine <strong>{name}</strong> is currently {status} and needs recovery.",
                    severity="HIGH",
                    resource_type="MACHINE",
                    resource_name=name,
                ),
                unsafe_allow_html=True)
        for w in absent:
            name = w.get("name") if isinstance(w, dict) else w.name
            st.markdown(
                disruption_alert_html(
                    f"Worker {name} Unavailable",
                    f"Worker <strong>{name}</strong> is absent — tasks need reassignment.",
                    severity="MEDIUM",
                    resource_type="WORKER",
                    resource_name=name,
                ),
                unsafe_allow_html=True)
        st.markdown("<br>", unsafe_allow_html=True)


# ------------------------------------------------------------------
# rendering helpers
# ------------------------------------------------------------------

def _render_history(messages: list[dict]) -> None:
    import streamlit as st
    for msg in messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])


def _render_user_bubble(text: str) -> None:
    import streamlit as st
    with st.chat_message("user"):
        st.markdown(text)


_NODE_LABELS: dict[str, str] = {
    "entry": "🚀 Initializing recovery pipeline",
    "translate": "🔄 LLM translating disruption narrative",
    "ingest": "📥 Ingesting telemetry data",
    "machine_agent": "🔧 Machine Agent investigating",
    "production_agent": "📊 Production Agent analyzing",
    "inventory_agent": "📦 Inventory Agent checking stock",
    "worker_agent": "👷 Worker Agent assessing availability",
    "strategy": "📋 LLM formulating recovery strategy",
    "manager_compile": "⚙️ Compiling strategy for solver",
    "solve_node": "🧮 CP-SAT solver computing optimal schedule",
    "gate_node": "🚪 Quality gate validating solution",
    "commit_node": "💾 Committing recovery schedule",
    "verify_node": "✅ Verifying schedule integrity",
    "explain_node": "📝 LLM generating explanation",
    "quantum_shadow": "⚛️ Quantum shadow node computing QAOA benchmark",
}


def _derive_reference_clock(instance_name: str) -> int:
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from coe.db.session import make_engine

    with Session(make_engine()) as session:
        row = session.execute(
            text("SELECT id FROM instances WHERE name = :n"),
            {"n": instance_name},
        ).mappings().first()
        if row is None:
            return 0
        latest = session.execute(text(
            "SELECT MAX(se.end_time) FROM schedule_entries se "
            "WHERE se.instance_id = :iid"
        ), {"iid": row["id"]}).scalar()
        return int(latest) if latest else 0


def _run_recovery(instance_name: str, narrative: str) -> None:
    import streamlit as st

    from coe.agents.graph import execute_recovery_streaming
    from coe.dashboard.components import schedule_comparison_header

    # Capture the active schedule BEFORE recovery runs
    before_entries = _fetch_active_entries(instance_name)
    before_metrics = _compute_schedule_metrics(before_entries)
    reference_clock = _derive_reference_clock(instance_name)

    with st.status("🤖 AI is analyzing and fixing the schedule…", expanded=True) as status:
        feed_lines: list[str] = []
        feed_area = st.empty()

        result = None
        for chunk in execute_recovery_streaming(
            instance_name, trigger="CLI", narrative=narrative,
            reference_clock=reference_clock,
        ):
            if "node" in chunk:
                label = _NODE_LABELS.get(chunk["node"], chunk["node"])
                feed_lines.append(f"- {label}")
                feed_area.markdown("\n".join(feed_lines))
            else:
                result = chunk

    if result is None:
        st.error("Recovery pipeline returned no result.")
        return

    status.update(
        label=f"Recovery finished — **{result['status']}**",
        state="complete",
    )

    final = result["state"]

    # Before/After comparison
    if result["status"] == "COMMITTED":
        after_entries = _fetch_active_entries(instance_name)
        after_metrics = _compute_schedule_metrics(after_entries)
        st.markdown(
            schedule_comparison_header(before_metrics, after_metrics),
            unsafe_allow_html=True,
        )

    _render_outcome(result["status"], final)

    # Schedule diff animation on COMMITTED recovery
    if result["status"] == "COMMITTED":
        _render_diff_animation(instance_name, before_entries)

    st.session_state["cockpit_messages"].append(
        {"role": "assistant", "content": _outcome_text(result["status"], final)},
    )


# ------------------------------------------------------------------
# outcome rendering
# ------------------------------------------------------------------

def _render_outcome(status: str, state) -> None:
    import streamlit as st

    if status == "COMMITTED":
        icon, color = "✅", "#10b981"
    elif status in ("SOLVE_INFEASIBLE", "GATE_FAILED"):
        icon, color = "❌", "#f43f5e"
    else:
        icon, color = "⚠️", "#f59e0b"

    st.markdown(f"""
    <div style="background: rgba(17,22,56,0.6); border: 1px solid {color}40;
                border-radius: 12px; padding: 1.2rem; margin: 1rem 0;">
        <div style="display: flex; align-items: center; gap: 0.8rem; margin-bottom: 0.8rem;">
            <span style="font-size: 1.5rem;">{icon}</span>
            <span style="color: {color}; font-weight: 700; font-size: 1.1rem;">{status}</span>
        </div>
    """, unsafe_allow_html=True)

    # Key metrics if solved
    solution = getattr(state, "solution", None)
    if solution and isinstance(solution, dict):
        c1, c2, c3 = st.columns(3)
        c1.metric("Makespan", f"{solution.get('makespan', '—')} min")
        c2.metric("Total Tardiness", f"{solution.get('total_tardiness', '—')} min")
        c3.metric("Solver Status", solution.get("status", "—"))

    # Explanation prose
    explanation = getattr(state, "explanation", None)
    if explanation:
        st.markdown(f"""
        <div style="background: rgba(255,255,255,0.03); border-left: 3px solid #6366f1;
                    padding: 0.8rem 1rem; margin-top: 0.8rem; border-radius: 0 8px 8px 0;">
            <div style="color: #6366f1; font-weight: 600; font-size: 0.8rem;
                        text-transform: uppercase; margin-bottom: 0.3rem;">
                AI Recovery Summary
            </div>
            <div style="color: #cbd5e1; line-height: 1.6; font-size: 0.95rem;">
                {explanation}
            </div>
        </div>
        """, unsafe_allow_html=True)

    # Errors / warnings
    errors = getattr(state, "errors", [])
    if errors:
        for err in errors:
            st.error(f"⚠️ {err}")

    st.markdown("</div>", unsafe_allow_html=True)


def _fetch_active_entries(instance_name: str) -> list[dict]:
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from coe.db.session import make_engine

    with Session(make_engine()) as session:
        row = session.execute(
            text("SELECT id FROM instances WHERE name = :n"),
            {"n": instance_name},
        ).mappings().first()
        if row is None:
            return []
        instance_id = row["id"]

        entries = session.execute(text(
            "SELECT se.id, se.operation_id, se.machine_id, se.worker_id, "
            "       se.start_time, se.end_time, se.processing_time, "
            "       se.setup_time, se.is_frozen, se.status, "
            "       m.name AS machine_name, w.name AS worker_name, "
            "       j.name AS job_name, o.sequence_number "
            "FROM active_schedule a "
            "JOIN schedule_entries se ON se.schedule_version_id = a.schedule_version_id "
            "JOIN machines m ON m.id = se.machine_id "
            "LEFT JOIN workers w ON w.id = se.worker_id "
            "JOIN operations o ON o.id = se.operation_id "
            "JOIN jobs j ON j.id = o.job_id "
            "WHERE a.instance_id = :iid "
            "ORDER BY m.name ASC, se.start_time ASC, j.name ASC, "
            "         o.sequence_number ASC"
        ), {"iid": instance_id}).mappings().all()
        return [dict(e) for e in entries]


def _compute_schedule_metrics(entries: list[dict]) -> dict | None:
    if not entries:
        return None
    makespan = max(int(e.get("end_time", 0)) for e in entries)
    return {
        "makespan": makespan,
        "total_tardiness": 0,
        "solver_status": "ACTIVE",
    }


def _render_diff_animation(instance_name: str, before_entries: list[dict]) -> None:
    import streamlit as st

    from coe.dashboard.diff import schedule_frames
    from coe.dashboard.theme import apply_plotly_theme

    after_entries = _fetch_active_entries(instance_name)
    frames = schedule_frames(before_entries, after_entries)
    if not frames:
        return

    st.subheader("🔄 Schedule Transition")
    for frame in frames:
        apply_plotly_theme(frame)
    st.plotly_chart(frames[-1], width='stretch')
    if len(frames) > 1:
        idx = st.slider("Recovery move", 1, len(frames), len(frames))
        st.plotly_chart(frames[idx - 1], width='stretch')


def _outcome_text(status: str, state) -> str:
    parts = [f"Recovery outcome: **{status}**"]

    solution = getattr(state, "solution", None)
    if solution:
        parts.append(
            f"Makespan {solution.get('makespan', '—')} · "
            f"Tardiness {solution.get('total_tardiness', '—')} · "
            f"Solver {solution.get('status', '—')}"
        )

    if status == "COMMITTED" and getattr(state, "explanation", None):
        parts.append(f"\n\n{state.explanation}")

    return "\n\n".join(parts)

