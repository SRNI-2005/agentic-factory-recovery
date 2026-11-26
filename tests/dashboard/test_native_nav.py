"""Regression: app.py must use native st.navigation, not a custom radio router."""
import ast
from pathlib import Path

APP_PY = Path(__file__).resolve().parents[2] / "coe" / "dashboard" / "app.py"

_source = APP_PY.read_text(encoding="utf-8")
_tree = ast.parse(_source)
_pages = [node for node in ast.walk(_tree)
          if isinstance(node, ast.Call)
          and isinstance(node.func, ast.Attribute)
          and isinstance(node.func.value, ast.Name)
          and node.func.value.id == "st" and node.func.attr == "Page"]


def test_no_importlib_import():
    """app.py must not import importlib."""
    for node in ast.walk(_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "importlib", "importlib must not be imported"
        if isinstance(node, ast.ImportFrom):
            assert node.module != "importlib", "importlib must not be imported"


def test_no_sidebar_radio():
    """app.py must not use st.sidebar.radio for navigation."""
    assert "sidebar.radio" not in _source, (
        "st.sidebar.radio must not appear in app.py"
    )


def test_uses_st_navigation():
    """app.py must call st.navigation."""
    assert "st.navigation" in _source, (
        "app.py must call st.navigation for page routing"
    )


def test_dashboard_pages_registered():
    titles = [ast.literal_eval(kw.value) for page in _pages
              for kw in page.keywords if kw.arg == "title"]
    assert titles == [
        "Overview", "Production Schedule", "Disruption Simulator",
        "AI Recovery Pipeline", "Analytics & History", "Quantum Benchmark",
    ]


def test_pages_receive_render_callables():
    """Each page module's render function must be passed to st.Page."""
    render_imports = {
        alias.asname: node.module.removeprefix("coe.dashboard.pages.")
        for node in ast.walk(_tree)
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("coe.dashboard.pages.")
        for alias in node.names if alias.name == "render"
    }
    assert [render_imports[page.args[0].id] for page in _pages] == [
        "overview", "baseline", "disruption", "recovery", "analytics", "quantum",
    ]


def test_instance_selectbox_before_navigation():
    """The instance selectbox must appear before st.navigation in source order."""
    idx_nav = _source.index("st.navigation")
    idx_select = _source.index("st.sidebar.selectbox")
    assert idx_select < idx_nav, (
        "Instance selectbox must appear before st.navigation"
    )


def test_navigation_run_called():
    """The returned page object must have .run() called."""
    assert ".run()" in _source, "Page.run() must be called after st.navigation"


def test_each_page_has_unique_url_path():
    """Every st.Page(callable) must carry an explicit url_path to avoid
    pathname collisions when all callables share __name__ == 'render'.
    """
    paths = [ast.literal_eval(kw.value) for page in _pages
             for kw in page.keywords if kw.arg == "url_path"]
    assert len(set(paths)) == len(paths) == len(_pages)
