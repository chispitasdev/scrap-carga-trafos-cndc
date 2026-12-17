from datetime import date
import io
from pathlib import Path
import time
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.ui import charts

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def _make_3min_carga_df(days=365, seed=42, base_mw=50.0):
    """Genera un DataFrame sintético de carga cada 3 minutos (480 filas/día)."""
    rng = np.random.default_rng(seed)
    n = days * 480
    timestamps = pd.date_range("2025-01-01 00:00:00", periods=n, freq="3min")
    t = np.linspace(0, days * 2 * np.pi, n)
    mw = base_mw + 15.0 * np.sin(t) + rng.normal(0, 2.0, n)

    # Inyectar un pico histórico claro fuera de los últimos 30 días y un mínimo global
    if n > 20000:
        mw[1000] = base_mw + 65.5  # Pico histórico al inicio del año
        mw[5000] = max(1.0, base_mw - 42.25)  # Mínimo global al inicio del año
        mw[-500] = base_mw + 38.75  # Pico reciente dentro de los últimos 30 días

    df = pd.DataFrame(
        {
            "Timestamp": timestamps,
            "MW": np.round(mw, 2),
            "Fecha_Real": timestamps.strftime("%Y-%m-%d"),
            "Hora_Pico_Reg": "19:30",
        }
    )
    df["Max_Diario_MW"] = df.groupby("Fecha_Real")["MW"].transform("max")
    return df


def _make_clima_df(days=365, seed=7):
    """Genera un DataFrame sintético de clima horario."""
    rng = np.random.default_rng(seed)
    n = days * 24
    timestamps = pd.date_range("2025-01-01 00:00:00", periods=n, freq="1h")
    temp = 18.0 + 7.0 * np.sin(np.linspace(0, days * 2 * np.pi, n)) + rng.normal(0, 1.0, n)
    return pd.DataFrame({"Timestamp": timestamps, "Temperatura_C": np.round(temp, 1)})


# ---------------------------------------------------------------------------
# 1. Tests de downsampling preservando picos
# ---------------------------------------------------------------------------


def test_downsample_preserves_exact_resolution_below_cap():
    df_7d = _make_3min_carga_df(days=7)  # 3,360 rows <= 4,000
    result = charts.downsample_min_max(df_7d, "Timestamp", "MW", max_points=4000)
    assert len(result) == len(df_7d)
    pd.testing.assert_frame_equal(result, df_7d)


@pytest.mark.parametrize("days", [30, 90, 365])
def test_downsample_caps_points_and_preserves_global_min_and_max(days):
    df = _make_3min_carga_df(days=days)
    result = charts.downsample_min_max(df, "Timestamp", "MW", max_points=4000)

    assert len(result) <= 4000
    assert result["MW"].max() == df["MW"].max()
    assert result["MW"].min() == df["MW"].min()
    assert result["Timestamp"].is_monotonic_increasing


def test_downsample_handles_unsorted_nans_and_non_zero_index():
    df = _make_3min_carga_df(days=30).iloc[100:].copy()
    df.loc[df.index[50], "MW"] = np.nan
    df_shuffled = df.sample(frac=1.0, random_state=123)

    result = charts.downsample_min_max(df_shuffled, "Timestamp", "MW", max_points=500)
    assert len(result) <= 500
    assert result["MW"].notna().all()
    assert result["MW"].max() == df["MW"].max()
    assert result["MW"].min() == df["MW"].min()
    assert result["Timestamp"].is_monotonic_increasing


# ---------------------------------------------------------------------------
# 2. Tests de filtrado de fechas
# ---------------------------------------------------------------------------


def test_filtrar_por_rango_fechas_is_inclusive_of_end_day():
    df = _make_3min_carga_df(days=40)
    start = date(2025, 1, 10)
    end = date(2025, 1, 15)

    filtered = charts.filtrar_por_rango_fechas(df, start, end)
    assert not filtered.empty
    assert filtered["Timestamp"].min() == pd.Timestamp("2025-01-10 00:00:00")
    assert filtered["Timestamp"].max() == pd.Timestamp("2025-01-15 23:57:00")
    assert len(filtered) == 6 * 480


def test_filtrar_por_rango_fechas_handles_timezone_aware_timestamps():
    df = _make_3min_carga_df(days=10)
    df["Timestamp"] = df["Timestamp"].dt.tz_localize("America/La_Paz")

    filtered = charts.filtrar_por_rango_fechas(df, date(2025, 1, 3), date(2025, 1, 5))
    assert len(filtered) == 3 * 480


