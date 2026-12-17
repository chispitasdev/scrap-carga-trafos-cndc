import csv
from datetime import date, time
import io
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.etl import csv_utils, procesar_datos, scrap_clima
from src.ui import charts

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
HOURS_24 = [f"{h:02d}:00" for h in range(1, 25)]
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _build_cndc_workbook(path: Path, rows: list[dict]) -> None:
    """Create a CNDC-format .xlsx workbook with explicit string data_type for strings."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["RETIROS (MWh)", "MAXIMA", "HORA"] + HOURS_24)
    for row_idx, row in enumerate(rows, start=2):
        values = [row["Subestacion"], row["Max_Diario_MW"], row["Hora_Pico_Reg"]] + [
            row["hourly"][h] for h in HOURS_24
        ]
        for col_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.value = val
            if isinstance(val, str):
                cell.data_type = "s"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def _hourly_values(base: float = 20.0) -> dict[str, float]:
    return {h: round(base + (i % 6) * 1.25, 2) for i, h in enumerate(HOURS_24)}


# ---------------------------------------------------------------------------
# 1. Unit tests for src/etl/csv_utils.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("=1+1", "'=1+1"),
        ("+1+1", "'+1+1"),
        ("-1+1", "'-1+1"),
        ("@SUM(1,1)", "'@SUM(1,1)"),
        ("\t=1+1", "'\t=1+1"),
        ("\r=1+1", "'\r=1+1"),
        (" =1+1", "' =1+1"),
        ("   +cmd|' /C calc'!A0", "'   +cmd|' /C calc'!A0"),
        ("\n-1+1", "'\n-1+1"),
        ("Kenko", "Kenko"),
        ("19:30", "19:30"),
        ("", ""),
        ("   ", "   "),
    ],
)
def test_sanitizar_celda_csv_escapes_formula_prefixes_and_whitespace_bypasses(
    raw, expected
):
    assert csv_utils.sanitizar_celda_csv(raw) == expected


@pytest.mark.parametrize(
    "val",
    [-16.5123, -68.1456, -5, 0, 42.5, None, float("nan"), date(2025, 1, 1), time(19, 30)],
)
def test_sanitizar_celda_csv_preserves_non_string_values(val):
    result = csv_utils.sanitizar_celda_csv(val)
    if isinstance(val, float) and pd.isna(val):
        assert pd.isna(result)
    else:
        assert result == val


def test_sanitizar_dataframe_csv_preserves_negative_numerics_and_does_not_mutate():
    df = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(["2025-01-01 01:00:00", "2025-01-01 02:00:00"]),
            "Subestacion": ["=1+1", " =cmd"],
            "Hora_Pico_Reg": ["+1+1", "19:30"],
            "Temperatura_C": [-4.5, -12.3],
            "Latitud": [-16.5123, -17.7833],
            "MW": [45.2, 50.1],
        }
    )
    original_snapshot = df.copy(deep=True)

    csv_text = csv_utils.exportar_df_a_csv(df)

    # Original DataFrame must remain untouched
    pd.testing.assert_frame_equal(df, original_snapshot)

    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert rows[0]["Subestacion"] == "'=1+1"
    assert rows[1]["Subestacion"] == "' =cmd"
    assert rows[0]["Hora_Pico_Reg"] == "'+1+1"
    assert rows[1]["Hora_Pico_Reg"] == "19:30"
    # Negative numeric values must NOT be quoted with a leading single quote
    assert rows[0]["Temperatura_C"] == "-4.5"
    assert rows[1]["Temperatura_C"] == "-12.3"
    assert rows[0]["Latitud"] == "-16.5123"
    assert rows[0]["Timestamp"] == "2025-01-01 01:00:00"


# ---------------------------------------------------------------------------
# 2. Unit tests for ETL validation in procesar_datos.corregir_fechas_y_tipos
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    ["=1+1", "+1+1", "-1+1", "@SUM(1,1)", "\t=1+1", "\r=1+1", " =1+1", "25:00", "abc"],
)
def test_corregir_fechas_y_tipos_rejects_malicious_hora_and_max_diario(payload):
    df = pd.DataFrame(
        {
            "Fecha": ["2025-01-01", "2025-01-01"],
            "Subestacion": ["SubPrueba", "SubPrueba"],
            "Max_Diario_MW": [payload, 45.5],
            "Hora_Pico_Reg": [payload, "19:30"],
            "Hora_Str": ["01:00", "02:00"],
            "MW": [10.0, 20.0],
        }
    )

    result = procesar_datos.corregir_fechas_y_tipos(df)

    assert pd.isna(result["Max_Diario_MW"].iloc[0])
    assert result["Max_Diario_MW"].iloc[1] == pytest.approx(45.5)
    assert result["Hora_Pico_Reg"].iloc[0] == ""
    assert result["Hora_Pico_Reg"].iloc[1] == "19:30"


def test_corregir_fechas_y_tipos_accepts_valid_time_formats():
    df = pd.DataFrame(
        {
            "Fecha": ["2025-01-01"] * 4,
            "Subestacion": ["SubPrueba"] * 4,
            "Max_Diario_MW": [10.0, 20.0, 30.0, 40.0],
            "Hora_Pico_Reg": ["19:30", "08:05:12", "24:00", time(21, 15, 0)],
            "Hora_Str": ["01:00", "02:00", "03:00", "24:00"],
            "MW": [10.0, 20.0, 30.0, 40.0],
        }
    )

    result = procesar_datos.corregir_fechas_y_tipos(df)

    assert list(result["Hora_Pico_Reg"]) == ["19:30", "08:05:12", "24:00", "21:15:00"]
    assert pd.api.types.is_numeric_dtype(result["Max_Diario_MW"])


# ---------------------------------------------------------------------------
# 3. End-to-end ETL + app.py AppTest regression proof
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("formula_val", ["=1+1", "+1+1", "-1+1", "@SUM(1,1)"])
def test_end_to_end_excel_formula_neutralized_in_disk_csv_and_app_download(
    monkeypatch, tmp_path, formula_val
):
    raw_dir = tmp_path / "data" / "cndc"
    csv_dir = tmp_path / "data" / "SE_Carga_3min"
    parquet_dir = tmp_path / "data" / "SE_Carga_3min_parquet"
    subs_csv = tmp_path / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"

    subs_csv.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "Subestacion": ["SubPrueba", formula_val],
            "Latitud": [-16.5, -17.0],
            "Longitud": [-68.1, -66.0],
        }
    ).to_csv(subs_csv, index=False)

    monkeypatch.setattr(procesar_datos, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(procesar_datos, "RUTA_DATOS_RAW", raw_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA", csv_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA_PARQUET", parquet_dir)
    monkeypatch.setattr(procesar_datos, "ARCHIVO_SUBESTACIONES", subs_csv)

    xlsx_path = raw_dir / "2025-01-10" / "boletin_2025-01-10.xlsx"
    _build_cndc_workbook(
        xlsx_path,
        [
            {
                "Subestacion": "SubPrueba",
                "Max_Diario_MW": 42.5,
                "Hora_Pico_Reg": formula_val,
                "hourly": _hourly_values(20.0),
            },
            {
                "Subestacion": formula_val,
                "Max_Diario_MW": 35.0,
                "Hora_Pico_Reg": "19:30",
                "hourly": _hourly_values(15.0),
            },
        ],
    )

    procesar_datos.main_procesamiento(export_csv=True)

    # 1. Verify disk CSV for SubPrueba (malicious HORA rejected)
    disk_csv_sub = csv_dir / "SubPrueba_3min.csv"
    assert disk_csv_sub.exists()
    with open(disk_csv_sub, "r", encoding="utf-8-sig", newline="") as fh:
        disk_rows = list(csv.DictReader(fh))
    assert disk_rows
    disk_hora_values = [r["Hora_Pico_Reg"] for r in disk_rows]
    assert not any(v.startswith(FORMULA_PREFIXES) for v in disk_hora_values)

    # 2. Verify disk CSV for formula-named substation (neutralized with leading quote)
    other_csvs = [p for p in csv_dir.glob("*_3min.csv") if p != disk_csv_sub]
    assert len(other_csvs) == 1
    with open(other_csvs[0], "r", encoding="utf-8-sig", newline="") as fh:
        other_rows = list(csv.DictReader(fh))
    assert other_rows
    assert all(r["Subestacion"] == f"'{formula_val}" for r in other_rows)
    assert all(r["Hora_Pico_Reg"] == "19:30" for r in other_rows)

    # 3. Verify app.py Substation view download CSV bytes
    df_carga = pd.read_parquet(parquet_dir / "SubPrueba_3min.parquet")
    with (
        patch("src.etl.loader.obtener_subestaciones", return_value=["SubPrueba"]),
        patch("src.etl.loader.cargar_datos_subestacion", return_value=df_carga),
        patch("src.etl.loader.cargar_datos_clima", return_value=None),
        patch("src.etl.loader.cargar_metadatos_trafos", return_value=None),
    ):
        at = AppTest.from_file(str(APP_PATH))
        at.run()
        at.sidebar.radio[0].set_value("⚡ Análisis por Subestación").run()
        assert not at.exception
        at.button(key="btn_preparar_csv_vista2").click().run()
        assert not at.exception

        csv_bytes = at.session_state["vista2_csv_bytes"]
        assert csv_bytes.startswith(b"\xef\xbb\xbf")
        app_rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
        app_hora_values = [r["Hora_Pico_Reg"] for r in app_rows]
        assert not any(v.startswith(FORMULA_PREFIXES) for v in app_hora_values)


def test_app_download_neutralizes_legacy_poisoned_parquet():
    """Previously cached Parquet files with unescaped formula strings are neutralized at download."""
    timestamps = pd.date_range("2025-01-01 00:00:00", periods=4, freq="3min")
    df_poisoned = pd.DataFrame(
        {
            "Timestamp": timestamps,
            "Subestacion": ["=1+1", "+1+1", " -1+1", "@SUM(1,1)"],
            "MW": [10.0, 20.0, 30.0, 40.0],
            "Max_Diario_MW": [40.0, 40.0, 40.0, 40.0],
            "Hora_Pico_Reg": ["=1+1", "+1+1", " =cmd", "19:30"],
            "Fecha_Real": [ts.date() for ts in timestamps],
            "Hora_Real": [ts.strftime("%H:%M:%S") for ts in timestamps],
        }
    )

    with (
        patch("src.etl.loader.obtener_subestaciones", return_value=["SubPoison"]),
        patch("src.etl.loader.cargar_datos_subestacion", return_value=df_poisoned),
        patch("src.etl.loader.cargar_datos_clima", return_value=None),
        patch("src.etl.loader.cargar_metadatos_trafos", return_value=None),
    ):
        at = AppTest.from_file(str(APP_PATH))
        at.run()
        at.sidebar.radio[0].set_value("⚡ Análisis por Subestación").run()
        assert not at.exception
        at.button(key="btn_preparar_csv_vista2").click().run()
        assert not at.exception

        csv_bytes = at.session_state["vista2_csv_bytes"]
        rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
        assert [r["Subestacion"] for r in rows] == [
            "'=1+1",
            "'+1+1",
            "' -1+1",
            "'@SUM(1,1)",
        ]
        assert [r["Hora_Pico_Reg"] for r in rows] == [
            "'=1+1",
            "'+1+1",
            "' =cmd",
            "19:30",
        ]
        # Verify numeric MW values were not quoted
        assert [r["MW"] for r in rows] == ["10.0", "20.0", "30.0", "40.0"]


# ---------------------------------------------------------------------------
# 4. Climate scraper and accessible chart CSV export tests
# ---------------------------------------------------------------------------


def test_scrap_clima_csv_neutralizes_substation_and_preserves_negative_temp(
    monkeypatch, tmp_path
):
    carga_dir = tmp_path / "SE_Carga_3min_parquet"
    clima_pq_dir = tmp_path / "SE_Clima_3min_parquet"
    clima_csv_dir = tmp_path / "SE_Clima_3min"
    carga_dir.mkdir(parents=True, exist_ok=True)
    clima_pq_dir.mkdir(parents=True, exist_ok=True)
    clima_csv_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(scrap_clima, "RUTA_CARGA_PARQUET", carga_dir)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_PARQUET", clima_pq_dir)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_CSV", clima_csv_dir)

    df_horario = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(
                ["2025-07-01 00:00:00", "2025-07-01 01:00:00"]
            ),
            "Temperatura_C": [-3.5, -1.5],
        }
    )
    monkeypatch.setattr(
        scrap_clima, "descargar_clima", lambda lat, lon, s, e: df_horario.copy()
    )

    scrap_clima.procesar_clima_subestacion("=1+1", -16.5, -68.1)

    csv_files = list(clima_csv_dir.glob("*_clima.csv"))
    assert len(csv_files) == 1
    with open(csv_files[0], "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows
    assert all(r["Subestacion"] == "'=1+1" for r in rows)
    assert rows[0]["Temperatura_C"] == "-3.5"
    assert not rows[0]["Temperatura_C"].startswith("'")

    # Parquet retains numeric Temperatura_C
    pq_files = list(clima_pq_dir.glob("*_clima.parquet"))
    df_pq = pd.read_parquet(pq_files[0])
    assert pd.api.types.is_numeric_dtype(df_pq["Temperatura_C"])
    assert df_pq["Temperatura_C"].iloc[0] == pytest.approx(-3.5)


def test_render_accessible_chart_csv_neutralizes_formulas(monkeypatch):
    mock_st = MagicMock()
    expander_ctx = MagicMock()
    expander_ctx.__enter__.return_value = None
    expander_ctx.__exit__.return_value = None
    mock_st.expander.return_value = expander_ctx
    monkeypatch.setattr(charts, "st", mock_st)
    monkeypatch.setattr(charts, "ensure_spanish_plotly_locale", MagicMock())

    df_mal = pd.DataFrame(
        {
            "Subestación": ["=1+1", " -cmd"],
            "Latitud": [-16.5, -17.2],
        }
    )

    charts.render_accessible_chart(
        fig=object(),
        title="Mapa",
        summary="Resumen",
        data_df=df_mal,
        csv_filename="mapa.csv",
        key_prefix="test_csv_inj",
        lazy_csv=False,
    )

    _, kwargs = mock_st.download_button.call_args
    rows = list(csv.DictReader(io.StringIO(kwargs["data"])))
    assert rows[0]["Subestación"] == "'=1+1"
    assert rows[1]["Subestación"] == "' -cmd"
    assert rows[0]["Latitud"] == "-16.5"
