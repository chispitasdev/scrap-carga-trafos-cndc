from datetime import date
from pathlib import Path
import pandas as pd

from src.etl import loader, procesar_datos, scrap_clima


HOURS_24 = [f"{h:02d}:00" for h in range(1, 25)]


def _write_cndc_excel(path: Path, rows: list[dict]):
    """Creates a minimal CNDC-format .xlsx file matching procesar_excel_a_tidy."""
    header = ["RETIROS (MWh)", "MAXIMA", "HORA"] + HOURS_24
    data_rows = [["BOLETIN DIARIO CNDC"], [], header]
    for row in rows:
        data_rows.append(
            [row["Subestacion"], row["Max_Diario_MW"], row["Hora_Pico_Reg"]]
            + [row["hourly"][h] for h in HOURS_24]
        )
    df = pd.DataFrame(data_rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_excel(path, index=False, header=False, engine="openpyxl")


def _make_day_rows(day_offset: int, substations: list[str]) -> list[dict]:
    rows = []
    for s_idx, sub in enumerate(substations):
        base = 10.0 + s_idx * 5.0 + day_offset * 1.5
        hourly = {
            h: round(base + (i % 6) * 0.8 + (day_offset * 0.25), 3)
            for i, h in enumerate(HOURS_24)
        }
        max_mw = round(max(hourly.values()) + 0.5, 3)
        hora_pico = f"{18 + (day_offset % 4):02d}:00"
        rows.append(
            {
                "Subestacion": sub,
                "Max_Diario_MW": max_mw,
                "Hora_Pico_Reg": hora_pico,
                "hourly": hourly,
            }
        )
    return rows


def _legacy_merge_and_save(
    df_final: pd.DataFrame, csv_dir: Path, parquet_dir: Path
) -> None:
    """Reference implementation of the legacy CSV-primary full-history merge."""
    csv_dir.mkdir(parents=True, exist_ok=True)
    parquet_dir.mkdir(parents=True, exist_ok=True)

    for subestacion, df_new in df_final.groupby("Subestacion"):
        safe_name = str(subestacion).strip()
        df_new_resampled = procesar_datos.resamplear_dataframe(df_new)
        ruta_csv = csv_dir / f"{safe_name}_3min.csv"

        if ruta_csv.exists():
            df_old = pd.read_csv(ruta_csv)
            df_old["Timestamp"] = pd.to_datetime(df_old["Timestamp"])
            df_combined = pd.concat([df_old, df_new_resampled], ignore_index=True)
            df_combined.drop_duplicates(subset=["Timestamp"], keep="last", inplace=True)
            df_combined.sort_values("Timestamp", inplace=True)
        else:
            df_combined = df_new_resampled

        df_combined["Fecha_Real"] = df_combined["Timestamp"].dt.date
        for col in ["Subestacion", "Max_Diario_MW", "Hora_Pico_Reg"]:
            df_combined[col] = df_combined.groupby("Fecha_Real")[col].transform("last")

        df_combined.to_csv(ruta_csv, index=False, encoding="utf-8-sig")

        ruta_parquet = parquet_dir / f"{safe_name}_3min.parquet"
        df_combined["Hora_Real"] = df_combined["Hora_Real"].astype(str)
        df_combined.to_parquet(ruta_parquet, index=False)


def _configure_workspace(monkeypatch, tmp_path: Path, substations: list[str]):
    raw_dir = tmp_path / "data" / "cndc"
    csv_dir = tmp_path / "data" / "SE_Carga_3min"
    parquet_dir = tmp_path / "data" / "SE_Carga_3min_parquet"
    subs_csv = tmp_path / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"

    raw_dir.mkdir(parents=True, exist_ok=True)
    subs_csv.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "Subestacion": substations,
            "Latitud": [-16.5 - i * 0.1 for i in range(len(substations))],
            "Longitud": [-68.1 - i * 0.1 for i in range(len(substations))],
        }
    ).to_csv(subs_csv, index=False)

    monkeypatch.setattr(procesar_datos, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(procesar_datos, "RUTA_DATOS_RAW", raw_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA", csv_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA_PARQUET", parquet_dir)
    monkeypatch.setattr(procesar_datos, "ARCHIVO_SUBESTACIONES", subs_csv)

    return raw_dir, csv_dir, parquet_dir, subs_csv


def test_resamplear_dataframe_single_pass_matches_legacy():
    substations = ["SE_NORTE"]
    rows_d1 = _make_day_rows(0, substations)
    rows_d2 = _make_day_rows(1, substations)

    parts = []
    for fecha_str, rows in [("2025-01-01", rows_d1), ("2025-01-02", rows_d2)]:
        for r in rows:
            for h, mw in r["hourly"].items():
                parts.append(
                    {
                        "Fecha": fecha_str,
                        "Subestacion": r["Subestacion"],
                        "Max_Diario_MW": r["Max_Diario_MW"],
                        "Hora_Pico_Reg": r["Hora_Pico_Reg"],
                        "Hora_Str": h,
                        "MW": mw,
                    }
                )
    df_tidy = procesar_datos.corregir_fechas_y_tipos(pd.DataFrame(parts))

    actual = procesar_datos.resamplear_dataframe(df_tidy.copy())

    # Legacy 3-loop propagation reference
    expected = df_tidy.set_index("Timestamp").sort_index().resample("3min").asfreq()
    expected["MW"] = expected["MW"].interpolate(method="pchip", limit_direction="both")
    expected["Fecha_Real"] = expected.index.date
    for col in ["Subestacion", "Max_Diario_MW", "Hora_Pico_Reg"]:
        expected[col] = expected.groupby("Fecha_Real")[col].transform("last")
    expected.dropna(subset=["Subestacion"], inplace=True)
    expected["Hora_Real"] = expected.index.time
    expected = expected.reset_index()

    pd.testing.assert_frame_equal(actual, expected)


def test_equivalence_with_legacy_pipeline_across_multiday_and_midnight_seam(
    monkeypatch, tmp_path
):
    substations = ["SE_ALFA", "SE_BETA"]
    new_root = tmp_path / "new"
    legacy_csv_dir = tmp_path / "legacy_csv"
    legacy_pq_dir = tmp_path / "legacy_parquet"

    raw_dir, csv_dir, parquet_dir, _ = _configure_workspace(
        monkeypatch, new_root, substations
    )

    # Batch 1: Initial 2 days (2025-01-01, 2025-01-02)
    batch1_parts = []
    for offset, day_str in [(0, "2025-01-01"), (1, "2025-01-02")]:
        xlsx = raw_dir / day_str / f"deener_{day_str}.xlsx"
        _write_cndc_excel(xlsx, _make_day_rows(offset, substations))
        with open(xlsx, "rb") as f:
            batch1_parts.append(
                procesar_datos.procesar_excel_a_tidy(f, day_str, substations)
            )

    procesar_datos.main_procesamiento()
    _legacy_merge_and_save(
        procesar_datos.corregir_fechas_y_tipos(
            pd.concat(batch1_parts, ignore_index=True)
        ),
        legacy_csv_dir,
        legacy_pq_dir,
    )

    # Batch 2: Incremental 1-day update (2025-01-03) crossing midnight 00:00 seam
    day3_xlsx = raw_dir / "2025-01-03" / "deener_2025-01-03.xlsx"
    _write_cndc_excel(day3_xlsx, _make_day_rows(2, substations))
    with open(day3_xlsx, "rb") as f:
        batch2_df = procesar_datos.corregir_fechas_y_tipos(
            procesar_datos.procesar_excel_a_tidy(f, "2025-01-03", substations)
        )

    procesar_datos.main_procesamiento()
    _legacy_merge_and_save(batch2_df, legacy_csv_dir, legacy_pq_dir)

    # Batch 3: Out-of-order backfill (2024-12-31) testing backward 00:00 seam into 2025-01-01
    day0_xlsx = raw_dir / "2024-12-31" / "deener_2024-12-31.xlsx"
    _write_cndc_excel(day0_xlsx, _make_day_rows(5, substations))
    with open(day0_xlsx, "rb") as f:
        batch3_df = procesar_datos.corregir_fechas_y_tipos(
            procesar_datos.procesar_excel_a_tidy(f, "2024-12-31", substations)
        )

    procesar_datos.main_procesamiento()
    _legacy_merge_and_save(batch3_df, legacy_csv_dir, legacy_pq_dir)

    expected_cols = [
        "Timestamp",
        "Subestacion",
        "MW",
        "Max_Diario_MW",
        "Hora_Pico_Reg",
        "Fecha_Real",
        "Hora_Real",
    ]

    for sub in substations:
        df_new = pd.read_parquet(parquet_dir / f"{sub}_3min.parquet")
        df_leg = pd.read_parquet(legacy_pq_dir / f"{sub}_3min.parquet")

        assert list(df_new.columns) == expected_cols
        pd.testing.assert_frame_equal(df_new, df_leg, check_like=False)

        # Explicitly verify midnight 00:00 seam on 2025-01-03 inherited 2025-01-03 metadata
        seam_row = df_new[df_new["Timestamp"] == pd.Timestamp("2025-01-03 00:00:00")]
        day3_mid = df_new[df_new["Timestamp"] == pd.Timestamp("2025-01-03 12:00:00")]
        assert len(seam_row) == 1
        assert seam_row["Max_Diario_MW"].iloc[0] == day3_mid["Max_Diario_MW"].iloc[0]
        assert seam_row["Hora_Pico_Reg"].iloc[0] == day3_mid["Hora_Pico_Reg"].iloc[0]
        assert seam_row["Fecha_Real"].iloc[0] == date(2025, 1, 3)

        # Explicitly verify backfill midnight 00:00 seam on 2025-01-01 inherited 2025-01-01 metadata
        seam_backfill = df_new[
            df_new["Timestamp"] == pd.Timestamp("2025-01-01 00:00:00")
        ]
        day1_mid = df_new[df_new["Timestamp"] == pd.Timestamp("2025-01-01 12:00:00")]
        assert len(seam_backfill) == 1
        assert (
            seam_backfill["Max_Diario_MW"].iloc[0]
            == day1_mid["Max_Diario_MW"].iloc[0]
        )
        assert (
            seam_backfill["Hora_Pico_Reg"].iloc[0]
            == day1_mid["Hora_Pico_Reg"].iloc[0]
        )


def test_default_run_skips_csv_writes_and_verify_parquet(monkeypatch, tmp_path):
    substations = ["SE_ALFA"]
    raw_dir, csv_dir, parquet_dir, _ = _configure_workspace(
        monkeypatch, tmp_path, substations
    )
    _write_cndc_excel(
        raw_dir / "2025-02-01" / "deener_2025-02-01.xlsx",
        _make_day_rows(0, substations),
    )

    verify_calls = []
    monkeypatch.setattr(
        procesar_datos,
        "verificar_consistencia_parquet",
        lambda: verify_calls.append(True),
    )

    procesar_datos.main_procesamiento()

    assert (parquet_dir / "SE_ALFA_3min.parquet").exists()
    assert not csv_dir.exists() or list(csv_dir.glob("*.csv")) == []
    assert verify_calls == []

    # Opt-in CSV export and verify_parquet
    _write_cndc_excel(
        raw_dir / "2025-02-02" / "deener_2025-02-02.xlsx",
        _make_day_rows(1, substations),
    )
    procesar_datos.main_procesamiento(export_csv=True, verify_parquet=True)

    assert (csv_dir / "SE_ALFA_3min.csv").exists()
    assert verify_calls == [True]


def test_legacy_csv_only_workspace_migrates_to_parquet(monkeypatch, tmp_path):
    substations = ["SE_LEGACY"]
    raw_dir, csv_dir, parquet_dir, _ = _configure_workspace(
        monkeypatch, tmp_path, substations
    )

    # Seed legacy CSV for 2025-03-01 without any Parquet file
    day1_xlsx = raw_dir / "2025-03-01" / "deener_2025-03-01.xlsx"
    _write_cndc_excel(day1_xlsx, _make_day_rows(0, substations))
    with open(day1_xlsx, "rb") as f:
        df_d1 = procesar_datos.corregir_fechas_y_tipos(
            procesar_datos.procesar_excel_a_tidy(f, "2025-03-01", substations)
        )
    df_d1_res = procesar_datos.resamplear_dataframe(df_d1)
    csv_dir.mkdir(parents=True, exist_ok=True)
    legacy_csv = csv_dir / "SE_LEGACY_3min.csv"
    df_d1_res.to_csv(legacy_csv, index=False, encoding="utf-8-sig")
    csv_mtime_before = legacy_csv.stat().st_mtime_ns

    # Ingest new day 2025-03-02 in default Parquet-primary mode
    _write_cndc_excel(
        raw_dir / "2025-03-02" / "deener_2025-03-02.xlsx",
        _make_day_rows(1, substations),
    )
    procesar_datos.main_procesamiento()

    pq_file = parquet_dir / "SE_LEGACY_3min.parquet"
    assert pq_file.exists()
    df_out = pd.read_parquet(pq_file)
    assert df_out["Timestamp"].min() == pd.Timestamp("2025-03-01 01:00:00")
    assert df_out["Timestamp"].max() == pd.Timestamp("2025-03-03 00:00:00")

    # Seam at 2025-03-02 00:00 must inherit 2025-03-02 metadata
    seam = df_out[df_out["Timestamp"] == pd.Timestamp("2025-03-02 00:00:00")]
    mid = df_out[df_out["Timestamp"] == pd.Timestamp("2025-03-02 12:00:00")]
    assert seam["Max_Diario_MW"].iloc[0] == mid["Max_Diario_MW"].iloc[0]
    assert seam["Hora_Pico_Reg"].iloc[0] == mid["Hora_Pico_Reg"].iloc[0]

    # Legacy CSV was not rewritten in default mode
    assert legacy_csv.stat().st_mtime_ns == csv_mtime_before


def test_obtener_ultima_fecha_procesada_reads_parquet_without_csv(
    monkeypatch, tmp_path
):
    substations = ["SE_SOLO_PQ"]
    raw_dir, csv_dir, parquet_dir, _ = _configure_workspace(
        monkeypatch, tmp_path, substations
    )
    _write_cndc_excel(
        raw_dir / "2025-04-10" / "deener_2025-04-10.xlsx",
        _make_day_rows(0, substations),
    )

    procesar_datos.main_procesamiento()

    assert not csv_dir.exists()
    ultima = procesar_datos.obtener_ultima_fecha_procesada()
    # 2025-04-10 24:00 maps to 2025-04-11 00:00:00
    assert ultima == pd.Timestamp("2025-04-11 00:00:00")


def test_obtener_ultima_fecha_procesada_falls_back_to_csv(monkeypatch, tmp_path):
    substations = ["SE_SOLO_CSV"]
    _, csv_dir, parquet_dir, _ = _configure_workspace(
        monkeypatch, tmp_path, substations
    )
    csv_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(
                ["2025-06-01 01:00:00", "2025-06-02 00:00:00"]
            )
        }
    ).to_csv(csv_dir / "SE_SOLO_CSV_3min.csv", index=False)

    assert not parquet_dir.exists()
    assert procesar_datos.obtener_ultima_fecha_procesada() == pd.Timestamp(
        "2025-06-02 00:00:00"
    )


