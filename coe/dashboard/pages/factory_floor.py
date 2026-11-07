"""Factory Floor — animated SVG visualization of machines, workers, and schedule."""
from __future__ import annotations


def render() -> None:
    import streamlit as st
    from sqlalchemy import text

    from coe.dashboard.components import (
        disruption_alert_html,
        machine_svg,
        schedule_comparison_header,
        worker_svg,
    )
    from coe.dashboard.data import (
        active_schedule,
        machines_overview,
        recovery_runs,
        workers_overview,
    )
    from coe.dashboard.theme import (
        ACCENT_AMBER,
        ACCENT_BLUE,
        ACCENT_CYAN,
        ACCENT_EMERALD,
        ACCENT_ROSE,
        apply_plotly_theme,
        glass_card,
        kpi_card,
    )
    from coe.db.session import session_scope

    instance_name = st.session_state.get("instance")
    if not instance_name:
        st.warning("Select an instance in the sidebar.")
        st.stop()

    st.markdown("# 🏭 Factory Floor")
    st.caption("Live visualization of machines, workers, and production status")

    with session_scope() as session:
        row = session.execute(
            text("SELECT id FROM instances WHERE name = :n"),
            {"n": instance_name},
        ).mappings().first()
        if row is None:
            st.error(f"Instance **{instance_name}** not found.")
            st.stop()
        iid = row["id"]

        machines = machines_overview(session, iid)
        workers = workers_overview(session, iid)
        sched = active_schedule(session, iid)
        runs = recovery_runs(session, iid)

    # ---- Disruption alerts (if any resources down) ----
    failed_machines = [
        m for m in machines
        if (m.get("status") if isinstance(m, dict) else m.status) in ("FAILED", "MAINTENANCE")
    ]
    absent_workers = [
        w for w in workers
        if (w.get("status") if isinstance(w, dict) else w.status) == "UNAVAILABLE"
        or (w.get("absent_since") if isinstance(w, dict) else w.absent_since) is not None
    ]

    if failed_machines or absent_workers:
        st.markdown("## ⚡ Active Disruptions")
        for m in failed_machines:
            name = m.get("name") if isinstance(m, dict) else m.name
            status = m.get("status") if isinstance(m, dict) else m.status
            st.markdown(
                disruption_alert_html(
                    f"Machine {name} Disruption",
                    f"Machine {name} is currently <strong>{status}</strong>. "
                    "Operations assigned to this machine need rescheduling.",
                    severity="HIGH",
                    resource_type="MACHINE",
                    resource_name=name,
                ),
                unsafe_allow_html=True,
            )
        for w in absent_workers:
            name = w.get("name") if isinstance(w, dict) else w.name
            since = w.get("absent_since") if isinstance(w, dict) else w.absent_since
            since_text = f" since minute {since}" if since is not None else ""
            st.markdown(
                disruption_alert_html(
                    f"Worker {name} Unavailable",
                    f"Worker {name} is absent{since_text}. "
                    "Operations requiring this worker need reassignment.",
                    severity="MEDIUM",
                    resource_type="WORKER",
                    resource_name=name,
                ),
                unsafe_allow_html=True,
            )
        st.markdown("<br>", unsafe_allow_html=True)

    # ---- KPI strip ----
    k1, k2, k3, k4 = st.columns(4)
    machines_ok = sum(
        1 for m in machines
        if (m.get("status") if isinstance(m, dict) else m.status) in ("ACTIVE", "OPERATIONAL")
    )
    with k1:
        st.markdown(kpi_card(
            f"{machines_ok}/{len(machines)}", "Machines Online", ACCENT_EMERALD
        ), unsafe_allow_html=True)
    with k2:
        workers_avail = len(workers) - len(absent_workers)
        st.markdown(kpi_card(
            f"{workers_avail}/{len(workers)}", "Workers Available", ACCENT_CYAN
        ), unsafe_allow_html=True)
    with k3:
        if sched:
            ver = sched["version"]
            st.markdown(kpi_card(
                str(ver.get("makespan", "—")), "Makespan (min)", ACCENT_BLUE
            ), unsafe_allow_html=True)
        else:
            st.markdown(kpi_card("—", "Makespan", ACCENT_BLUE),
                        unsafe_allow_html=True)
    with k4:
        committed = sum(1 for r in runs if r.get("status") == "COMMITTED")
        st.markdown(kpi_card(
            str(committed), "Recoveries", ACCENT_AMBER
        ), unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Machine Floor Grid ----
    st.markdown("## 🔧 Machine Status")
    st.markdown("""
    <div class="glass-card" style="margin-bottom: 0.5rem;">
        <div style="color: #94a3b8; font-size: 0.8rem; margin-bottom: 0.8rem;">
            Each card shows a machine's real-time status. 
            <span style="color: #10b981;">●</span> Running
            <span style="color: #f43f5e; margin-left: 0.5rem;">●</span> Failed
            <span style="color: #f59e0b; margin-left: 0.5rem;">●</span> Maintenance
        </div>
    </div>""", unsafe_allow_html=True)

    # Build active operation map from schedule
    active_ops: dict[str, tuple[str, str | None]] = {}
    if sched and sched.get("entries"):
        entries = sched["entries"]
        if isinstance(entries, dict):
            entries = list(entries.values())
        for e in entries:
            if isinstance(e, dict):
                m_name = e.get("machine_name") or str(e.get("machine_id", ""))
                op_label = f"{e.get('job_name', '?')}/op{e.get('sequence_number', '?')}"
                w_name = e.get("worker_name")
            else:
                m_name = getattr(e, "machine_name", str(getattr(e, "machine_id", "")))
                op_label = f"op{getattr(e, 'operation_id', '?')}"
                w_name = getattr(e, "worker_name", None)
            if m_name not in active_ops:
                active_ops[m_name] = (op_label, w_name)

    # Render machines in a grid
    cols_per_row = 4
    machine_items = list(machines)
    for row_start in range(0, len(machine_items), cols_per_row):
        cols = st.columns(cols_per_row)
        for i, col in enumerate(cols):
            idx = row_start + i
            if idx >= len(machine_items):
                break
            m = machine_items[idx]
            name = m.get("name") if isinstance(m, dict) else m.name
            status = m.get("status") if isinstance(m, dict) else m.status
            if status == "FAILED":
                svg_status = "FAILED"
            elif status in ("MAINTENANCE",):
                svg_status = "MAINTENANCE"
            else:
                svg_status = "ACTIVE"
            op, worker = active_ops.get(name, (None, None))
            svg = machine_svg(name, svg_status, width=160, height=110,
                              active_op=op, worker=worker)
            with col:
                st.markdown(svg, unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Worker Grid ----
    st.markdown("## 👷 Worker Status")
    cols_per_row_w = 6
    for row_start in range(0, len(workers), cols_per_row_w):
        cols = st.columns(cols_per_row_w)
        for i, col in enumerate(cols):
            idx = row_start + i
            if idx >= len(workers):
                break
            w = workers[idx]
            name = w.get("name") if isinstance(w, dict) else w.name
            absent = w.get("absent_since") if isinstance(w, dict) else w.absent_since
            status = w.get("status") if isinstance(w, dict) else w.status
            w_status = "ABSENT" if (absent or status == "UNAVAILABLE") else "AVAILABLE"
            svg = worker_svg(name, w_status, width=100, height=85)
            with col:
                st.markdown(svg, unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Live Gantt ----
    st.markdown("## 📊 Production Timeline")
    if sched and sched.get("entries"):
        from coe.dashboard.gantt import build_board_figure

        entries = sched["entries"]
        if isinstance(entries, dict):
            entries = list(entries.values())

        # Flatten entries to list of dicts
        flat_entries = []
        for e in entries:
            if isinstance(e, dict):
                flat_entries.append(e)
            else:
                flat_entries.append({
                    "machine_name": getattr(e, "machine_name", "?"),
                    "job_name": getattr(e, "job_name", "?"),
                    "worker_name": getattr(e, "worker_name", None),
                    "start_time": getattr(e, "start_time", 0),
                    "end_time": getattr(e, "end_time", 0),
                    "sequence_number": getattr(e, "sequence_number", 0),
                    "id": getattr(e, "id", 0),
                })

        if flat_entries:
            # Color palette for jobs
            job_names = sorted({e.get("job_name", "?") for e in flat_entries})
            palette_colors = [
                "#6366f1", "#22d3ee", "#10b981", "#f59e0b", "#f43f5e",
                "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#a78bfa",
                "#06b6d4", "#84cc16", "#e879f9", "#fb923c", "#38bdf8",
            ]
            jobs_palette = {
                name: palette_colors[i % len(palette_colors)]
                for i, name in enumerate(job_names)
            }

            # Use current time or max time
            max_t = max(int(e.get("end_time", 0)) for e in flat_entries)
            t = st.slider("⏱ Timeline position (minutes)", 0, max_t, max_t,
                          key="floor_timeline")

            fig = build_board_figure(flat_entries, t, jobs_palette)
            if fig:
                apply_plotly_theme(fig)
                fig.update_layout(height=max(len(machines) * 45 + 100, 300))
                st.plotly_chart(fig, width='stretch')
    else:
        st.info("No active schedule. Run a baseline solve first.")

    # ---- Recovery History Summary ----
    if runs:
        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("## 🔄 Recent Recovery Actions")
        for run in runs[:5]:
            status = run.get("status", "—")
            trigger = run.get("trigger", "—")
            icon = "✅" if status == "COMMITTED" else "❌"
            status_color = "#10b981" if status == "COMMITTED" else "#f43f5e"
            st.markdown(f"""
            <div style="background: rgba(17,22,56,0.5); border: 1px solid rgba(99,130,255,0.12);
                 border-radius: 10px; padding: 0.8rem 1.2rem; margin: 0.4rem 0;
                 display: flex; align-items: center; gap: 0.8rem;">
                <span style="font-size: 1.2rem;">{icon}</span>
                <div style="flex: 1;">
                    <span style="color: {status_color}; font-weight: 600;">{status}</span>
                    <span style="color: #64748b; margin-left: 0.5rem;">via {trigger}</span>
                </div>
            </div>""", unsafe_allow_html=True)

