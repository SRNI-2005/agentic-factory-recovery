"""Disruption Simulator page — create disruptions with animated visual feedback.

Enhanced with SVG resource icons, job assignment display, and live Gantt chart
preview showing the before/after impact of disruptions.
"""
from __future__ import annotations


def _machine_icon_html(name: str, status: str) -> str:
    """SVG-based machine icon card with animated status indicator."""
    is_down = status in ("FAILED", "DOWN")
    border = "rgba(244, 63, 94, 0.6)" if is_down else "rgba(16, 185, 129, 0.3)"
    bg = "rgba(244, 63, 94, 0.08)" if is_down else "rgba(16, 185, 129, 0.06)"
    glow = "animation: pulse 2s infinite;" if is_down else ""
    status_color = "#f43f5e" if is_down else "#10b981"
    status_dot = "●" if is_down else "●"

    return f"""
    <div style="background: {bg}; border: 1px solid {border};
         border-radius: 14px; padding: 1rem; text-align: center;
         transition: all 0.3s ease; cursor: default; {glow}
         min-height: 120px; display: flex; flex-direction: column;
         align-items: center; justify-content: center; gap: 0.4rem;">
        <svg width="36" height="36" viewBox="0 0 24 24" fill="none"
             stroke="{status_color}" stroke-width="1.8"
             stroke-linecap="round" stroke-linejoin="round">
            <rect x="2" y="6" width="20" height="12" rx="2"/>
            <path d="M6 6V4"/>
            <path d="M18 6V4"/>
            <circle cx="12" cy="12" r="2"/>
            <path d="M6 18v2"/>
            <path d="M18 18v2"/>
        </svg>
        <div style="font-weight: 700; font-size: 1rem; color: #e2e8f0;
             margin-top: 0.2rem;">{name}</div>
        <div style="font-size: 0.75rem; color: {status_color};
             font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em;">
            {status_dot} {status}
        </div>
    </div>
    """


def _worker_icon_html(name: str, role: str, status: str,
                      assigned_jobs: list[str] | None = None) -> str:
    """SVG-based worker icon card with role and assigned jobs."""
    is_absent = status in ("UNAVAILABLE", "ABSENT")
    border = "rgba(245, 158, 11, 0.6)" if is_absent else "rgba(34, 211, 238, 0.3)"
    bg = "rgba(245, 158, 11, 0.08)" if is_absent else "rgba(34, 211, 238, 0.06)"
    glow = "animation: pulse 2s infinite;" if is_absent else ""
    status_color = "#f59e0b" if is_absent else "#22d3ee"
    status_dot = "●" if is_absent else "●"

    jobs_html = ""
    if assigned_jobs:
        job_chips = " ".join(
            f'<span style="background: rgba(99,102,241,0.2); border: 1px solid rgba(99,102,241,0.3);'
            f' border-radius: 8px; padding: 1px 6px; font-size: 0.65rem; color: #a5b4fc;'
            f' font-weight: 500;">{j}</span>'
            for j in assigned_jobs[:4]  # cap at 4 chips
        )
        if len(assigned_jobs) > 4:
            job_chips += f' <span style="font-size: 0.65rem; color: #64748b;">+{len(assigned_jobs)-4}</span>'
        jobs_html = f'<div style="margin-top: 0.3rem; display: flex; flex-wrap: wrap; gap: 3px; justify-content: center;">{job_chips}</div>'

    return f"""
    <div style="background: {bg}; border: 1px solid {border};
         border-radius: 14px; padding: 1rem; text-align: center;
         transition: all 0.3s ease; cursor: default; {glow}
         min-height: 130px; display: flex; flex-direction: column;
         align-items: center; justify-content: center; gap: 0.3rem;">
        <svg width="34" height="34" viewBox="0 0 24 24" fill="none"
             stroke="{status_color}" stroke-width="1.8"
             stroke-linecap="round" stroke-linejoin="round">
            <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/>
            <circle cx="12" cy="7" r="4"/>
            <path d="M2 3h3l1 2"/>
        </svg>
        <div style="font-weight: 700; font-size: 1rem; color: #e2e8f0;">{name}</div>
        <div style="font-size: 0.72rem; color: #94a3b8;">{role}</div>
        <div style="font-size: 0.72rem; color: {status_color};
             font-weight: 600; text-transform: uppercase;">
            {status_dot} {status}
        </div>
        {jobs_html}
    </div>
    """