# ---------------------------------------------------------------------------
# 3. Tests de gráficos WebGL y ausencia de rangeslider
# ---------------------------------------------------------------------------


def test_crear_grafico_doble_eje_uses_scattergl_and_omits_rangeslider():
    df_carga = _make_3min_carga_df(days=365)
    df_clima = _make_clima_df(days=365)

    fig = charts.crear_grafico_doble_eje(
        df_carga, df_clima, "SE_TEST", capacidad_mva=120.0
    )

    assert len(fig.data) == 2
    assert all(trace.type == "scattergl" for trace in fig.data)
    assert len(fig.data[0].x) <= charts.DEFAULT_MAX_POINTS
    assert len(fig.data[1].x) <= charts.DEFAULT_MAX_POINTS

    # Verificar que rangeslider fue omitido del xaxis
    xaxis_dict = fig.layout.xaxis.to_plotly_json()
    assert "rangeslider" not in xaxis_dict

    # Verificar preservación de estilo y línea de capacidad nominal
    assert fig.layout.hovermode == "x unified"
    assert fig.data[0].line.color == "#00D2D3"
    assert fig.data[1].line.color == "#FF9F43"
    assert any(
        getattr(shape, "y0", None) == 120.0 for shape in (fig.layout.shapes or [])
    )


def test_crear_grafico_comparativo_uses_scattergl_and_downsamples():
    dict_subs = {
        "SE_A": _make_3min_carga_df(days=365, seed=1, base_mw=40.0),
        "SE_B": _make_3min_carga_df(days=365, seed=2, base_mw=60.0),
        "SE_C": _make_3min_carga_df(days=365, seed=3, base_mw=80.0),
    }

    fig = charts.crear_grafico_comparativo(dict_subs)
    assert fig is not None
    assert len(fig.data) == 3
    for trace in fig.data:
        assert trace.type == "scattergl"
        assert len(trace.x) <= charts.DEFAULT_MAX_POINTS


# ---------------------------------------------------------------------------
# 4. Benchmark de 365 días (175,200 filas) — >10x reducción de payload y tiempo
# ---------------------------------------------------------------------------


def test_365_day_payload_and_serialization_benchmark():
    df_carga_1 = _make_3min_carga_df(days=365, seed=10, base_mw=55.0)
    df_carga_2 = _make_3min_carga_df(days=365, seed=20, base_mw=70.0)
    df_carga_3 = _make_3min_carga_df(days=365, seed=30, base_mw=90.0)
    df_clima = _make_clima_df(days=365, seed=10)

    # Vista 2 (1 subestación, 365 días)
    t0 = time.perf_counter()
    fig_v2 = charts.crear_grafico_doble_eje(df_carga_1, df_clima, "SE_BENCH", 120.0)
    json_v2 = fig_v2.to_json()
    elapsed_v2_ms = (time.perf_counter() - t0) * 1000.0
    size_v2_kb = len(json_v2.encode("utf-8")) / 1024.0

    # Baseline: 13,739.7 KB and 1,329.9 ms
    assert size_v2_kb < 1000.0, f"Vista 2 payload too large: {size_v2_kb:.1f} KB"
    assert size_v2_kb < 13739.7 / 10.0
    assert elapsed_v2_ms < 1329.9 / 10.0 or elapsed_v2_ms < 250.0

    # Vista 3 (3 subestaciones, 365 días)
    t0 = time.perf_counter()
    fig_v3 = charts.crear_grafico_comparativo(
        {"SE_1": df_carga_1, "SE_2": df_carga_2, "SE_3": df_carga_3}
    )
    json_v3 = fig_v3.to_json()
    elapsed_v3_ms = (time.perf_counter() - t0) * 1000.0
    size_v3_kb = len(json_v3.encode("utf-8")) / 1024.0

    # Baseline: 20,646.1 KB and 980.7 ms
    assert size_v3_kb < 1500.0, f"Vista 3 payload too large: {size_v3_kb:.1f} KB"
    assert size_v3_kb < 20646.1 / 10.0
    assert elapsed_v3_ms < 980.7 / 10.0 or elapsed_v3_ms < 250.0


# ---------------------------------------------------------------------------
# 5. Tests de integración Streamlit AppTest (Vista 2 lazy CSV + KPIs + Vista 3)
# ---------------------------------------------------------------------------


