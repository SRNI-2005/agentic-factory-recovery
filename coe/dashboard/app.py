"""Streamlit cockpit entrypoint — COE Factory Recovery Autonomous System."""


def main() -> None:
    import streamlit as st

    from coe.dashboard.data import list_instances
    from coe.dashboard.theme import inject_theme
    from coe.dashboard.pages.overview import render as render_overview
    from coe.dashboard.pages.baseline import render as render_baseline
    from coe.dashboard.pages.disruption import render as render_disruption
    from coe.dashboard.pages.recovery import render as render_recovery
    from coe.dashboard.pages.analytics import render as render_analytics
    from coe.dashboard.pages.quantum import render as render_quantum
    from coe.db.session import session_scope

    st.set_page_config(
        page_title="COE Factory Recovery System",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    inject_theme()

    # ---- sidebar branding ----
    st.sidebar.markdown("""
    <div style="text-align:center; padding: 1rem 0 0.5rem 0;">
        <div style="font-size: 1.25rem; font-weight: 800;
             background: linear-gradient(135deg, #6366f1, #22d3ee, #10b981);
             -webkit-background-clip: text; -webkit-text-fill-color: transparent;
             background-clip: text; letter-spacing: 0.05em;">
             COE FACTORY RECOVERY
        </div>
        <div style="font-size: 0.72rem; color: #64748b; margin-top: 0.2rem;
             letter-spacing: 0.14em; text-transform: uppercase; font-weight: 600;">
             Autonomous Scheduling Middleware
        </div>
        <div style="margin-top: 0.6rem; display: flex; justify-content: center; gap: 0.4rem;">
            <span style="background: rgba(99,102,241,0.15); color: #818cf8;
                  border: 1px solid rgba(99,102,241,0.3);
                  padding: 2px 8px; border-radius: 6px; font-size: 0.65rem;
                  font-weight: 600;">CP-SAT</span>
            <span style="background: rgba(34,211,238,0.15); color: #22d3ee;
                  border: 1px solid rgba(34,211,238,0.3);
                  padding: 2px 8px; border-radius: 6px; font-size: 0.65rem;
                  font-weight: 600;">LLM AGENTS</span>
            <span style="background: rgba(16,185,129,0.15); color: #10b981;
                  border: 1px solid rgba(16,185,129,0.3);
                  padding: 2px 8px; border-radius: 6px; font-size: 0.65rem;
                  font-weight: 600;">QAOA</span>
        </div>
    </div>
    """, unsafe_allow_html=True)
    st.sidebar.markdown("---")

    # ---- instance selector ----
    with session_scope() as session:
        instances = list_instances(session)

    if not instances:
        st.warning(
            "No instances found. Build one:\n\n```bash\n"
            "uv run python -m coe.cli import mk01\n"
            "uv run python -m coe.cli scenario build --name factory_demo_01 --seed 42\n"
            "uv run python -m coe.cli solve baseline --instance factory_demo_01\n```"
        )
        st.stop()

    def value(instance, name):
        return instance[name] if isinstance(instance, dict) else getattr(instance, name)

    names = [value(instance, "name") for instance in instances]
    default = "factory_demo_01" if "factory_demo_01" in names else names[0]

    st.sidebar.markdown(
        '<p style="color: #94a3b8; font-size: 0.75rem; font-weight: 600; '
        'text-transform: uppercase; letter-spacing: 0.08em; margin-bottom: 0.3rem;">'
        'Active Instance</p>',
        unsafe_allow_html=True,
    )
    selected = st.sidebar.selectbox(
        "Instance", names, index=names.index(default),
        key="instance_name", label_visibility="collapsed",
    )
    st.session_state["instance"] = selected

    parent = next(
        value(instance, "parent") for instance in instances
        if value(instance, "name") == selected
    )
    if parent:
        st.sidebar.caption(f"↳ fork of **{parent}**")

    st.sidebar.markdown("---")

    # ---- MQTT live rail ----
    from coe.dashboard.rail import render_rail, start_rail
    start_rail()
    render_rail()

    # ---- page navigation (compressed, non-redundant, clean) ----
    pages = [
        st.Page(render_overview, title="Overview", url_path="overview", default=True),
        st.Page(render_baseline, title="Production Schedule", url_path="schedule"),
        st.Page(render_disruption, title="Disruption Simulator", url_path="disruptions"),
        st.Page(render_recovery, title="AI Recovery Pipeline", url_path="recovery"),
        st.Page(render_analytics, title="Analytics & History", url_path="analytics"),
        st.Page(render_quantum, title="Quantum Benchmark", url_path="quantum"),
    ]
    page = st.navigation(pages)
    page.run()


if __name__ == "__main__":
    main()
