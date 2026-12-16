from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from src.ui import charts


@pytest.fixture
def df_resumen_muestra():
    return pd.DataFrame(
        [
            {
                "Subestacion": "Mazocruz",
                "Ultimo_MW": 42.5,
                "Pico_Historico_MW": 68.4,
                "Ultimo_Registro": pd.Timestamp("2026-03-10 18:30:00"),
                "Latitud": -16.5123,
                "Longitud": -68.1456,
            },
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
                "Subestacion": "SinCoord",
                "Ultimo_MW": 10.0,
                "Pico_Historico_MW": 15.0,
                "Ultimo_Registro": pd.Timestamp("2026-03-10 18:30:00"),
                "Latitud": None,
                "Longitud": None,
            },
        ]
    )


@pytest.fixture
def df_carga_muestra():
    timestamps = pd.date_range("2026-03-01 00:00:00", periods=6, freq="12h")
    return pd.DataFrame(
        {
            "Timestamp": timestamps,
            "Subestacion": ["Kenko"] * 6,
            "MW": [30.0, 45.5, 52.0, 61.25, 48.0, 39.5],
            "Max_Diario_MW": [45.5, 45.5, 61.25, 61.25, 48.0, 48.0],
            "Hora_Pico_Reg": ["12:00", "12:00", "12:00", "12:00", "00:00", "00:00"],
            "Fecha_Real": [ts.date() for ts in timestamps],
        }
    )


@pytest.fixture
def df_clima_muestra():
    timestamps = pd.date_range("2026-03-01 00:00:00", periods=6, freq="12h")
    return pd.DataFrame(
        {
            "Timestamp": timestamps,
            "Temperatura_C": [10.2, 18.4, 9.8, 19.6, 11.0, 17.5],
            "Subestacion": ["Kenko"] * 6,
        }
    )


def test_dataframe_to_markdown_table_formats_values_and_escapes():
    df = pd.DataFrame(
        {
            "Subestación": ["A|B", "C"],
            "Latitud": [-16.51234, None],
            "Demanda (MW)": [45.5, 12.0],
            "Temperatura (°C)": [18.45, float("nan")],
        }
    )
    md = charts.dataframe_to_markdown_table(df)
    assert "| Subestación | Latitud | Demanda (MW) | Temperatura (°C) |" in md
    assert "| A\\|B | -16.5123 | 45.50 | 18.4 |" in md
    assert "| C | N/D | 12.00 | N/D |" in md


def test_filtrar_dataframe_por_fechas_inclusive(df_carga_muestra):
    filtrado = charts.filtrar_dataframe_por_fechas(
        df_carga_muestra, date(2026, 3, 2), date(2026, 3, 2)
    )
    assert len(filtrado) == 2
    assert set(pd.to_datetime(filtrado["Timestamp"]).dt.date) == {date(2026, 3, 2)}


def test_combinar_carga_clima_capacidad_aligns_columns(
    df_carga_muestra, df_clima_muestra
):
    combinado = charts.combinar_carga_clima_capacidad(
        df_carga_muestra, df_clima_muestra, capacidad_mva=75.0
    )
    assert list(combinado.columns[:4]) == [
        "Timestamp",
        "MW",
        "Temperatura_C",
        "Capacidad_Nominal_MVA",
    ]
    assert len(combinado) == len(df_carga_muestra)
    assert combinado["Temperatura_C"].iloc[3] == pytest.approx(19.6)
    assert (combinado["Capacidad_Nominal_MVA"] == 75.0).all()


def test_combinar_carga_clima_capacidad_without_clima_or_capacity(df_carga_muestra):
    combinado = charts.combinar_carga_clima_capacidad(
        df_carga_muestra, None, capacidad_mva=0
    )
    assert combinado["Temperatura_C"].isna().all()
    assert combinado["Capacidad_Nominal_MVA"].isna().all()


def test_preparar_datos_accesibles_mapa(df_resumen_muestra):
    resumen, desc, tabla = charts.preparar_datos_accesibles_mapa(df_resumen_muestra)
    assert "3 subestaciones georreferenciadas" in resumen
    assert "Guaracachi" in resumen
    assert "112.75 MW" in resumen
    assert "Mapa de dispersión geográfica" in desc
    assert list(tabla.columns[:5]) == [
        "Subestación",
        "Latitud",
        "Longitud",
        "Última Carga (MW)",
        "Pico Histórico (MW)",
    ]
    assert len(tabla) == 3
    assert tabla.iloc[0]["Subestación"] == "Guaracachi"


def test_preparar_datos_accesibles_top(df_resumen_muestra):
    resumen, desc, tabla = charts.preparar_datos_accesibles_top(
        df_resumen_muestra, top_n=2
    )
    assert "Ranking de las 2 subestaciones" in resumen
    assert "Guaracachi" in resumen
    assert "Kenko" in resumen
    assert "barras horizontales" in desc
    assert list(tabla["Posición"]) == [1, 2]
    assert list(tabla["Subestación"]) == ["Guaracachi", "Kenko"]


def test_preparar_datos_accesibles_doble_eje(df_carga_muestra, df_clima_muestra):
    combinado = charts.combinar_carga_clima_capacidad(
        df_carga_muestra, df_clima_muestra, capacidad_mva=50.0
    )
    resumen, desc, tabla = charts.preparar_datos_accesibles_doble_eje(
        combinado, "Kenko", capacidad_mva=50.0
    )
    assert "6 registros" in resumen
    assert "30.00 MW" in resumen
    assert "61.25 MW" in resumen
    assert "2026-03-02 12:00" in resumen
    assert "9.8 °C" in resumen
    assert "19.6 °C" in resumen
    assert "50.00 MVA" in resumen
    assert "supera la capacidad nominal" in resumen
    assert "doble eje temporal" in desc
    assert list(tabla.columns) == [
        "Fecha/Hora",
        "Demanda (MW)",
        "Temperatura (°C)",
        "Capacidad Nominal (MVA)",
    ]