def _fetch_active_entries(instance_name: str) -> list[dict]:
    """Return the active schedule entry dicts for *instance_name*, or []."""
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
        ), {"iid": row["id"]}).mappings().all()
        return [dict(e) for e in entries]


def _build_gantt(entries: list[dict], t: int, highlight_resource: str | None = None,
                 highlight_kind: str | None = None, color_by: str = "job"):
    """Build a Gantt chart figure highlighting the affected resource.

    color_by="job" keeps the existing per-job colours. color_by="worker"
    colours bars per worker so reassignment is visible (absent worker gets
    a distinct red; every bar is labelled "JOB [WORKER]").
    """
    import plotly.graph_objects as go

    if not entries:
        return None

    palette = ["#6366f1", "#22d3ee", "#10b981", "#f59e0b", "#f43f5e",
               "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#a78bfa",
               "#1f77b4", "#ff7f0e", "#2ca02c", "#9467bd", "#8c564b"]
    if color_by == "worker":
        keys_sorted = sorted({e.get("worker_name") or "unassigned"
                              for e in entries})
        legend_title = "Workers"
    else:
        keys_sorted = sorted({e["job_name"] for e in entries})
        legend_title = "Jobs"
    color_of = {k: palette[i % len(palette)] for i, k in enumerate(keys_sorted)}
    if color_by == "worker" and highlight_resource in color_of:
        color_of[highlight_resource] = "#f43f5e"

    jobs_sorted = sorted({e["job_name"] for e in entries})

    lanes: dict[str, list[dict]] = {}
    for e in entries:
        lanes.setdefault(e["machine_name"], []).append(e)

    fig = go.Figure()
    for lane_name in sorted(lanes):
        lane_entries = lanes[lane_name]
        starts = [int(e["start_time"]) for e in lane_entries]
        ends = [int(e["end_time"]) for e in lane_entries]
        spans = [max(en - s, 1) for s, en in zip(starts, ends)]
        colors = []
        opacities = []
        line_colors = []
        line_widths = []

        for e in lane_entries:
            key = (e.get("worker_name") or "unassigned") if color_by == "worker" \
                else e["job_name"]
            color = color_of.get(key, "#4B70F5")
            s, en = int(e["start_time"]), int(e["end_time"])

            # Dim completed entries
            if en <= t:
                opacities.append(0.3)
            elif s <= t < en:
                opacities.append(1.0)
            else:
                opacities.append(0.85)

            # Highlight the disrupted resource
            is_affected = False
            if highlight_resource:
                if highlight_kind == "machine" and e["machine_name"] == highlight_resource:
                    is_affected = True
                elif highlight_kind == "worker" and e.get("worker_name") == highlight_resource:
                    is_affected = True

            if is_affected and en > t:
                # Affected ops: red border + strikethrough effect
                line_colors.append("#f43f5e")
                line_widths.append(3)
                colors.append(color)
            elif s <= t < en:
                line_colors.append("#FFB000")
                line_widths.append(3)
                colors.append(color)
            else:
                line_colors.append("rgba(0,0,0,0)")
                line_widths.append(0)
                colors.append(color)

        text_labels = [
            f"{e.get('job_name', '?')} [{e.get('worker_name') or '—'}]"
            for e in lane_entries
        ]

        fig.add_trace(go.Bar(
            x=spans,
            y=[lane_name] * len(lane_entries),
            base=starts,
            orientation="h",
            marker=dict(color=colors, opacity=opacities,
                        line=dict(color=line_colors, width=line_widths)),
            text=text_labels,
            textposition="inside",
            textfont=dict(size=9, color="white"),
            insidetextanchor="middle",
            hovertemplate=(
                "%{customdata}<extra>M %{y}</extra>"),
            showlegend=False,
        ))
        # Set custom data
        fig.data[-1].customdata = [
            f"{e['job_name']}/op{e.get('sequence_number', '?')} · "
            f"Start {int(e['start_time'])} End {int(e['end_time'])} · "
            f"Worker {e.get('worker_name') or '—'}"
            for e in lane_entries]

    # Add legend traces
    for key in keys_sorted:
        fig.add_trace(go.Bar(
            x=[0], y=[sorted(lanes.keys())[0]],
            base=[0], orientation="h",
            marker=dict(color=color_of[key]),
            showlegend=True, name=key,
            hoverinfo="skip", width=0,
        ))

    all_ends = [int(e["end_time"]) for e in entries]
    horizon = max(all_ends + [1])

    fig.update_layout(
        height=max(len(lanes) * 40 + 100, 220),
        margin=dict(l=50, r=180, t=30, b=30),
        xaxis=dict(title=None, range=[0, max(int(horizon), t + 5)], showgrid=True,
                   gridcolor="rgba(99,130,255,0.08)",
                   zerolinecolor="rgba(99,130,255,0.12)"),
        yaxis=dict(autorange="reversed", title=None,
                   gridcolor="rgba(99,130,255,0.08)"),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(17, 22, 56, 0.4)",
        font=dict(color="#e2e8f0", family="Inter, sans-serif"),
        legend=dict(
            title=dict(text=legend_title, font=dict(size=11, color="#94a3b8")),
            orientation="v",
            yanchor="top", y=1, xanchor="left", x=1.02,
            font=dict(size=9, color="#e2e8f0"),
            bgcolor="rgba(17, 22, 56, 0.6)",
            bordercolor="rgba(99, 130, 255, 0.18)",
            borderwidth=1,
        ),
        barmode="overlay",
    )
    fig.add_vline(x=t, line_width=2, line_color="#FFB000", opacity=0.9)
    return fig


