"""Overview page — system architecture, KPIs, and project introduction."""
from __future__ import annotations


def render() -> None:
    import streamlit as st
    from sqlalchemy import text

    from coe.dashboard.data import (
        active_schedule,
        jobs_overview,
        machines_overview,
        materials_overview,
        workers_overview,
        recovery_runs,
    )
    from coe.dashboard.theme import (
        ACCENT_AMBER,
        ACCENT_BLUE,
        ACCENT_CYAN,
        ACCENT_EMERALD,
        ACCENT_ROSE,
        glass_card,
        kpi_card,
    )
    from coe.db.session import session_scope

    instance_name: str | None = st.session_state.get("instance")
    if not instance_name:
        st.warning("Select an instance in the sidebar.")
        st.stop()

    # ---- fetch data ----
    with session_scope() as session:
        row = session.execute(
            text("SELECT id FROM instances WHERE name = :n"), {"n": instance_name}
        ).mappings().first()
        if row is None:
            st.error(f"Instance **{instance_name}** not found.")
            st.stop()
        iid: int = row["id"]
        sched = active_schedule(session, iid)
        machines = machines_overview(session, iid)
        workers = workers_overview(session, iid)
        materials = materials_overview(session, iid)
        jobs = jobs_overview(session, iid)
        runs = recovery_runs(session, iid)

    # ---- hero ----
    st.markdown("""
    <div style="text-align: center; padding: 2rem 0 1.2rem 0; animation: slideUp 0.6s ease;">
        <h1 style="font-size: 2.6rem !important; margin-bottom: 0.4rem; letter-spacing: -0.01em;">
            Autonomous Factory Recovery System
        </h1>
        <p style="color: #94a3b8; font-size: 1.05rem; max-width: 740px; margin: 0 auto;
           line-height: 1.6;">
           Event-driven Flexible Job Shop Scheduling (FJSP) Recovery Middleware.<br>
           LLM multi-agent collective handles disruption semantics — deterministic CP-SAT optimizer owns mathematical constraints.
        </p>
    </div>
    """, unsafe_allow_html=True)

    # ---- KPI row ----
    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        st.markdown(kpi_card(str(len(machines)), "Machines", ACCENT_BLUE), unsafe_allow_html=True)
    with c2:
        st.markdown(kpi_card(str(len(workers)), "Workers", ACCENT_CYAN), unsafe_allow_html=True)
    with c3:
        st.markdown(kpi_card(str(len(jobs)), "Jobs", ACCENT_EMERALD), unsafe_allow_html=True)
    with c4:
        total_ops = sum(j.get("ops", 0) if isinstance(j, dict) else j.ops for j in jobs)
        st.markdown(kpi_card(str(total_ops), "Operations", ACCENT_AMBER), unsafe_allow_html=True)
    with c5:
        st.markdown(kpi_card(str(len(materials)), "Materials", ACCENT_ROSE), unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- schedule status ----
    col_left, col_right = st.columns([3, 2])

    with col_left:
        st.markdown("## Current Schedule Status")
        if sched:
            ver = sched["version"]
            s_status = ver.get("solver_status", "—")
            s_makespan = ver.get("makespan", "—")
            s_tard = ver.get("total_tardiness", "—")
            s_ver = ver.get("version_number", "—")

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Version", f"v{s_ver}")
            m2.metric("Solver Status", s_status)
            m3.metric("Makespan", f"{s_makespan} min")
            m4.metric("Total Tardiness", s_tard)

            n_entries = len(sched.get("entries", []))
            st.caption(f"Schedule active: **{n_entries}** scheduled operations synchronized across **{len(machines)}** machines.")
        else:
            st.info("No active schedule yet. Run baseline solve via CLI or UI.")

    with col_right:
        st.markdown("## Recovery Operations")
        committed = sum(1 for r in runs if r.get("status") == "COMMITTED")
        other = len(runs) - committed
        st.markdown(kpi_card(str(len(runs)), "Total Recovery Cycles", ACCENT_BLUE), unsafe_allow_html=True)
        if runs:
            rc1, rc2 = st.columns(2)
            rc1.metric("Committed", committed)
            rc2.metric("Other / Failed", other)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- architecture diagram ----
    st.markdown("## Autonomous Recovery Pipeline Flow")
    st.markdown("""
    <div class="glass-card">
        <div style="text-align: center; padding: 0.8rem;">
            <div style="color: #94a3b8; font-size: 0.75rem; text-transform: uppercase;
                 letter-spacing: 0.12em; margin-bottom: 1rem; font-weight: 600;">
                 LangGraph Multi-Agent Architecture
            </div>
            <div class="arch-flow">
                <div class="arch-node" style="border-color: rgba(99,102,241,0.4);">
                    <strong>NARRATIVE</strong><br><small style="color:#94a3b8;">Disruption Event</small>
                </div>
                <span class="arch-arrow">→</span>
                <div class="arch-node" style="border-color: rgba(34,211,238,0.4);">
                    <strong>TRANSLATE</strong><br><small style="color:#94a3b8;">Schema Extraction</small>
                </div>
                <span class="arch-arrow">→</span>
                <div class="arch-node" style="border-color: rgba(16,185,129,0.4);">
                    <strong>INVESTIGATE</strong><br><small style="color:#94a3b8;">4 Specialist Agents</small>
                </div>
                <span class="arch-arrow">→</span>
                <div class="arch-node" style="border-color: rgba(245,158,11,0.4);">
                    <strong>STRATEGY</strong><br><small style="color:#94a3b8;">Heuristic Proposal</small>
                </div>
                <span class="arch-arrow">→</span>
                <div class="arch-node" style="border-color: rgba(139,92,246,0.4);">
                    <strong>CP-SAT SOLVE</strong><br><small style="color:#94a3b8;">OR-Tools Optimizer</small>
                </div>
                <span class="arch-arrow">→</span>
                <div class="arch-node" style="border-color: rgba(236,72,153,0.4);">
                    <strong>GATE & COMMIT</strong><br><small style="color:#94a3b8;">Constraint Invariants</small>
                </div>
                <span class="arch-arrow">→</span>
                <div class="arch-node" style="border-color: rgba(99,102,241,0.4);">
                    <strong>EXPLAIN</strong><br><small style="color:#94a3b8;">Audit Rationale</small>
                </div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- tech stack ----
    st.markdown("## Technical Architecture")
    t1, t2, t3, t4, t5 = st.columns(5)
    with t1:
        st.markdown(glass_card("""
            <div style="text-align:center;">
                <div style="font-weight:700; color:#e2e8f0; margin-bottom:0.4rem; font-size:1rem;">Agentic Core</div>
                <div style="color:#94a3b8; font-size:0.82rem; line-height:1.5;">
                    LangGraph StateGraph<br>
                    Gemini / GPT-4<br>
                    Investigation Collective
                </div>
            </div>
        """), unsafe_allow_html=True)
    with t2:
        st.markdown(glass_card("""
            <div style="text-align:center;">
                <div style="font-weight:700; color:#e2e8f0; margin-bottom:0.4rem; font-size:1rem;">Deterministic Solver</div>
                <div style="color:#94a3b8; font-size:0.82rem; line-height:1.5;">
                    Google OR-Tools CP-SAT<br>
                    Constraint Programming<br>
                    Two-phase Warm Start
                </div>
            </div>
        """), unsafe_allow_html=True)
    with t3:
        st.markdown(glass_card("""
            <div style="text-align:center;">
                <div style="font-weight:700; color:#e2e8f0; margin-bottom:0.4rem; font-size:1rem;">TimescaleDB</div>
                <div style="color:#94a3b8; font-size:0.82rem; line-height:1.5;">
                    PostgreSQL Backbone<br>
                    Hypertable Partitioning<br>
                    Versioned Schedules
                </div>
            </div>
        """), unsafe_allow_html=True)
    with t4:
        st.markdown(glass_card("""
            <div style="text-align:center;">
                <div style="font-weight:700; color:#e2e8f0; margin-bottom:0.4rem; font-size:1rem;">Telemetry Backbone</div>
                <div style="color:#94a3b8; font-size:0.82rem; line-height:1.5;">
                    Mosquitto MQTT<br>
                    Real-time Disruption Events<br>
                    Idempotent Ingestion
                </div>
            </div>
        """), unsafe_allow_html=True)
    with t5:
        st.markdown(glass_card("""
            <div style="text-align:center;">
                <div style="font-weight:700; color:#e2e8f0; margin-bottom:0.4rem; font-size:1rem;">Quantum Shadow</div>
                <div style="color:#94a3b8; font-size:0.82rem; line-height:1.5;">
                    QAOA QUBO Formulation<br>
                    Statevector Simulation<br>
                    Research Benchmark
                </div>
            </div>
        """), unsafe_allow_html=True)

    # ---- resource health ----
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown("## Resource Availability")

    machines_ok = sum(
        1 for m in machines
        if (m.get("status") if isinstance(m, dict) else m.status) in ("ACTIVE", "OPERATIONAL")
    )
    machines_down = len(machines) - machines_ok
    workers_avail = sum(
        1 for w in workers
        if (w.get("status") if isinstance(w, dict) else w.status) == "AVAILABLE"
        and (w.get("absent_since") if isinstance(w, dict) else w.absent_since) is None
    )
    workers_absent = len(workers) - workers_avail

    import plotly.graph_objects as go
    from coe.dashboard.theme import apply_plotly_theme

    fig_machines = go.Figure(data=[go.Pie(
        labels=["Operational", "Down"],
        values=[machines_ok, machines_down],
        hole=0.65,
        marker=dict(colors=["#10b981", "#f43f5e"]),
        textinfo="value",
        textfont=dict(size=15, color="white"),
    )])
    fig_machines.update_layout(
        title=dict(text="Machine Availability", font=dict(size=15)),
        showlegend=True,
        legend=dict(font=dict(color="#94a3b8")),
        height=260,
    )
    apply_plotly_theme(fig_machines)

    fig_workers = go.Figure(data=[go.Pie(
        labels=["Available", "Absent"],
        values=[workers_avail, workers_absent],
        hole=0.65,
        marker=dict(colors=["#22d3ee", "#f59e0b"]),
        textinfo="value",
        textfont=dict(size=15, color="white"),
    )])
    fig_workers.update_layout(
        title=dict(text="Worker Availability", font=dict(size=15)),
        showlegend=True,
        legend=dict(font=dict(color="#94a3b8")),
        height=260,
    )
    apply_plotly_theme(fig_workers)

    ch1, ch2 = st.columns(2)
    with ch1:
        st.plotly_chart(fig_machines, width='stretch')
    with ch2:
        st.plotly_chart(fig_workers, width='stretch')

    # ---- workflow guide ----
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown("## System Workflow")
    st.markdown("""
    <div class="glass-card">
        <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 1rem; text-align: center;">
            <div>
                <div style="font-weight: 700; color: #22d3ee; margin-bottom: 0.3rem;">1. Baseline Schedule</div>
                <div style="color: #94a3b8; font-size: 0.82rem;">
                    Inspect initial CP-SAT optimal schedule and Gantt timeline
                </div>
            </div>
            <div>
                <div style="font-weight: 700; color: #f59e0b; margin-bottom: 0.3rem;">2. Inject Disruption</div>
                <div style="color: #94a3b8; font-size: 0.82rem;">
                    Trigger machine breakdown, worker absence, or stock delay
                </div>
            </div>
            <div>
                <div style="font-weight: 700; color: #6366f1; margin-bottom: 0.3rem;">3. AI Recovery</div>
                <div style="color: #94a3b8; font-size: 0.82rem;">
                    Multi-agent collective coordinates rescheduling strategy
                </div>
            </div>
            <div>
                <div style="font-weight: 700; color: #10b981; margin-bottom: 0.3rem;">4. Compare & Commit</div>
                <div style="color: #94a3b8; font-size: 0.82rem;">
                    Validate solver invariants, delta metrics, and diff animation
                </div>
            </div>
            <div>
                <div style="font-weight: 700; color: #a855f7; margin-bottom: 0.3rem;">5. Quantum Benchmark</div>
                <div style="color: #94a3b8; font-size: 0.82rem;">
                    Examine QAOA approximation ratio on micro-instances
                </div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)
