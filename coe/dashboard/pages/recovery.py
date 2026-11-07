"""Recovery Pipeline page — live LLM agent visualization with node-by-node progress.

Enhanced with:
- SVG animated pipeline visualization
- Before/After schedule comparison with delta metrics
- Factory floor disruption alerts
- Professional AI decision feed
"""
from __future__ import annotations


def render() -> None:
    import streamlit as st

    from coe.agents.llm_client import LLMConfigError, require_llm_config
    from coe.config import get_settings
    from coe.dashboard.components import (
        disruption_alert_html,
        pipeline_step_svg,
        schedule_comparison_header,
    )
    from coe.dashboard.theme import glass_card, pipeline_node_html

    instance_name: str | None = st.session_state.get("instance")
    if not instance_name:
        st.warning("Select an instance in the sidebar.")
        st.stop()

    st.markdown("# AI Recovery Pipeline")
    st.caption("Watch the LLM agents analyze disruptions and the CP-SAT solver reschedule in real-time")

    # ---- LLM preflight ----
    try:
        require_llm_config(get_settings())
    except LLMConfigError as exc:
        st.markdown(f"""
        <div class="glass-card" style="border-color: rgba(245,158,11,0.4);">
            <div style="display: flex; align-items: center; gap: 1rem;">
                
                <div>
                    <div style="font-weight: 600; color: #f59e0b; font-size: 1.1rem;">
                        LLM Configuration Required
                    </div>
                    <div style="color: #94a3b8; margin-top: 0.3rem;">
                        {exc}<br>
                        Set <code>GROQ_API_KEY</code>, <code>GOOGLE_API_KEY</code>, or <code>OPENAI_API_KEY</code> in your
                        <code>.env</code> to enable the recovery pipeline.
                    </div>
                </div>
            </div>
        </div>
        """, unsafe_allow_html=True)
        st.stop()

    # ---- pipeline architecture visual ----
    st.markdown("## Pipeline Architecture")
    _render_pipeline_diagram()

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Show current resource status ----
    _render_resource_status(instance_name)

    # ---- chat history ----
    if "cockpit_messages" not in st.session_state:
        st.session_state["cockpit_messages"] = []

    _render_history(st.session_state["cockpit_messages"])

    # ---- user input ----
    st.markdown("## Disruption Narrative")
    prompt = st.chat_input("e.g., Machine M3 has broken down and needs repair…")
    if not prompt:
        # Show helpful examples
        if not st.session_state["cockpit_messages"]:
            _render_examples()
        return

    st.session_state["cockpit_messages"].append({"role": "user", "content": prompt})
    _render_user_bubble(prompt)

    with st.chat_message("assistant"):
        _run_recovery(instance_name, prompt)


def _render_pipeline_diagram() -> None:
    import streamlit as st
    from coe.dashboard.components import pipeline_step_svg

    steps = [
        {"name": "Translate", "icon": "🔄", "status": "pending"},
        {"name": "Ingest", "icon": "📥", "status": "pending"},
        {"name": "Machine", "icon": "🔧", "status": "pending"},
        {"name": "Production", "icon": "📊", "status": "pending"},
        {"name": "Inventory", "icon": "📦", "status": "pending"},
        {"name": "Worker", "icon": "👷", "status": "pending"},
        {"name": "Strategy", "icon": "📋", "status": "pending"},
        {"name": "Compile", "icon": "⚙️", "status": "pending"},
        {"name": "Solve", "icon": "🧮", "status": "pending"},
        {"name": "Gate", "icon": "🚪", "status": "pending"},
        {"name": "Commit", "icon": "💾", "status": "pending"},
        {"name": "Verify", "icon": "✅", "status": "pending"},
        {"name": "Explain", "icon": "📝", "status": "pending"},
    ]
    svg = pipeline_step_svg(steps, width=1100)
    st.markdown(f"""
    <div class="glass-card" style="overflow-x: auto;">
        <div style="color: #94a3b8; font-size: 0.75rem; text-transform: uppercase;
             letter-spacing: 0.1em; margin-bottom: 0.8rem; text-align: center;">
            LangGraph Recovery Pipeline — 13 Nodes
        </div>
        {svg}
    </div>""", unsafe_allow_html=True)


