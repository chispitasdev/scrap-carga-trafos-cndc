"""Regression tests for single H1, native Streamlit Material icons, and semantic key-value tables."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.ui import cards, charts

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_PATH = REPO_ROOT / "app.py"
EJEMPLO_PATH = REPO_ROOT / "pages" / "01_Ejemplo.py"

# Covers standard pictographs, symbols, dingbats, transport/map symbols, and variation selector-16
DECORATIVE_EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u2139\uFE0F]"
)


def _sample_resumen_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Subestacion": "Kenko",
                "Ultimo_MW": 55.1,
                "Pico_Historico_MW": 89.2,
                "Ultimo_Registro": pd.Timestamp("2026-03-10 18:30:00"),
                "Latitud": -16.5311,
                "Longitud": -68.1877,
            },
            {
                "Subestacion": "Guaracachi",
                "Ultimo_MW": 71.0,
                "Pico_Historico_MW": 112.75,
                "Ultimo_Registro": pd.Timestamp("2026-03-10 18:30:00"),
                "Latitud": -17.7833,
                "Longitud": -63.1667,
            },
            {
                "Subestacion": "Mazocruz",
                "Ultimo_MW": 42.5,
                "Pico_Historico_MW": 68.4,
                "Ultimo_Registro": pd.Timestamp("2026-03-10 18:30:00"),
                "Latitud": -16.5123,
                "Longitud": -68.1456,
            },
        ]
    )


def _sample_carga_df(subestacion: str = "Kenko") -> pd.DataFrame:
    timestamps = pd.date_range("2026-03-01 00:00:00", periods=10, freq="6h")
    mw = [30.0, 42.5, 51.0, 60.2, 48.0, 39.5, 44.0, 58.3, 62.1, 49.8]
    return pd.DataFrame(
        {
            "Timestamp": timestamps,
            "Subestacion": [subestacion] * len(timestamps),
            "MW": mw,
            "Max_Diario_MW": [60.2] * 5 + [62.1] * 5,
            "Hora_Pico_Reg": ["18:00"] * len(timestamps),
            "Fecha_Real": [ts.strftime("%Y-%m-%d") for ts in timestamps],
        }
    )


def _sample_clima_df(subestacion: str = "Kenko") -> pd.DataFrame:
    timestamps = pd.date_range("2026-03-01 00:00:00", periods=10, freq="6h")
    return pd.DataFrame(
        {
            "Timestamp": timestamps,
            "Temperatura_C": [10.2, 16.4, 18.9, 12.1, 9.8, 15.5, 19.6, 13.0, 10.5, 17.2],
            "Subestacion": [subestacion] * len(timestamps),
        }
    )


def test_requirements_pins_minimum_streamlit_version():
    reqs = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    match = re.search(r"^streamlit\s*>=\s*(\d+)\.(\d+)(?:\.(\d+))?", reqs, re.MULTILINE)
    assert match is not None, "requirements.txt must pin streamlit>=1.37.0"
    major, minor = int(match.group(1)), int(match.group(2))
    assert (major, minor) >= (1, 37)


def test_mostrar_tabla_clave_valor_renders_semantic_table_with_hide_index(monkeypatch):
    mock_st = MagicMock()
    monkeypatch.setattr(cards, "st", mock_st)

    container = MagicMock()
    container.__enter__.return_value = None
    container.__exit__.return_value = None

    cards.mostrar_tabla_clave_valor(
        container,
        "Resumen de Carga Eléctrica",
        {
            "Subestación": "Kenko",
            "Registros Totales Carga": 1440,
            "Resolución Temporal": "3 minutos",
        },
        encabezado_clave="Parámetro",
        encabezado_valor="Valor",
    )

    mock_st.markdown.assert_called_once_with("**Resumen de Carga Eléctrica**")
    mock_st.table.assert_called_once()
    df_arg = mock_st.table.call_args.args[0]
    assert mock_st.table.call_args.kwargs.get("hide_index") is True
    assert list(df_arg.columns) == ["Parámetro", "Valor"]
    assert list(df_arg["Parámetro"]) == [
        "Subestación",
        "Registros Totales Carga",
        "Resolución Temporal",
    ]
    assert list(df_arg["Valor"]) == ["Kenko", "1440", "3 minutos"]


def test_app_has_no_sidebar_title_or_st_json_calls():
    app_source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(app_source)

    sidebar_title_lines = []
    st_json_lines = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            # Detect st.sidebar.title(...)
            if (
                node.func.attr == "title"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "sidebar"
            ):
                sidebar_title_lines.append(node.lineno)
            # Detect st.json(...)
            if (
                node.func.attr == "json"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "st"
            ):
                st_json_lines.append(node.lineno)

    assert sidebar_title_lines == [], f"Found st.sidebar.title at lines {sidebar_title_lines}"
    assert st_json_lines == [], f"Found st.json at lines {st_json_lines}"


def test_all_four_plotly_chart_titles_have_no_decorative_emojis():
    df_resumen = _sample_resumen_df()
    df_carga = _sample_carga_df("Kenko")
    df_clima = _sample_clima_df("Kenko")

    figs = [
        charts.crear_grafico_doble_eje(df_carga, df_clima, "Kenko", capacidad_mva=100.0),
        charts.crear_mapa_subestaciones(df_resumen),
        charts.crear_grafico_top_subestaciones(df_resumen, top_n=3),
        charts.crear_grafico_comparativo(
            {"Kenko": df_carga, "Guaracachi": _sample_carga_df("Guaracachi")}
        ),
    ]

    for fig in figs:
        assert fig is not None
        title_text = fig.layout.title.text or ""
        assert title_text.strip() != ""
        assert not DECORATIVE_EMOJI_RE.search(title_text), (
            f"Found decorative emoji in Plotly chart title: {title_text!r}"
        )


def test_ui_source_files_contain_no_decorative_emojis_except_page_icon():
    for rel_path in ("app.py", "pages/01_Ejemplo.py", "src/ui/charts.py", "src/ui/cards.py"):
        lines = (REPO_ROOT / rel_path).read_text(encoding="utf-8").splitlines()
        offending = []
        for idx, line in enumerate(lines, start=1):
            if "page_icon=" in line:
                continue
            if DECORATIVE_EMOJI_RE.search(line):
                offending.append(f"{rel_path}:{idx}: {line.strip()}")
        assert offending == [], f"Found decorative emojis in UI code:\n" + "\n".join(offending)


def test_apptest_all_views_and_ejemplo_single_h1_clean_labels_and_semantic_tables():
    df_resumen = _sample_resumen_df()
    df_carga = _sample_carga_df("Kenko")
    df_clima = _sample_clima_df("Kenko")
    df_meta = pd.DataFrame(
        [{"Subestacion": "Kenko", "En_Servicio": "SI", "Potencia_Nominal_MVA": 100.0}]
    )
    carga_map = {
        "Kenko": df_carga,
        "Guaracachi": _sample_carga_df("Guaracachi"),
        "Mazocruz": _sample_carga_df("Mazocruz"),
    }

    with (
        patch("src.etl.loader.obtener_subestaciones", return_value=["Kenko", "Guaracachi", "Mazocruz"]),
        patch("src.etl.loader.cargar_resumen_sistema", return_value=df_resumen),
        patch("src.etl.loader.cargar_datos_subestacion", side_effect=lambda s: carga_map[s]),
        patch("src.etl.loader.cargar_datos_clima", return_value=df_clima),
        patch("src.etl.loader.cargar_metadatos_trafos", return_value=df_meta),
    ):
        at = AppTest.from_file(str(APP_PATH))
        at.run()
        assert not at.exception

        # Sidebar has no st.title (no H1), and radio options have no decorative emojis
        assert len(at.sidebar.title) == 0
        radio_options = at.sidebar.radio[0].options
        assert radio_options == [
            "Panorama General (SIN)",
            "Análisis por Subestación",
            "Comparativa Multisubestación",
        ]
        for opt in radio_options:
            assert not DECORATIVE_EMOJI_RE.search(opt)

        # Vista 1: single main title without emoji
        assert len(at.title) == 1
        assert at.title[0].value == "Monitoreo Global del Sistema Interconectado Nacional (SIN)"
        assert not DECORATIVE_EMOJI_RE.search(at.title[0].value)

        # Vista 2: switch via clean radio label, verify single H1, clean tabs, no st.json, semantic tables
        at.sidebar.radio[0].set_value("Análisis por Subestación").run()
        assert not at.exception
        assert len(at.sidebar.title) == 0
        assert len(at.title) == 1
        assert at.title[0].value == "Análisis Detallado — Subestación Kenko"
        assert len(at.json) == 0
        assert len(at.table) >= 2
        tab_labels = [t.label for t in at.tabs]
        assert tab_labels == [
            "Curva de Carga y Clima",
            "Registro de Datos",
            "Información Técnica",
        ]

        # Vista 3: switch via clean radio label, verify single H1
        at.sidebar.radio[0].set_value("Comparativa Multisubestación").run()
        assert not at.exception
        assert len(at.sidebar.title) == 0
        assert len(at.title) == 1
        assert at.title[0].value == "Comparativa Multisubestaciones"

    # /Ejemplo page: single title, no decorative emojis in title or info block
    at_ej = AppTest.from_file(str(EJEMPLO_PATH))
    at_ej.run()
    assert not at_ej.exception
    assert len(at_ej.title) == 1
    assert at_ej.title[0].value == "Página de Ejemplo"
    assert not DECORATIVE_EMOJI_RE.search(at_ej.title[0].value)
    assert len(at_ej.info) == 1
    assert not DECORATIVE_EMOJI_RE.search(at_ej.info[0].value)
