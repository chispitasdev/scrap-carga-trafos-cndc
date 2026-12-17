"""Unit tests for shared Streamlit accessibility helper and Spanish Plotly wrapper."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.ui import a11y, charts

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_configure_spanish_page_language_injects_hidden_zero_height_bootstrap():
    with patch("src.ui.a11y.components.html") as mock_html:
        a11y.configure_spanish_page_language()

    mock_html.assert_called_once()
    html_arg = mock_html.call_args.args[0]
    assert mock_html.call_args.kwargs.get("height") == 0

    # Sets parent document language to Spanish (WCAG 2.2 SC 3.1.1 / Technique H57)
    assert 'const TARGET_LANG = "es";' in html_arg
    assert "parentDoc.documentElement.lang = TARGET_LANG" in html_arg

    # Hides iframe and Streamlit container from focus, screen readers, and layout
    assert 'frame.setAttribute("aria-hidden", "true")' in html_arg
    assert 'frame.setAttribute("tabindex", "-1")' in html_arg
    assert 'frame.style.display = "none"' in html_arg
    assert 'container.setAttribute("aria-hidden", "true")' in html_arg
    assert 'container.style.display = "none"' in html_arg

    # Bundles Spanish Plotly locale and modebar translations without external CDN URLs
    assert "cdn.plot.ly" not in html_arg
    assert "Descargar gráfico como PNG" in html_arg
    assert "Compartir gráfico..." in html_arg
    assert "Ampliar" in html_arg
    assert "Pantalla completa" in html_arg

    # Handles residual untranslated Streamlit chrome (WCAG 2.2 SC 3.1.2 / Technique H58)
    assert "Saltar al contenido principal" in html_arg
    assert 'setAttribute("lang", "en")' in html_arg


def test_spanish_plotly_locale_dictionary_covers_core_modebar_actions():
    dictionary = a11y.SPANISH_PLOTLY_LOCALE["dictionary"]
    assert a11y.SPANISH_PLOTLY_LOCALE["moduleType"] == "locale"
    assert a11y.SPANISH_PLOTLY_LOCALE["name"] == "es"
    for english_label in (
        "Download plot as a PNG",
        "Share chart...",
        "Zoom",
        "Zoom in",
        "Zoom out",
        "Pan",
        "Autoscale",
        "Reset axes",
        "Reset view",
        "Fullscreen",
    ):
        assert english_label in dictionary
        assert dictionary[english_label] != english_label


def test_render_plotly_chart_passes_spanish_config_and_merges_overrides():
    fake_fig = MagicMock()
    with (
        patch("src.ui.charts.ensure_spanish_plotly_locale") as mock_locale,
        patch("src.ui.charts.st.plotly_chart", return_value="rendered") as mock_chart,
    ):
        result = charts.render_plotly_chart(
            fake_fig,
            use_container_width=True,
            config={"scrollZoom": True},
        )

    assert result == "rendered"
    mock_locale.assert_called_once()
    mock_chart.assert_called_once_with(
        fake_fig,
        use_container_width=True,
        config={"locale": "es", "displaylogo": False, "scrollZoom": True},
    )


def test_render_plotly_chart_returns_none_for_none_figure():
    with (
        patch("src.ui.charts.ensure_spanish_plotly_locale") as mock_locale,
        patch("src.ui.charts.st.plotly_chart") as mock_chart,
    ):
        assert charts.render_plotly_chart(None) is None

    mock_locale.assert_not_called()
    mock_chart.assert_not_called()


def test_app_has_no_raw_st_plotly_chart_calls_and_calls_a11y_helper():
    app_source = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(app_source)

    raw_plotly_calls = []
    a11y_calls = []
    wrapper_calls = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "st"
                and node.func.attr == "plotly_chart"
            ):
                raw_plotly_calls.append(node.lineno)
            elif node.func.attr == "configure_spanish_page_language":
                a11y_calls.append(node.lineno)
            elif node.func.attr in ("render_plotly_chart", "render_accessible_chart"):
                wrapper_calls.append(node.lineno)

    assert raw_plotly_calls == [], f"Found raw st.plotly_chart calls at lines: {raw_plotly_calls}"
    assert len(a11y_calls) == 1
    assert len(wrapper_calls) == 4


def test_charts_module_only_calls_st_plotly_chart_in_render_plotly_chart():
    charts_source = (REPO_ROOT / "src" / "ui" / "charts.py").read_text(encoding="utf-8")
    tree = ast.parse(charts_source)

    plotly_call_owners = []
    accessible_delegates_to_wrapper = False

    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    if (
                        isinstance(child.func, ast.Attribute)
                        and isinstance(child.func.value, ast.Name)
                        and child.func.value.id == "st"
                        and child.func.attr == "plotly_chart"
                    ):
                        plotly_call_owners.append(node.name)
                    if (
                        node.name == "render_accessible_chart"
                        and isinstance(child.func, ast.Name)
                        and child.func.id == "render_plotly_chart"
                    ):
                        accessible_delegates_to_wrapper = True

    assert plotly_call_owners == ["render_plotly_chart"]
    assert accessible_delegates_to_wrapper


def test_boilerplate_ejemplo_page_and_pages_dir_removed():
    assert not (REPO_ROOT / "pages" / "01_Ejemplo.py").exists()
    assert not (REPO_ROOT / "pages").exists()


def test_app_uses_st_navigation_with_spanish_pages_and_dynamic_titles():
    app_source = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(app_source)

    # Top-level st.set_page_config must not set a static page_title
    top_level_set_page_configs = [
        stmt.value
        for stmt in tree.body
        if isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, ast.Attribute)
        and isinstance(stmt.value.func.value, ast.Name)
        and stmt.value.func.value.id == "st"
        and stmt.value.func.attr == "set_page_config"
    ]
    assert len(top_level_set_page_configs) == 1
    top_kw_names = {kw.arg for kw in top_level_set_page_configs[0].keywords}
    assert "page_title" not in top_kw_names

    # st.navigation and 3 st.Page calls must be present
    nav_calls = []
    page_calls = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "st"
        ):
            if node.func.attr == "navigation":
                nav_calls.append(node)
            elif node.func.attr == "Page":
                page_calls.append(node)

    assert len(nav_calls) == 1
    assert len(page_calls) == 3

    expected_pages = {
        ("Panorama General (SIN)", "panorama-general"),
        ("Análisis por Subestación", "analisis-subestacion"),
        ("Comparativa Multisubestación", "comparativa-multisubestacion"),
    }
    found_pages = set()
    for call in page_calls:
        kw_map = {
            kw.arg: kw.value.value
            for kw in call.keywords
            if isinstance(kw.value, ast.Constant)
        }
        found_pages.add((kw_map.get("title"), kw_map.get("url_path")))

    assert found_pages == expected_pages

    requirements_text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "streamlit>=1.36.0" in requirements_text