def _render_resource_status(instance_name: str) -> None:
    """Show current machine/worker status with disruption alerts."""
    import streamlit as st
    from sqlalchemy import text
    from coe.dashboard.data import machines_overview, workers_overview
    from coe.dashboard.components import disruption_alert_html, machine_svg, worker_svg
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
        st.markdown("## Active Disruptions Detected")
        for m in failed:
            name = m.get("name") if isinstance(m, dict) else m.name
            status = m.get("status") if isinstance(m, dict) else m.status
            st.markdown(
                disruption_alert_html(
                    f"Machine {name} Disrupted",
                    f"Machine <strong>{name}</strong> is currently {status}. "
                    "The AI recovery pipeline will reroute affected operations "
                    "to available machines and recompute the optimal schedule.",
                    severity="HIGH",
                    resource_type="MACHINE",
                    resource_name=name,
                ),
                unsafe_allow_html=True,
            )
        for w in absent:
            name = w.get("name") if isinstance(w, dict) else w.name
            since = w.get("absent_since") if isinstance(w, dict) else w.absent_since
            since_text = f" since minute {since}" if since is not None else ""
            st.markdown(
                disruption_alert_html(
                    f"Worker {name} Unavailable",
                    f"Worker <strong>{name}</strong> is absent{since_text}. "
                    "The AI will reassign tasks to available workers and "
                    "optimize the production schedule.",
                    severity="MEDIUM",
                    resource_type="WORKER",
                    resource_name=name,
                ),
                unsafe_allow_html=True,
            )

        # Mini machine/worker grid
        with st.expander("📊 Resource Overview", expanded=False):
            cols = st.columns(min(len(machines), 6))
            for i, m in enumerate(machines[:6]):
                name = m.get("name") if isinstance(m, dict) else m.name
                status = m.get("status") if isinstance(m, dict) else m.status
                svg_st = "FAILED" if status == "FAILED" else "ACTIVE"
                with cols[i % len(cols)]:
                    st.markdown(machine_svg(name, svg_st, width=120, height=80),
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


def _render_examples() -> None:
    import streamlit as st

    st.markdown("""
    <div class="glass-card">
        <div style="color: #94a3b8; font-size: 0.9rem; margin-bottom: 0.8rem;">
            <strong style="color: #e2e8f0;">Example Disruption Narratives:</strong>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 0.8rem;">
            <div style="background: rgba(99,102,241,0.08); border: 1px solid rgba(99,102,241,0.2);
                 border-radius: 10px; padding: 0.8rem;">
                <div style="color: #6366f1; font-weight: 600; font-size: 0.85rem;">
                    Machine Failure
                </div>
                <div style="color: #94a3b8; font-size: 0.82rem; margin-top: 0.3rem;">
                    "Machine M3 has experienced a critical failure and is offline"
                </div>
            </div>
            <div style="background: rgba(245,158,11,0.08); border: 1px solid rgba(245,158,11,0.2);
                 border-radius: 10px; padding: 0.8rem;">
                <div style="color: #f59e0b; font-weight: 600; font-size: 0.85rem;">
                    Worker Absence
                </div>
                <div style="color: #94a3b8; font-size: 0.82rem; margin-top: 0.3rem;">
                    "Worker W2 called in sick and won't be available today"
                </div>
            </div>
            <div style="background: rgba(16,185,129,0.08); border: 1px solid rgba(16,185,129,0.2);
                 border-radius: 10px; padding: 0.8rem;">
                <div style="color: #10b981; font-weight: 600; font-size: 0.85rem;">
                    Material Shortage
                </div>
                <div style="color: #94a3b8; font-size: 0.82rem; margin-top: 0.3rem;">
                    "We've run out of MAT-001 and the next delivery is delayed"
                </div>
            </div>
            <div style="background: rgba(244,63,94,0.08); border: 1px solid rgba(244,63,94,0.2);
                 border-radius: 10px; padding: 0.8rem;">
                <div style="color: #f43f5e; font-weight: 600; font-size: 0.85rem;">
                    Combined Disruption
                </div>
                <div style="color: #94a3b8; font-size: 0.82rem; margin-top: 0.3rem;">
                    "M1 is down and worker W5 is absent since minute 120"
                </div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)


_NODE_LABELS: dict[str, tuple[str, str]] = {
    "entry": ("[ENTRY]", "Initializing recovery pipeline"),
    "translate": ("[TRANSLATE]", "LLM translating disruption narrative"),
    "ingest": ("[INGEST]", "Ingesting telemetry data into DB"),
    "machine_agent": ("[MACHINE]", "Machine Agent — investigating machine status"),
    "production_agent": ("[PRODUCTION]", "Production Agent — analyzing production constraints"),
    "inventory_agent": ("[INVENTORY]", "Inventory Agent — checking materials & stock"),
    "worker_agent": ("[WORKER]", "Worker Agent — assessing worker availability"),
    "strategy": ("[STRATEGY]", "LLM formulating recovery strategy"),
    "manager_compile": ("[COMPILE]", "Manager compiling strategy for solver"),
    "solve_node": ("[SOLVE]", "CP-SAT solving schedule (~2 min on factory scale)"),
    "gate_node": ("[GATE]", "Quality gate — validating solution"),
    "commit_node": ("[COMMIT]", "Committing recovery schedule to DB"),
    "verify_node": ("[VERIFY]", "Verifying schedule integrity"),
    "explain_node": ("[EXPLAIN]", "LLM generating explanation"),
    "quantum_shadow": ("[QUANTUM]", "Quantum shadow computing QAOA benchmark"),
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
    from coe.dashboard.components import pipeline_step_svg, schedule_comparison_header
    from coe.dashboard.theme import pipeline_node_html

    # Capture before-state
    before_entries = _fetch_active_entries(instance_name)
    before_metrics = _compute_schedule_metrics(before_entries)
    reference_clock = _derive_reference_clock(instance_name)

    # Show what disruption was detected
    st.markdown(f"""
    <div style="background: rgba(99,102,241,0.08); border: 1px solid rgba(99,102,241,0.2);
         border-radius: 10px; padding: 0.8rem 1.2rem; margin-bottom: 1rem;">
        <div style="color: #6366f1; font-weight: 600; font-size: 0.85rem;">
            Disruption Narrative Received
        </div>
        <div style="color: #cbd5e1; font-size: 0.9rem; margin-top: 0.3rem; font-style: italic;">
            "{narrative}"
        </div>
    </div>""", unsafe_allow_html=True)

    with st.status("Executing recovery pipeline...", expanded=True) as status:
        completed_nodes: list[str] = []
        feed_area = st.empty()
        progress_bar = st.progress(0)
        detail_area = st.empty()

        result = None
        total_nodes = len(_NODE_LABELS)

        for chunk in execute_recovery_streaming(
            instance_name, trigger="CLI", narrative=narrative,
            reference_clock=reference_clock,
        ):
            if "node" in chunk:
                node = chunk["node"]
                completed_nodes.append(node)
                icon, label = _NODE_LABELS.get(node, ("⚡", node))

                # Build SVG pipeline
                steps = []
                for n_name, (n_icon, n_label) in _NODE_LABELS.items():
                    if n_name in completed_nodes and n_name != node:
                        s = "completed"
                    elif n_name == node:
                        s = "active"
                    else:
                        s = "pending"
                    steps.append({"name": n_label.split("—")[0].split("(")[0].strip()[:12],
                                  "icon": n_icon, "status": s})

                svg = pipeline_step_svg(steps, width=1100)
                feed_area.markdown(svg, unsafe_allow_html=True)

                # Detail text
                detail_area.markdown(f"""
                <div style="background: rgba(99,102,241,0.06); border-left: 3px solid #6366f1;
                     padding: 0.6rem 1rem; border-radius: 0 8px 8px 0; margin: 0.3rem 0;">
                    <span style="color: #6366f1; font-weight: 600;">{icon} {label}</span>
                </div>""", unsafe_allow_html=True)

                progress = min(len(completed_nodes) / total_nodes, 1.0)
                progress_bar.progress(progress)
            else:
                result = chunk

        progress_bar.progress(1.0)

    if result is None:
        st.error("Recovery pipeline returned no result.")
        return

    status.update(
        label=f"Recovery finished — **{result['status']}**",
        state="complete",
    )

    final = result["state"]

    # ---- Before/After Comparison ----
    if result["status"] == "COMMITTED":
        after_entries = _fetch_active_entries(instance_name)
        after_metrics = _compute_schedule_metrics(after_entries)

        st.markdown("## Schedule Impact Analysis")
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
    from coe.dashboard.theme import status_badge

    # Status header
    if status == "COMMITTED":
        badge_color = "rgba(16,185,129,0.15)"
        text_color = "#10b981"
        icon = "[OK]"
    elif status in ("SOLVE_INFEASIBLE", "GATE_FAILED"):
        badge_color = "rgba(244,63,94,0.15)"
        text_color = "#f43f5e"
        icon = "[FAIL]"
    else:
        badge_color = "rgba(245,158,11,0.15)"
        text_color = "#f59e0b"
        icon = "[WARN]"

    st.markdown(f"""
    <div style="background: {badge_color}; border: 1px solid {text_color}30;
         border-radius: 12px; padding: 1rem 1.5rem; margin: 1rem 0;">
        <div style="font-weight: 700; color: {text_color}; font-size: 1.2rem;">
            {icon} Recovery Outcome: {status}
        </div>
    </div>
    """, unsafe_allow_html=True)

    solution = getattr(state, "solution", None) if not isinstance(state, str) else None
    if solution:
        cols = st.columns(4)
        cols[0].metric("Makespan", solution.get("makespan", "—"))
        cols[1].metric("Total Tardiness", solution.get("total_tardiness", "—"))
        cols[2].metric("Solver Status", solution.get("status", "—"))
        cols[3].metric("Duration", f"{solution.get('solve_duration_seconds', '—')}s")

    if status == "UNKNOWN":
        st.info(
            "UNKNOWN means the solver was budget-starved (time limit hit "
            "before proving feasibility). It does **not** mean a material-conflict."
        )

    if status == "COMMITTED":
        _render_explanation(state)


def _render_explanation(state) -> None:
    import streamlit as st
    from sqlalchemy.orm import Session

    from coe.db.models.recovery import ScheduleExplanation
    from coe.db.models.schedule import ScheduleVersion
    from coe.db.session import make_engine

    vid = getattr(state, "committed_version_id", None)
    if vid is None:
        return

    with Session(make_engine()) as session:
        version = session.get(ScheduleVersion, vid)
        if version is None:
            return
        explanation = (
            session.query(ScheduleExplanation)
            .filter(ScheduleExplanation.version_id == version.id)
            .first()
        )
        if explanation is not None:
            st.markdown("## Recovery Explanation & Root Cause")
            st.markdown(f"""
            <div class="glass-card" style="border-color: rgba(99,102,241,0.2);">
                <div style="display: flex; align-items: flex-start; gap: 1rem;">
                    
                    <div style="color: #e2e8f0; line-height: 1.8; font-size: 0.95rem;">
                        {explanation.rationale}
                    </div>
                </div>
            </div>
            """, unsafe_allow_html=True)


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
        instance_id: int = row["id"]
        entries = session.execute(text(
            "SELECT se.*, m.name AS machine_name, j.name AS job_name, "
            "       o.sequence_number, w.name AS worker_name "
            "FROM active_schedule asev "
            "JOIN schedule_entries se ON se.id = asev.id "
            "JOIN machines m ON m.id = se.machine_id "
            "JOIN operations o ON o.id = se.operation_id "
            "JOIN jobs j ON j.id = o.job_id "
            "LEFT JOIN workers w ON w.id = se.worker_id "
            "WHERE se.instance_id = :iid "
            "ORDER BY m.name ASC, se.start_time ASC, j.name ASC, "
            "         o.sequence_number ASC"
        ), {"iid": instance_id}).mappings().all()
        return [dict(e) for e in entries]


def _compute_schedule_metrics(entries: list[dict]) -> dict | None:
    """Compute metrics from active schedule version row (real tardiness/makespan)."""
    if not entries:
        return None
    instance_id = entries[0].get("instance_id")
    if instance_id is not None:
        try:
            from sqlalchemy import text as _t
            from sqlalchemy.orm import Session as _S
            from coe.db.session import make_engine as _eng
            with _S(_eng()) as _s:
                _v = _s.execute(_t(
                    "SELECT sv.makespan, sv.total_tardiness, sv.solver_status "
                    "FROM schedule_versions sv "
                    "WHERE sv.instance_id = :iid AND sv.rolled_back = false "
                    "ORDER BY sv.version_number DESC LIMIT 1"
                ), {"iid": instance_id}).mappings().first()
                if _v:
                    return {
                        "makespan": _v["makespan"],
                        "total_tardiness": _v["total_tardiness"],
                        "solver_status": _v["solver_status"],
                        "n_entries": len(entries),
                    }
        except Exception:
            pass
    makespan = max(int(e.get("end_time", 0)) for e in entries)
    return {"makespan": makespan, "total_tardiness": None,
            "solver_status": "ACTIVE", "n_entries": len(entries)}


def _render_diff_animation(instance_name: str, before_entries: list[dict]) -> None:
    import streamlit as st

    from coe.dashboard.diff import schedule_frames
    from coe.dashboard.theme import apply_plotly_theme

    after_entries = _fetch_active_entries(instance_name)
    frames = schedule_frames(before_entries, after_entries)
    if not frames:
        return

    st.markdown("## Schedule Transition Animation")
    st.markdown("""
    <div class="glass-card" style="margin-bottom: 1rem;">
        <div style="color: #94a3b8; font-size: 0.85rem;">
            The animation below shows how the schedule changed after recovery.
            <strong style="color: #f43f5e;">Faded bars</strong> = removed operations.
            <strong style="color: #10b981;">Solid bars</strong> = new assignments.
            Use the slider to step through each change.
        </div>
    </div>
    """, unsafe_allow_html=True)

    for frame in frames:
        apply_plotly_theme(frame)

    st.plotly_chart(frames[-1], width='stretch')
    if len(frames) > 1:
        idx = st.slider("Recovery move", 1, len(frames), len(frames))
        st.plotly_chart(frames[idx - 1], width='stretch')


def _outcome_text(status: str, state) -> str:
    parts = [f"Recovery outcome: **{status}**"]

    solution = getattr(state, "solution", None) if not isinstance(state, str) else None
    if solution:
        parts.append(
            f"Makespan {solution.get('makespan', '—')} · "
            f"Tardiness {solution.get('total_tardiness', '—')} · "
            f"Solver {solution.get('status', '—')}"
        )

    if status == "UNKNOWN":
        parts.append("UNKNOWN = solver budget-exhausted (not a material conflict).")

    explanation = getattr(state, "explanation", None) if not isinstance(state, str) else None
    if status == "COMMITTED" and explanation:
        parts.append(f"\n\n{explanation}")

    return "\n\n".join(parts)

