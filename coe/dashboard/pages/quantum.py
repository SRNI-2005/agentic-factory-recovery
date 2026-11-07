"""Quantum Benchmark page — Phase 4/5 quantum vs classical comparison."""
from __future__ import annotations


def render() -> None:
    import json
    from pathlib import Path

    import streamlit as st

    from coe.dashboard.components import quantum_circuit_svg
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

    st.markdown("# ⚛️ Quantum Benchmark")
    st.caption(
        "QAOA vs CP-SAT comparison on the micro-instance — "
        "research benchmark, not production scheduling"
    )

    # ---- Load quantum benchmark report ----
    report_path = Path("quantum_benchmark.json")
    report = None
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text())
        except Exception:
            pass

    if report is None:
        st.markdown("""
        <div class="glass-card" style="text-align: center; padding: 3rem;">
            <div style="font-size: 3rem; margin-bottom: 1rem;">⚛️</div>
            <div style="font-size: 1.3rem; font-weight: 600; color: #e2e8f0;
                 margin-bottom: 0.5rem;">
                Quantum Benchmark Not Yet Generated
            </div>
            <div style="color: #94a3b8; margin-bottom: 1.5rem; max-width: 500px;
                 margin-left: auto; margin-right: auto;">
                Run the quantum pipeline to generate the benchmark report
                comparing QAOA against CP-SAT on a micro-instance.
            </div>
            <div style="background: rgba(99,102,241,0.1); border: 1px solid rgba(99,102,241,0.2);
                 border-radius: 10px; padding: 1rem; display: inline-block; text-align: left;">
                <code style="color: #22d3ee; font-size: 0.85rem;">
                uv run python -m coe.cli quantum extract --instance factory_demo_01<br>
                uv run python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json
                </code>
            </div>
        </div>
        """, unsafe_allow_html=True)

        # Show architecture anyway
        _render_architecture()
        return

    # ---- Instance Identity ----
    identity = report.get("instance_identity", {})
    st.markdown("## 📋 Instance Identity")
    i1, i2, i3, i4 = st.columns(4)
    with i1:
        st.markdown(kpi_card(
            str(identity.get("variable_count", "—")), "QUBO Variables", ACCENT_BLUE
        ), unsafe_allow_html=True)
    with i2:
        st.markdown(kpi_card(
            str(identity.get("horizon", "—")), "Horizon T", ACCENT_CYAN
        ), unsafe_allow_html=True)
    with i3:
        cpsat = report.get("cpsat_ground_truth", {})
        st.markdown(kpi_card(
            str(cpsat.get("makespan", "—")), "CP-SAT Makespan", ACCENT_EMERALD
        ), unsafe_allow_html=True)
    with i4:
        st.markdown(kpi_card(
            cpsat.get("status", "—"), "CP-SAT Status", ACCENT_AMBER
        ), unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- QAOA Circuit Diagram ----
    st.markdown("## 🔬 QAOA Circuit Architecture")
    n_qubits = identity.get("variable_count", 4)
    max_p = max((r.get("p", 1) for r in report.get("depth_rows", [])), default=1)

    circuit_svg = quantum_circuit_svg(
        p=min(max_p, 3), n_qubits=min(n_qubits, 8), width=800
    )
    st.markdown(f"""
    <div class="glass-card" style="overflow-x: auto;">
        <div style="color: #94a3b8; font-size: 0.8rem; margin-bottom: 0.8rem;
             text-transform: uppercase; letter-spacing: 0.1em;">
            QAOA Ansatz — {n_qubits} qubits × {max_p} layers
        </div>
        {circuit_svg}
        <div style="margin-top: 0.8rem; display: flex; gap: 1.5rem; flex-wrap: wrap;">
            <span style="color: #6366f1; font-size: 0.8rem;">■ Hadamard</span>
            <span style="color: #22d3ee; font-size: 0.8rem;">■ Cost Unitary (γ)</span>
            <span style="color: #8b5cf6; font-size: 0.8rem;">■ Mixer (β)</span>
            <span style="color: #f59e0b; font-size: 0.8rem;">■ Measurement</span>
        </div>
    </div>
    """, unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Calibration Results ----
    cal = report.get("calibration", {})
    st.markdown("## ⚖️ Penalty Calibration")
    c1, c2, c3 = st.columns(3)
    with c1:
        p_sum = cal.get("selected_p_sum")
        st.metric("Selected p_sum", f"{p_sum:.2f}" if isinstance(p_sum, (int, float)) else "—")
    with c2:
        p_pair = cal.get("selected_p_pair")
        st.metric("Selected p_pair", f"{p_pair:.2f}" if isinstance(p_pair, (int, float)) else "—")
    with c3:
        sep = cal.get("separation_evidence", {})
        st.metric("Separation", "✓" if sep.get("separated") else "✗")

    # Calibration grid heatmap
    grid = cal.get("grid", [])
    if grid:
        import plotly.graph_objects as go

        mult_sums = sorted(set(c["mult_sum"] for c in grid))
        mult_pairs = sorted(set(c["mult_pair"] for c in grid))

        z_data = []
        text_data = []
        for ms in mult_sums:
            row = []
            text_row = []
            for mp in mult_pairs:
                cell = next((c for c in grid
                             if c["mult_sum"] == ms and c["mult_pair"] == mp), None)
                if cell:
                    row.append(1 if cell.get("separated") and cell.get("ground_feasible") else 0)
                    text_row.append(
                        f"p_sum={cell['p_sum']:.1f}<br>p_pair={cell['p_pair']:.1f}<br>"
                        f"Feasible: {'✓' if cell['ground_feasible'] else '✗'}<br>"
                        f"Separated: {'✓' if cell['separated'] else '✗'}"
                    )
                else:
                    row.append(0)
                    text_row.append("")
            z_data.append(row)
            text_data.append(text_row)

        fig = go.Figure(data=go.Heatmap(
            z=z_data,
            x=[f"×{m}" for m in mult_pairs],
            y=[f"×{m}" for m in mult_sums],
            text=text_data,
            hovertemplate="%{text}<extra></extra>",
            colorscale=[[0, "rgba(244,63,94,0.3)"], [1, "rgba(16,185,129,0.5)"]],
            showscale=False,
        ))
        fig.update_layout(
            title="Penalty Sweep Grid (green = feasible + separated)",
            xaxis_title="p_pair multiplier",
            yaxis_title="p_sum multiplier",
            height=300,
        )
        apply_plotly_theme(fig)
        st.plotly_chart(fig, width='stretch')

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Depth Sweep Results ----
    depth_rows = report.get("depth_rows", [])
    if depth_rows:
        st.markdown("## 📊 QAOA Depth Sweep Results")

        import plotly.graph_objects as go

        # Feasible rate by depth
        fig_feas = go.Figure()
        fig_feas.add_trace(go.Bar(
            x=[f"p={r['p']}" for r in depth_rows],
            y=[r.get("feasible_rate", 0) for r in depth_rows],
            marker_color=[ACCENT_EMERALD if r.get("feasible_rate", 0) > 0 else ACCENT_ROSE
                          for r in depth_rows],
            text=[f"{r.get('feasible_rate', 0):.1%}" for r in depth_rows],
            textposition="auto",
        ))
        fig_feas.update_layout(
            title="Feasible Solution Rate by QAOA Depth",
            yaxis_title="Feasible Rate",
            height=300,
            yaxis=dict(range=[0, 1.1]),
        )
        apply_plotly_theme(fig_feas)

        # Timing comparison
        fig_time = go.Figure()
        fig_time.add_trace(go.Bar(
            name="Build", x=[f"p={r['p']}" for r in depth_rows],
            y=[r.get("build_seconds", 0) for r in depth_rows],
            marker_color=ACCENT_BLUE,
        ))
        fig_time.add_trace(go.Bar(
            name="Optimize", x=[f"p={r['p']}" for r in depth_rows],
            y=[r.get("optimize_seconds", 0) for r in depth_rows],
            marker_color=ACCENT_CYAN,
        ))
        fig_time.add_trace(go.Bar(
            name="Sample", x=[f"p={r['p']}" for r in depth_rows],
            y=[r.get("sample_seconds", 0) for r in depth_rows],
            marker_color=ACCENT_EMERALD,
        ))
        # Add CP-SAT reference line
        cpsat_time = cpsat.get("solve_seconds", 0)
        if cpsat_time:
            fig_time.add_hline(
                y=cpsat_time, line_dash="dash", line_color=ACCENT_ROSE,
                annotation_text=f"CP-SAT: {cpsat_time:.3f}s",
            )
        fig_time.update_layout(
            title="Execution Time Breakdown",
            yaxis_title="Seconds",
            barmode="stack",
            height=300,
        )
        apply_plotly_theme(fig_time)

        tc1, tc2 = st.columns(2)
        with tc1:
            st.plotly_chart(fig_feas, width='stretch')
        with tc2:
            st.plotly_chart(fig_time, width='stretch')

        # Gap analysis
        fig_gap = go.Figure()
        gaps_mk = [r.get("cp_sat_gap_makespan") for r in depth_rows]
        gaps_td = [r.get("cp_sat_gap_tardiness") for r in depth_rows]
        labels = [f"p={r['p']}" for r in depth_rows]

        fig_gap.add_trace(go.Scatter(
            x=labels, y=[g if g is not None else 0 for g in gaps_mk],
            mode="lines+markers", name="Makespan Gap",
            line=dict(color=ACCENT_BLUE, width=3),
            marker=dict(size=10),
        ))
        fig_gap.add_trace(go.Scatter(
            x=labels, y=[g if g is not None else 0 for g in gaps_td],
            mode="lines+markers", name="Tardiness Gap",
            line=dict(color=ACCENT_AMBER, width=3),
            marker=dict(size=10),
        ))
        fig_gap.add_hline(y=0, line_dash="dash", line_color="#334155")
        fig_gap.update_layout(
            title="Optimality Gap vs CP-SAT (lower = better)",
            yaxis_title="Gap (ratio)",
            height=300,
        )
        apply_plotly_theme(fig_gap)
        st.plotly_chart(fig_gap, width='stretch')

        # Detailed results table
        st.markdown("### 📋 Detailed Results")
        import pandas as pd
        df = pd.DataFrame(depth_rows)
        display_cols = [
            "p", "qubits", "optimizer_status", "feasible_rate",
            "decoded_makespan", "decoded_tardiness",
            "cp_sat_gap_makespan", "cp_sat_gap_tardiness",
            "optimize_seconds",
        ]
        avail_cols = [c for c in display_cols if c in df.columns]
        st.dataframe(df[avail_cols], width='stretch')

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Solver Comparison Summary ----
    st.markdown("## ⚔️ CP-SAT vs QAOA Summary")
    cpsat = report.get("cpsat_ground_truth", {})
    best_qaoa = None
    for r in depth_rows:
        if r.get("decoded_makespan") is not None:
            if best_qaoa is None or r["decoded_makespan"] < best_qaoa["decoded_makespan"]:
                best_qaoa = r

    st.markdown(f"""
    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem;">
        <div class="glass-card" style="border-color: rgba(16,185,129,0.3);">
            <div style="text-align: center;">
                <div style="font-size: 2rem; margin-bottom: 0.5rem;">⚙️</div>
                <div style="font-weight: 700; color: #10b981; font-size: 1.2rem;">CP-SAT (Classical)</div>
                <div style="margin-top: 1rem; display: grid; grid-template-columns: 1fr 1fr; gap: 0.8rem;">
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Makespan</div>
                        <div style="color: #e2e8f0; font-size: 1.6rem; font-weight: 700;">
                            {cpsat.get('makespan', '—')}
                        </div>
                    </div>
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Tardiness</div>
                        <div style="color: #e2e8f0; font-size: 1.6rem; font-weight: 700;">
                            {cpsat.get('tardiness', '—')}
                        </div>
                    </div>
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Status</div>
                        <div style="color: #10b981; font-size: 1rem; font-weight: 600;">
                            {cpsat.get('status', '—')}
                        </div>
                    </div>
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Time</div>
                        <div style="color: #e2e8f0; font-size: 1rem; font-weight: 600;">
                            {cpsat.get('solve_seconds', '—')}s
                        </div>
                    </div>
                </div>
            </div>
        </div>
        <div class="glass-card" style="border-color: rgba(99,102,241,0.3);">
            <div style="text-align: center;">
                <div style="font-size: 2rem; margin-bottom: 0.5rem;">⚛️</div>
                <div style="font-weight: 700; color: #6366f1; font-size: 1.2rem;">QAOA (Quantum)</div>
                <div style="margin-top: 1rem; display: grid; grid-template-columns: 1fr 1fr; gap: 0.8rem;">
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Best Makespan</div>
                        <div style="color: #e2e8f0; font-size: 1.6rem; font-weight: 700;">
                            {best_qaoa['decoded_makespan'] if best_qaoa else '—'}
                        </div>
                    </div>
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Best Tardiness</div>
                        <div style="color: #e2e8f0; font-size: 1.6rem; font-weight: 700;">
                            {best_qaoa['decoded_tardiness'] if best_qaoa else '—'}
                        </div>
                    </div>
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Best Depth</div>
                        <div style="color: #6366f1; font-size: 1rem; font-weight: 600;">
                            p={best_qaoa['p'] if best_qaoa else '—'}
                        </div>
                    </div>
                    <div>
                        <div style="color: #94a3b8; font-size: 0.75rem;">Feasible Rate</div>
                        <div style="color: #e2e8f0; font-size: 1rem; font-weight: 600;">
                            {f"{best_qaoa['feasible_rate']:.0%}" if best_qaoa else '—'}
                        </div>
                    </div>
                </div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ---- Determinism & Environment ----
    env = report.get("environment", {})
    det_hash = report.get("determinism_hash", "—")
    with st.expander("🔒 Determinism & Environment"):
        st.code(f"determinism_hash: {det_hash}", language="text")
        st.json(env)

    _render_architecture()


def _render_architecture():
    import streamlit as st

    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown("## 🏗️ Quantum Pipeline Architecture")
    st.markdown("""
    <div class="glass-card">
        <div style="text-align: center; color: #94a3b8; font-size: 0.8rem;
             text-transform: uppercase; letter-spacing: 0.1em; margin-bottom: 1rem;">
            Phase 4 — Research Benchmark Pipeline (No Production Authority)
        </div>
        <div class="arch-flow">
            <div class="arch-node" style="border-color: rgba(99,102,241,0.4);">
                🏭 factory_demo_01<br><small style="color:#94a3b8;">Source Instance</small>
            </div>
            <span class="arch-arrow">→</span>
            <div class="arch-node" style="border-color: rgba(34,211,238,0.4);">
                🔬 Extractor<br><small style="color:#94a3b8;">3-job / 2-machine slice</small>
            </div>
            <span class="arch-arrow">→</span>
            <div class="arch-node" style="border-color: rgba(139,92,246,0.4);">
                📐 QUBO Builder<br><small style="color:#94a3b8;">Time-indexed variables</small>
            </div>
            <span class="arch-arrow">→</span>
            <div class="arch-node" style="border-color: rgba(16,185,129,0.4);">
                ⚖️ Calibration<br><small style="color:#94a3b8;">Penalty sweep</small>
            </div>
            <span class="arch-arrow">→</span>
            <div class="arch-node" style="border-color: rgba(245,158,11,0.4);">
                QAOA<br><small style="color:#94a3b8;">Depth sweep p∈{1,2,3}</small>
            </div>
            <span class="arch-arrow">→</span>
            <div class="arch-node" style="border-color: rgba(236,72,153,0.4);">
                🔍 Decoder<br><small style="color:#94a3b8;">Bitstring → schedule</small>
            </div>
            <span class="arch-arrow">→</span>
            <div class="arch-node" style="border-color: rgba(99,102,241,0.4);">
                📊 Benchmark<br><small style="color:#94a3b8;">Gap vs CP-SAT</small>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)