def test_parse_args_defaults_and_opt_in_flags(monkeypatch):
    monkeypatch.setattr("sys.argv", ["procesar_datos.py"])
    defaults = procesar_datos._parse_args()
    assert defaults.export_csv is False
    assert defaults.verify_parquet is False

    monkeypatch.setattr(
        "sys.argv", ["procesar_datos.py", "--export-csv", "--verify-parquet"]
    )
    enabled = procesar_datos._parse_args()
    assert enabled.export_csv is True
    assert enabled.verify_parquet is True


def test_downstream_loader_and_scrap_clima_compatibility(monkeypatch, tmp_path):
    substations = ["SE_ALFA", "SE_BETA"]
    raw_dir, _, parquet_dir, subs_csv = _configure_workspace(
        monkeypatch, tmp_path, substations
    )
    _write_cndc_excel(
        raw_dir / "2025-05-01" / "deener_2025-05-01.xlsx",
        _make_day_rows(0, substations),
    )
    _write_cndc_excel(
        raw_dir / "2025-05-02" / "deener_2025-05-02.xlsx",
        _make_day_rows(1, substations),
    )

    procesar_datos.main_procesamiento()

    import streamlit as st

    st.cache_data.clear()
    monkeypatch.setattr(loader, "RUTA_DATOS", parquet_dir)
    monkeypatch.setattr(loader, "RUTA_COORDENADAS", subs_csv)
    monkeypatch.setattr(scrap_clima, "RUTA_CARGA_PARQUET", parquet_dir)

    subs = loader.obtener_subestaciones()
    assert subs == ["SE_ALFA", "SE_BETA"]

    df_alfa = loader.cargar_datos_subestacion("SE_ALFA")
    assert df_alfa is not None and not df_alfa.empty
    assert list(df_alfa.columns) == [
        "Timestamp",
        "Subestacion",
        "MW",
        "Max_Diario_MW",
        "Hora_Pico_Reg",
        "Fecha_Real",
        "Hora_Real",
    ]
    assert pd.api.types.is_string_dtype(df_alfa["Hora_Real"])

    df_resumen = loader.cargar_resumen_sistema()
    assert df_resumen is not None
    assert len(df_resumen) == 2
    assert set(df_resumen["Subestacion"]) == {"SE_ALFA", "SE_BETA"}

    min_date, max_date = scrap_clima.obtener_rango_fechas("SE_ALFA")
    assert min_date == date(2025, 5, 1)
    assert max_date == date(2025, 5, 2)