def render() -> None:
    import streamlit as st
    from sqlalchemy import text

    from coe.dashboard.actions import (
        machine_down_action,
        machine_restore_action,
        material_shortage_action,
        worker_absent_action,
        worker_return_action,
    )
    from coe.dashboard.data import (
        machines_overview,
        materials_overview,
        workers_overview,
    )
    from coe.dashboard.theme import (
        ACCENT_AMBER,
        ACCENT_BLUE,
        ACCENT_CYAN,
        ACCENT_EMERALD,
        ACCENT_ROSE,
        glass_card,
        resource_card_html,
        status_badge,
    )
    from coe.db.session import session_scope

    instance_name: str | None = st.session_state.get("instance")
    if not instance_name:
        st.warning("Select an instance in the sidebar.")
        st.stop()

    with session_scope() as session:
        row = session.execute(
            text("SELECT id FROM instances WHERE name = :n"), {"n": instance_name}
        ).mappings().first()
        if row is None:
            st.error(f"Instance **{instance_name}** not found.")
            st.stop()
        iid: int = row["id"]
        machines = machines_overview(session, iid)
        workers = workers_overview(session, iid)
        materials = materials_overview(session, iid)

    st.markdown("# Disruption Simulator")
    st.caption("Create real-time disruptions and visualise schedule impact")

    _v = lambda obj, k: obj.get(k) if isinstance(obj, dict) else getattr(obj, k)

    # ---- Baseline Gantt chart at top ----
    entries = _fetch_active_entries(instance_name)
    if entries:
        st.markdown("## Current Schedule")
        all_ends = [int(e["end_time"]) for e in entries]
        makespan = max(all_ends) if all_ends else 0
        fig_baseline = _build_gantt(entries, makespan)
        if fig_baseline:
            st.plotly_chart(fig_baseline, width='stretch', key="disrupt_baseline_gantt")

    # ---- disruption type selector ----
    st.markdown("<br>", unsafe_allow_html=True)

    tab_machine, tab_worker, tab_material = st.tabs([
        "Machine Failure", "Worker Absence", "Material Shortage",
    ])

    # Build worker→jobs mapping from active entries
    worker_jobs: dict[str, list[str]] = {}
    for e in entries:
        wn = e.get("worker_name")
        if wn:
            worker_jobs.setdefault(wn, []).append(e.get("job_name", "?"))
    # De-duplicate
    for wn in worker_jobs:
        worker_jobs[wn] = sorted(set(worker_jobs[wn]))

    # ==================== MACHINE ====================
    with tab_machine:
        st.markdown("## 🔧 Machine Failure Simulation")
        st.markdown("""
        <div class="glass-card" style="margin-bottom: 1.5rem;">
            <div style="color: #94a3b8; font-size: 0.9rem; line-height: 1.7;">
                <strong style="color: #f43f5e;">Machine failure</strong> is the most common
                disruption in manufacturing. When a machine fails, all operations assigned to it
                must be rescheduled to other capable machines. The CP-SAT solver re-optimizes
                the entire schedule considering the reduced machine capacity.
            </div>
        </div>
        """, unsafe_allow_html=True)

        # Current machine status — SVG icon cards
        st.markdown("### Current Machine Status")
        n_machines = len(machines)
        cols_per_row = min(n_machines, 6)
        cols = st.columns(cols_per_row)
        for idx, m in enumerate(machines):
            name = _v(m, "name")
            status = _v(m, "status")
            with cols[idx % cols_per_row]:
                st.markdown(_machine_icon_html(name, status), unsafe_allow_html=True)

        st.markdown("<br>", unsafe_allow_html=True)

        # Action panel
        st.markdown("### Actions")
        ac1, ac2 = st.columns(2)

        with ac1:
            st.markdown(glass_card("""
                <div style="text-align: center; margin-bottom: 0.5rem;">
                    
                    <span style="font-weight: 600; color: #f43f5e; margin-left: 0.5rem;">
                        Trigger Machine Failure
                    </span>
                </div>
            """), unsafe_allow_html=True)
            machine_names = [_v(m, "name") for m in machines]
            sel_machine = st.selectbox(
                "Select Machine", machine_names, key="disrupt_machine_sel",
            )
            at_time = st.number_input(
                "Failure time (minutes from start)",
                min_value=0, value=0, step=10,
                key="disrupt_machine_at",
                help="0 = current time",
            )
            if st.button("Mark Machine Down", key="disrupt_machine_btn", type="primary"):
                at = at_time if at_time > 0 else None
                ok, err = machine_down_action(instance_name, sel_machine, at=at)
                if ok:
                    st.success(f"{ok}")
                    # balloons omitted for professional presentation
                    st.rerun()
                else:
                    st.error(f"{err}")

        with ac2:
            st.markdown(glass_card("""
                <div style="text-align: center; margin-bottom: 0.5rem;">
                    
                    <span style="font-weight: 600; color: #10b981; margin-left: 0.5rem;">
                        Restore Machine
                    </span>
                </div>
            """), unsafe_allow_html=True)
            sel_restore = st.selectbox(
                "Select Machine to Restore", machine_names, key="restore_machine_sel",
            )
            if st.button("Restore Machine", key="restore_machine_btn"):
                ok, err = machine_restore_action(instance_name, sel_restore)
                if ok:
                    st.success(f"{ok}")
                    st.rerun()
                else:
                    st.error(f"{err}")

        # Impact Preview — show Gantt with the selected machine highlighted
        if entries and sel_machine:
            st.markdown("<br>", unsafe_allow_html=True)
            st.markdown("### Impact Preview")
            st.caption(f"Operations on **{sel_machine}** highlighted in red — these would need rescheduling")
            affected_count = sum(1 for e in entries
                                 if e["machine_name"] == sel_machine
                                 and int(e["end_time"]) > (at_time if at_time > 0 else 0))
            st.info(f"**{affected_count}** operations would be affected by this disruption")
            fig_impact = _build_gantt(entries, at_time if at_time > 0 else 0,
                                      highlight_resource=sel_machine,
                                      highlight_kind="machine")
            if fig_impact:
                st.plotly_chart(fig_impact, width='stretch',
                                key="disrupt_machine_impact_gantt")

    # ==================== WORKER ====================
    with tab_worker:
        st.markdown("## 👷 Worker Absence Simulation")
        st.markdown("""
        <div class="glass-card" style="margin-bottom: 1.5rem;">
            <div style="color: #94a3b8; font-size: 0.9rem; line-height: 1.7;">
                <strong style="color: #f59e0b;">Worker absence</strong> disrupts operations
                that require specific worker skills. The system must find alternative workers
                with compatible qualifications, or defer operations until the worker returns.
                This tests the worker-flexibility layer of the FJSP model.
            </div>
        </div>
        """, unsafe_allow_html=True)

        # Current worker status — SVG icon cards with job assignments
        st.markdown("### Current Worker Status")
        n_workers = len(workers)
        cols_per_row = min(n_workers, 4)
        cols = st.columns(cols_per_row)
        for idx, w in enumerate(workers):
            name = _v(w, "name")
            role = _v(w, "role") or "General"
            absent_since = _v(w, "absent_since")
            status = "UNAVAILABLE" if absent_since is not None else "AVAILABLE"
            assigned = worker_jobs.get(name, [])
            with cols[idx % cols_per_row]:
                st.markdown(
                    _worker_icon_html(name, role, status, assigned),
                    unsafe_allow_html=True)

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("### Actions")
        wc1, wc2 = st.columns(2)

        with wc1:
            st.markdown(glass_card("""
                <div style="text-align: center; margin-bottom: 0.5rem;">
                    
                    <span style="font-weight: 600; color: #f59e0b; margin-left: 0.5rem;">
                        Mark Worker Absent
                    </span>
                </div>
            """), unsafe_allow_html=True)
            worker_names = [_v(w, "name") for w in workers]
            sel_worker = st.selectbox(
                "Select Worker", worker_names, key="disrupt_worker_sel",
            )
            if st.button("Mark Worker Absent", key="disrupt_worker_btn", type="primary"):
                ok, err = worker_absent_action(instance_name, sel_worker)
                if ok:
                    st.success(f"{ok}")
                    st.caption("Published via MQTT — the card flips to "
                               "🟡 UNAVAILABLE once `mqtt listen` ingests it. "
                               "Use **Re-plan** below for an immediate "
                               "direct-ingest re-schedule (no listener needed).")
                    # balloons omitted for professional presentation
                    st.rerun()
                else:
                    st.error(f"{err}")

        with wc2:
            st.markdown(glass_card("""
                <div style="text-align: center; margin-bottom: 0.5rem;">
                    
                    <span style="font-weight: 600; color: #10b981; margin-left: 0.5rem;">
                        Return Worker
                    </span>
                </div>
            """), unsafe_allow_html=True)
            sel_return = st.selectbox(
                "Select Worker to Return", worker_names, key="return_worker_sel",
            )
            if st.button("Mark Worker Returned", key="return_worker_btn"):
                ok, err = worker_return_action(instance_name, sel_return)
                if ok:
                    st.success(f"{ok}")
                    st.rerun()
                else:
                    st.error(f"{err}")

        # Impact Preview — show Gantt with the selected worker highlighted
        if entries and sel_worker:
            st.markdown("<br>", unsafe_allow_html=True)
            st.markdown("### Impact Preview (before re-plan)")
            st.caption(f"Operations assigned to **{sel_worker}** highlighted in red — "
                       f"stale committed schedule, not yet re-planned")
            affected_count = sum(1 for e in entries
                                 if e.get("worker_name") == sel_worker
                                 and int(e["end_time"]) > 0)
            st.info(f"**{affected_count}** operations currently assigned to {sel_worker}")
            fig_impact = _build_gantt(entries, 0,
                                      highlight_resource=sel_worker,
                                      highlight_kind="worker",
                                      color_by="worker")
            if fig_impact:
                st.plotly_chart(fig_impact, width='stretch',
                                key="disrupt_worker_impact_gantt")

            st.markdown("<br>", unsafe_allow_html=True)
            st.markdown(f"### Re-planned Schedule (without {sel_worker})")
            st.caption("Deterministic re-plan: ingests the absence directly "
                       "(works even when `mqtt listen` is not running) then "
                       "runs the recovery solver so future ops avoid the "
                       "absent worker. No LLM key needed.")
            if st.button(f"Re-plan without {sel_worker}",
                         key="disrupt_worker_replan_btn", type="primary"):
                from coe.dashboard.actions import replan_without_worker_action

                before = list(entries)
                with st.spinner(f"Re-planning without {sel_worker} "
                                "(CP-SAT solve, may take a minute)…"):
                    ok, err = replan_without_worker_action(
                        instance_name, sel_worker, at=0)
                if err:
                    st.error(f"{err}")
                    if "mqtt" in err.lower() or "broker" in err.lower():
                        st.warning("Broker unreachable. Start it, or rely on "
                                   "the Re-plan button (direct ingest).")
                else:
                    st.success(f"{ok}")
                    after = _fetch_active_entries(instance_name)
                    leftover = [e for e in after
                                if e.get("worker_name") == sel_worker
                                and int(e["end_time"]) > 0]
                    if leftover:
                        st.warning(f"{len(leftover)} future ops still on "
                                   f"{sel_worker} (no eligible substitute or "
                                   f"already frozen) — highlighted in red below.")
                    else:
                        st.success(f"Zero future operations on {sel_worker}.")
                    # Reassignment summary: same job/op moved off the worker.
                    before_key = {(e.get("job_name"), e.get("sequence_number")):
                                  e.get("worker_name") for e in before}
                    moved = []
                    for e in after:
                        k = (e.get("job_name"), e.get("sequence_number"))
                        old_w = before_key.get(k)
                        new_w = e.get("worker_name")
                        if old_w == sel_worker and new_w != sel_worker:
                            moved.append({
                                "job": e.get("job_name"),
                                "op": e.get("sequence_number"),
                                "machine": e.get("machine_name"),
                                "from": old_w,
                                "to": new_w or "—",
                                "window": f"[{int(e['start_time'])},"
                                          f"{int(e['end_time'])})",
                            })
                    if moved:
                        st.markdown(f"**{len(moved)} operations reassigned:**")
                        st.dataframe(moved, width='stretch',
                                     hide_index=True)
                    fig_after = _build_gantt(
                        after, 0, highlight_resource=sel_worker,
                        highlight_kind="worker", color_by="worker")
                    if fig_after:
                        st.plotly_chart(fig_after, width='stretch',
                                        key="disrupt_worker_replanned_gantt")

    # ==================== MATERIAL ====================
    with tab_material:
        st.markdown("## Material Shortage Simulation")
        st.markdown("""
        <div class="glass-card" style="margin-bottom: 1.5rem;">
            <div style="color: #94a3b8; font-size: 0.9rem; line-height: 1.7;">
                <strong style="color: #6366f1;">Material shortage</strong> forces the system
                to defer or reschedule operations that depend on unavailable raw materials.
                The solver uses a time-phased material reservoir to determine which operations
                can proceed with available stock and which must wait for scheduled receipts.
            </div>
        </div>
        """, unsafe_allow_html=True)

        if not materials:
            st.info("No materials configured for this instance.")
        else:
            # Current material status
            st.markdown("### Current Material Inventory")
            cols = st.columns(3)
            for idx, m in enumerate(materials):
                sku = _v(m, "sku")
                stock = _v(m, "initial_stock")
                reorder = _v(m, "reorder_point")
                receipts = _v(m, "receipts")
                n_receipts = len(receipts) if receipts else 0
                status = "OPERATIONAL" if stock > 0 else "FAILED"
                details = [
                    f"Stock: {stock}",
                    f"Reorder: {reorder if reorder is not None else '—'}",
                    f"Receipts: {n_receipts}",
                ]
                with cols[idx % 3]:
                    st.markdown(resource_card_html(f"{sku}", status, details),
                                unsafe_allow_html=True)

            st.markdown("<br>", unsafe_allow_html=True)
            st.markdown("### Report Material Shortage")

            st.markdown(glass_card("""
                <div style="text-align: center; margin-bottom: 0.5rem;">
                    
                    <span style="font-weight: 600; color: #6366f1; margin-left: 0.5rem;">
                        Report Material Shortage
                    </span>
                </div>
            """), unsafe_allow_html=True)

            sku_list = [_v(m, "sku") for m in materials]
            sel_sku = st.selectbox("Select Material", sku_list, key="disrupt_mat_sel")
            if st.button("Report Shortage", key="disrupt_mat_btn", type="primary"):
                ok, err = material_shortage_action(instance_name, sel_sku)
                if ok:
                    st.success(f"{ok}")
                    # balloons omitted for professional presentation
                else:
                    st.error(f"{err}")

    # ---- Impact summary ----
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown("## Disruption Reference Matrix")
    st.markdown("""
    <div class="glass-card">
        <table style="width: 100%; border-collapse: collapse; color: #e2e8f0;">
            <thead>
                <tr style="border-bottom: 1px solid rgba(99,130,255,0.2);">
                    <th style="padding: 0.8rem; text-align: left; color: #94a3b8;">Type</th>
                    <th style="padding: 0.8rem; text-align: left; color: #94a3b8;">Impact</th>
                    <th style="padding: 0.8rem; text-align: left; color: #94a3b8;">Recovery Strategy</th>
                    <th style="padding: 0.8rem; text-align: left; color: #94a3b8;">MQTT Topic</th>
                </tr>
            </thead>
            <tbody>
                <tr style="border-bottom: 1px solid rgba(99,130,255,0.08);">
                    <td style="padding: 0.8rem;">Machine Failure</td>
                    <td style="padding: 0.8rem;">Ops must move to alternative machines</td>
                    <td style="padding: 0.8rem;">RESCHEDULE / DEFER</td>
                    <td style="padding: 0.8rem;"><code>factory/+/machines/+/events</code></td>
                </tr>
                <tr style="border-bottom: 1px solid rgba(99,130,255,0.08);">
                    <td style="padding: 0.8rem;">Worker Absence</td>
                    <td style="padding: 0.8rem;">Qualified ops need reassignment</td>
                    <td style="padding: 0.8rem;">SUBSTITUTE / DEFER</td>
                    <td style="padding: 0.8rem;"><code>factory/+/workers/+/events</code></td>
                </tr>
                <tr>
                    <td style="padding: 0.8rem;">Material Shortage</td>
                    <td style="padding: 0.8rem;">Dependent ops must defer to receipts</td>
                    <td style="padding: 0.8rem;">DEFER / SUSPEND_JOB</td>
                    <td style="padding: 0.8rem;"><code>factory/+/materials/+/events</code></td>
                </tr>
            </tbody>
        </table>
    </div>
    """, unsafe_allow_html=True)

