"""WCAG 2.2 SC 1.4.1 unit tests for non-color chart encodings and neutral metric deltas."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.ui import cards, charts, theme
from tests.test_theme_contrast import WCAG_NON_TEXT_AA, contrast_ratio

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def _make_series_df(periods: int, base_mw: float = 50.0, freq: str = "3min") -> pd.DataFrame:
    timestamps = pd.date_range("2026-01-01 00:00:00", periods=periods, freq=freq)
    t = np.linspace(0, 2 * np.pi, periods)
    mw = base_mw + 10.0 * np.sin(t)
    return pd.DataFrame(
        {
            "Timestamp": timestamps,
            "MW": np.round(mw, 2),
            "Fecha_Real": timestamps.strftime("%Y-%m-%d"),
            "Hora_Pico_Reg": "19:30",
            "Max_Diario_MW": np.round(mw, 2),
        }
    )


@pytest.mark.parametrize("num_series", [1, 6, 10])
def test_crear_grafico_comparativo_assigns_unique_dash_symbol_pairs(num_series: int) -> None:
    """Every series up to 10 (and up to 42) receives a unique (dash, symbol) pair."""
    datos = {
        f"SE_{i}": _make_series_df(periods=60, base_mw=30.0 + i * 5.0)
        for i in range(1, num_series + 1)
    }

    fig = charts.crear_grafico_comparativo(datos)
    assert fig is not None
    assert len(fig.data) == num_series

    pairs = []
    for idx, trace in enumerate(fig.data):
        assert trace.mode == "lines+markers"
        assert trace.name == f"SE_{idx + 1}"
        assert trace.line.dash == charts.COMPARATIVE_DASH_PATTERNS[idx % len(charts.COMPARATIVE_DASH_PATTERNS)]
        assert trace.marker.symbol == charts.COMPARATIVE_MARKER_SYMBOLS[idx % len(charts.COMPARATIVE_MARKER_SYMBOLS)]
        assert trace.line.color.upper() == charts.COMPARATIVE_PALETTE[idx % len(charts.COMPARATIVE_PALETTE)].upper()
        assert trace.marker.color.upper() == trace.line.color.upper()
        assert f"SE_{idx + 1}" in trace.hovertemplate
        assert "MW" in trace.hovertemplate
        pairs.append((trace.line.dash, trace.marker.symbol))

    assert len(set(pairs)) == num_series


def test_crear_grafico_comparativo_uses_8_high_contrast_colors() -> None:
    """Expanded 8-color palette meets WCAG SC 1.4.11 and > 6.5:1 on dark plot background."""
    assert len(charts.COMPARATIVE_PALETTE) == 8
    assert charts.COMPARATIVE_PALETTE[:6] == theme.QUALITATIVE_PALETTE
    assert len({c.upper() for c in charts.COMPARATIVE_PALETTE}) == 8

    for color in charts.COMPARATIVE_PALETTE:
        ratio = contrast_ratio(color, theme.PLOT_BG_HEX)
        assert ratio >= WCAG_NON_TEXT_AA
        assert ratio > 6.5


def test_crear_grafico_comparativo_skips_none_and_empty_before_incrementing_style_index() -> None:
    """None and empty entries must not shift the style index of the first rendered series."""
    datos = {
        "SE_NONE": None,
        "SE_EMPTY": pd.DataFrame(columns=["Timestamp", "MW"]),
        "SE_FIRST": _make_series_df(periods=10, base_mw=40.0),
        "SE_SECOND": _make_series_df(periods=10, base_mw=55.0),
    }

    fig = charts.crear_grafico_comparativo(datos)
    assert fig is not None
    assert len(fig.data) == 2

    first, second = fig.data[0], fig.data[1]
    assert first.name == "SE_FIRST"
    assert first.line.color.upper() == charts.COMPARATIVE_PALETTE[0].upper()
    assert first.line.dash == charts.COMPARATIVE_DASH_PATTERNS[0]
    assert first.marker.symbol == charts.COMPARATIVE_MARKER_SYMBOLS[0]

    assert second.name == "SE_SECOND"
    assert second.line.color.upper() == charts.COMPARATIVE_PALETTE[1].upper()
    assert second.line.dash == charts.COMPARATIVE_DASH_PATTERNS[1]
    assert second.marker.symbol == charts.COMPARATIVE_MARKER_SYMBOLS[1]


def test_crear_grafico_comparativo_caps_visible_markers_on_dense_3min_series() -> None:
    """Dense 3-minute DataFrames sample sparse visible markers (size 6) and hide others (size 0)."""
    # 2 days of 3-minute data = 960 rows
    df_dense = _make_series_df(periods=960, base_mw=60.0)
    fig = charts.crear_grafico_comparativo({"SE_DENSE": df_dense})
    assert fig is not None

    sizes = list(fig.data[0].marker.size)
    assert len(sizes) == len(df_dense)
    visible = [s for s in sizes if s > 0]
    hidden = [s for s in sizes if s == 0]

    assert set(sizes) == {0, 6}
    assert 20 <= len(visible) <= 30
    assert len(hidden) == len(df_dense) - len(visible)


@pytest.mark.parametrize("periods", [1, 5, 24])
def test_crear_grafico_comparativo_renders_markers_on_all_points_for_short_dataframes(
    periods: int,
) -> None:
    """Short DataFrames (< 25 rows) show markers on every point so curves keep their marker cue."""
    df_short = _make_series_df(periods=periods, base_mw=45.0)
    fig = charts.crear_grafico_comparativo({"SE_SHORT": df_short})
    assert fig is not None

    sizes = list(fig.data[0].marker.size)
    assert sizes == [6] * periods


def test_mostrar_tarjeta_metrica_defaults_delta_color_to_normal(monkeypatch) -> None:
    """mostrar_tarjeta_metrica defaults delta_color='normal' when forwarding to st.metric."""
    mock_st = MagicMock()
    container = MagicMock()
    container.__enter__.return_value = None
    container.__exit__.return_value = None
    inner_ctx = MagicMock()
    inner_ctx.__enter__.return_value = None
    inner_ctx.__exit__.return_value = None
    mock_st.container.return_value = inner_ctx

    monkeypatch.setattr(cards, "st", mock_st)

    cards.mostrar_tarjeta_metrica(
        container,
        "Demanda",
        85.5,
        "MW",
        "Subtítulo",
        delta="+2.1 MW",
    )

    mock_st.metric.assert_called_once_with(
        label="Demanda",
        value="85.50 MW",
        delta="+2.1 MW",
        delta_color="normal",
        help="Subtítulo",
    )


def test_mostrar_tarjeta_metrica_forwards_delta_color_off(monkeypatch) -> None:
    """mostrar_tarjeta_metrica forwards delta_color='off' to disable positive/negative styling."""
    mock_st = MagicMock()
    container = MagicMock()
    container.__enter__.return_value = None
    container.__exit__.return_value = None
    inner_ctx = MagicMock()
    inner_ctx.__enter__.return_value = None
    inner_ctx.__exit__.return_value = None
    mock_st.container.return_value = inner_ctx

    monkeypatch.setattr(cards, "st", mock_st)

    cards.mostrar_tarjeta_metrica(
        container,
        "Pico Histórico",
        112.4,
        "MW",
        "2026-01-01 19:30",
        delta="Hace 12 días",
        delta_color="off",
    )

    mock_st.metric.assert_called_once_with(
        label="Pico Histórico",
        value="112.40 MW",
        delta="Hace 12 días",
        delta_color="off",
        help="2026-01-01 19:30",
    )


def test_vista2_pico_historico_uses_neutral_delta_color_off() -> None:
    """Vista 2 passes delta_color='off' for the neutral 'Hace X días' elapsed-days string."""
    df_carga = _make_series_df(periods=480, base_mw=50.0)
    df_meta = pd.DataFrame(
        [{"Subestacion": "SE_ALFA", "En_Servicio": "SI", "Potencia_Nominal_MVA": 120.0}]
    )

    with (
        patch("src.etl.loader.obtener_subestaciones", return_value=["SE_ALFA"]),
        patch("src.etl.loader.cargar_datos_subestacion", return_value=df_carga),
        patch("src.etl.loader.cargar_datos_clima", return_value=None),
        patch("src.etl.loader.cargar_metadatos_trafos", return_value=df_meta),
    ):
        at = AppTest.from_file(str(APP_PATH))
        at.run()
        at.sidebar.radio[0].set_value("⚡ Análisis por Subestación").run()

        assert not at.exception
        pico_metric = next(m for m in at.metric if m.label == "Pico Histórico")
        assert pico_metric.delta.startswith("Hace ")
        assert pico_metric.delta.endswith(" días")
        assert pico_metric.proto.MetricColor.Name(pico_metric.proto.color) == "GRAY"