def test_preparar_datos_accesibles_comparativo(df_carga_muestra):
    df_otra = df_carga_muestra.copy()
    df_otra["MW"] = df_otra["MW"] * 1.5
    df_otra["Subestacion"] = "Guaracachi"

    resumen, desc, tabla_resumen, tabla_alineada = (
        charts.preparar_datos_accesibles_comparativo(
            {"Kenko": df_carga_muestra, "Guaracachi": df_otra}
        )
    )
    assert "Comparativa de 2 subestaciones" in resumen
    assert "6 marcas temporales alineadas" in resumen
    assert "Guaracachi" in resumen
    assert "91.88 MW" in resumen
    assert "tabla resumen comparativa" in desc
    assert len(tabla_resumen) == 2
    assert tabla_resumen.iloc[0]["Subestación"] == "Guaracachi"
    assert list(tabla_alineada.columns) == [
        "Fecha/Hora",
        "Kenko (MW)",
        "Guaracachi (MW)",
    ]
    assert len(tabla_alineada) == 6


def test_crear_grafico_doble_eje_respects_series_flags(
    df_carga_muestra, df_clima_muestra
):
    fig_all = charts.crear_grafico_doble_eje(
        df_carga_muestra,
        df_clima_muestra,
        "Kenko",
        capacidad_mva=75.0,
        mostrar_demanda=True,
        mostrar_temperatura=True,
        mostrar_capacidad=True,
    )
    assert len(fig_all.data) == 2
    assert len(fig_all.layout.shapes) == 1

    fig_only_temp = charts.crear_grafico_doble_eje(
        df_carga_muestra,
        df_clima_muestra,
        "Kenko",
        capacidad_mva=75.0,
        mostrar_demanda=False,
        mostrar_temperatura=True,
        mostrar_capacidad=False,
    )
    assert len(fig_only_temp.data) == 1
    assert fig_only_temp.data[0].name == "Temperatura (°C)"
    assert len(fig_only_temp.layout.shapes) == 0


def test_render_accessible_chart_renders_summary_table_and_csv(monkeypatch):
    mock_st = MagicMock()
    expander_ctx = MagicMock()
    expander_ctx.__enter__.return_value = None
    expander_ctx.__exit__.return_value = None
    mock_st.expander.return_value = expander_ctx
    mock_st.number_input.return_value = 1

    mock_locale = MagicMock()
    monkeypatch.setattr(charts, "st", mock_st)
    monkeypatch.setattr(charts, "ensure_spanish_plotly_locale", mock_locale)

    df_small = pd.DataFrame({"Subestación": ["Kenko"], "Pico Histórico (MW)": [89.2]})
    fake_fig = object()

    charts.render_accessible_chart(
        fig=fake_fig,
        title="Top 10",
        summary="Resumen de prueba.",
        data_df=df_small,
        csv_filename="top10.csv",
        key_prefix="test_top10",
        long_description="Descripción larga.",
        compact_table=True,
    )

    mock_locale.assert_called_once()
    mock_st.plotly_chart.assert_called_once_with(
        fake_fig,
        use_container_width=True,
        config=charts.DEFAULT_PLOTLY_CONFIG,
        key="test_top10_plotly",
    )
    mock_st.expander.assert_called_once()
    mock_st.download_button.assert_called_once()
    dl_kwargs = mock_st.download_button.call_args.kwargs
    assert dl_kwargs["file_name"] == "top10.csv"
    assert dl_kwargs["key"] == "test_top10_csv"
    assert "Kenko" in dl_kwargs["data"]

    md_calls = [call.args[0] for call in mock_st.markdown.call_args_list]
    assert any("Resumen accesible — Top 10" in c for c in md_calls)
    mock_st.table.assert_called_once()
    rendered_df = mock_st.table.call_args.args[0]
    assert list(rendered_df.columns) == ["Subestación", "Pico Histórico (MW)"]
    assert rendered_df.iloc[0]["Subestación"] == "Kenko"
    assert rendered_df.iloc[0]["Pico Histórico (MW)"] == "89.20"


def test_render_accessible_chart_paginates_large_tables(monkeypatch):
    mock_st = MagicMock()
    expander_ctx = MagicMock()
    expander_ctx.__enter__.return_value = None
    expander_ctx.__exit__.return_value = None
    mock_st.expander.return_value = expander_ctx
    mock_st.number_input.return_value = 2

    monkeypatch.setattr(charts, "st", mock_st)
    monkeypatch.setattr(charts, "ensure_spanish_plotly_locale", MagicMock())

    df_large = pd.DataFrame({"Indice": list(range(1, 121)), "MW": [10.0] * 120})
    charts.render_accessible_chart(
        fig=object(),
        title="Curva",
        summary="120 registros.",
        data_df=df_large,
        csv_filename="curva.csv",
        key_prefix="test_large",
        page_size=50,
    )

    mock_st.number_input.assert_called_once()
    assert mock_st.number_input.call_args.kwargs["max_value"] == 3
    caption_text = mock_st.caption.call_args.args[0]
    assert "51 a 100 de 120" in caption_text


def test_app_uses_render_accessible_chart_for_all_four_charts():
    app_source = Path(__file__).resolve().parents[1].joinpath("app.py").read_text(
        encoding="utf-8"
    )
    assert "st.plotly_chart" not in app_source
    assert app_source.count("charts.render_accessible_chart(") == 4