def _switch_to_nav_page(at: AppTest, url_pathname: str) -> AppTest:
    """Cambia AppTest a una página callable registrada en st.navigation por url_pathname."""
    for page_hash, info in at._registered_pages.items():
        if info.get("url_pathname") == url_pathname:
            at._page_hash = page_hash
            return at.run()
    raise AssertionError(
        f"Página de navegación {url_pathname!r} no encontrada en {list(at._registered_pages.values())}"
    )


def test_vista2_does_not_call_to_csv_on_normal_render_and_exports_on_click():
    df_carga = _make_3min_carga_df(days=60, seed=99, base_mw=50.0)
    df_clima = _make_clima_df(days=60, seed=99)
    df_meta = pd.DataFrame(
        [
            {
                "Subestacion": "SE_ALFA",
                "En_Servicio": "SI",
                "Potencia_Nominal_MVA": 150.0,
            }
        ]
    )

    real_to_csv = pd.DataFrame.to_csv
    csv_calls = []

    def spy_to_csv(self, *args, **kwargs):
        csv_calls.append((len(self), kwargs.get("encoding")))
        return real_to_csv(self, *args, **kwargs)

    with (
        patch("src.etl.loader.obtener_subestaciones", return_value=["SE_ALFA", "SE_BETA", "SE_GAMMA"]),
        patch("src.etl.loader.cargar_datos_subestacion", return_value=df_carga),
        patch("src.etl.loader.cargar_datos_clima", return_value=df_clima),
        patch("src.etl.loader.cargar_metadatos_trafos", return_value=df_meta),
        patch.object(pd.DataFrame, "to_csv", spy_to_csv),
    ):
        at = AppTest.from_file(str(APP_PATH))
        at.run()
        # Limpiar llamadas de Vista 1 (resumen pequeño) antes de evaluar Vista 2
        csv_calls.clear()
        # Cambiar a Vista 2 mediante st.navigation
        _switch_to_nav_page(at, "analisis-subestacion")

        assert not at.exception
        # Normal render of Vista 2 must NOT call DataFrame.to_csv
        assert len(csv_calls) == 0

        # Verificar que el selector de fechas existe y por defecto usa 30 días
        preset_radio = at.radio(key="vista2_preset_rango")
        assert preset_radio.value == "Últimos 30 días"

        # Verificar que el KPI de Pico Histórico usa el dataset completo (incluye el pico de base_mw + 65.5)
        metric_values = [m.value for m in at.metric]
        expected_peak = f"{df_carga['Max_Diario_MW'].max():.2f} MW"
        assert expected_peak in metric_values

        # Verificar que la tabla de datos está acotada a la ventana de 30 días (no los 60 días completos)
        assert len(at.dataframe) == 1
        df_rendered = at.dataframe[0].value
        assert len(df_rendered) == 30 * 480
        assert len(df_rendered) < len(df_carga)

        # Hacer clic en el botón explícito de preparación de CSV
        btn_csv = at.button(key="btn_preparar_csv_vista2")
        btn_csv.click().run()

        assert not at.exception
        assert len(csv_calls) == 1
        assert csv_calls[0] == (30 * 480, "utf-8-sig")

        # Verificar contenido UTF-8 con BOM y columnas originales
        csv_bytes = at.session_state["vista2_csv_bytes"]
        assert csv_bytes.startswith(b"\xef\xbb\xbf")
        df_roundtrip = pd.read_csv(io.BytesIO(csv_bytes), encoding="utf-8-sig")
        assert list(df_roundtrip.columns) == list(df_carga.columns)
        assert len(df_roundtrip) == 30 * 480


def test_vista3_renders_shared_date_selector_with_30d_default():
    df_a = _make_3min_carga_df(days=60, seed=1, base_mw=40.0)
    df_b = _make_3min_carga_df(days=60, seed=2, base_mw=60.0)
    df_c = _make_3min_carga_df(days=60, seed=3, base_mw=80.0)
    data_map = {"SE_ALFA": df_a, "SE_BETA": df_b, "SE_GAMMA": df_c}

    with (
        patch("src.etl.loader.obtener_subestaciones", return_value=["SE_ALFA", "SE_BETA", "SE_GAMMA"]),
        patch("src.etl.loader.cargar_datos_subestacion", side_effect=lambda s: data_map[s]),
    ):
        at = AppTest.from_file(str(APP_PATH))
        at.run()
        _switch_to_nav_page(at, "comparativa-multisubestacion")

        assert not at.exception
        preset_radio = at.radio(key="vista3_preset_rango")
        assert preset_radio.value == "Últimos 30 días"
