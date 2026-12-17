import time
from datetime import date, time as dt_time
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.etl import loader


def _make_substation_df(
    sub_name: str,
    timestamps: list[str],
    mw_values: list[float],
    max_diario_values: list[float],
) -> pd.DataFrame:
    ts = pd.to_datetime(timestamps)
    return pd.DataFrame(
        {
            "Timestamp": ts,
            "Subestacion": [sub_name] * len(ts),
            "MW": pd.Series(mw_values, dtype="float64"),
            "Max_Diario_MW": pd.Series(max_diario_values, dtype="float64"),
            "Hora_Pico_Reg": ["19:00"] * len(ts),
            "Fecha_Real": [t.date() for t in ts],
            "Hora_Real": [t.time() for t in ts],
        }
    )


def _reference_cargar_resumen_sistema(ruta_datos, df_coords) -> pd.DataFrame | None:
    """Reference implementation matching the original full-DataFrame behavior."""
    archivos = sorted(ruta_datos.glob("*_3min.parquet"))
    resumen = []
    for archivo in archivos:
        sub = archivo.name.replace("_3min.parquet", "")
        df_carga = pd.read_parquet(archivo)
        if df_carga is not None and not df_carga.empty:
            ultimo_mw = df_carga.iloc[-1]["MW"]
            max_pico = df_carga["Max_Diario_MW"].max()
            ultimo_ts = df_carga["Timestamp"].max()

            lat, lon = None, None
            if df_coords is not None and not df_coords.empty:
                match = df_coords[df_coords["Subestacion"] == sub]
                if not match.empty:
                    lat = match.iloc[0]["Latitud"]
                    lon = match.iloc[0]["Longitud"]

            resumen.append(
                {
                    "Subestacion": sub,
                    "Ultimo_MW": round(ultimo_mw, 2),
                    "Pico_Historico_MW": round(max_pico, 2),
                    "Ultimo_Registro": ultimo_ts,
                    "Latitud": lat,
                    "Longitud": lon,
                }
            )
    if resumen:
        return pd.DataFrame(resumen)
    return None


def _setup_loader_env(tmp_path, monkeypatch, coords_df: pd.DataFrame | None = None):
    ruta_datos = tmp_path / "SE_Carga_3min_parquet"
    ruta_coords = tmp_path / "subestacion_con_coordenadas.csv"
    ruta_datos.mkdir(parents=True, exist_ok=True)

    if coords_df is not None:
        coords_df.to_csv(ruta_coords, index=False)

    monkeypatch.setattr(loader, "RUTA_DATOS", ruta_datos)
    monkeypatch.setattr(loader, "RUTA_COORDENADAS", ruta_coords)
    loader.obtener_subestaciones.clear()
    loader.cargar_datos_subestacion.clear()
    loader.cargar_coordenadas_subestaciones.clear()
    loader.cargar_resumen_sistema.clear()
    return ruta_datos, ruta_coords


def _write_multi_row_group_parquet(path, df: pd.DataFrame, row_group_size: int, **kwargs):
    table = pa.Table.from_pandas(df, preserve_index=False)
    pq.write_table(table, path, row_group_size=row_group_size, **kwargs)


def test_overview_matches_full_read_multi_row_groups_empty_and_missing_coords(
    tmp_path, monkeypatch
):
    coords_df = pd.DataFrame(
        [
            {"Subestacion": "SE_ALFA", "Latitud": -17.39, "Longitud": -66.15},
            # Duplicate entry to verify first-row semantics are preserved
            {"Subestacion": "SE_ALFA", "Latitud": -99.99, "Longitud": -99.99},
            {"Subestacion": "SE_BETA", "Latitud": -16.50, "Longitud": -68.15},
            # SE_GAMMA intentionally missing from coordinates
        ]
    )
    ruta_datos, _ = _setup_loader_env(tmp_path, monkeypatch, coords_df=coords_df)

    # SE_ALFA: 3 row groups; max Max_Diario_MW is in RG 0, max Timestamp in RG 1, final MW in RG 2
    df_alfa = _make_substation_df(
        "SE_ALFA",
        [
            "2025-01-01 00:00:00",
            "2025-01-01 00:03:00",
            "2025-01-03 18:00:00",
            "2025-01-03 18:03:00",
            "2025-01-02 12:00:00",
            "2025-01-02 12:03:00",
        ],
        [10.111, 20.222, 30.333, 40.444, 50.555, 61.678],
        [99.987, 80.0, 75.5, 70.0, 65.0, 62.0],
    )
    _write_multi_row_group_parquet(ruta_datos / "SE_ALFA_3min.parquet", df_alfa, row_group_size=2)
    assert pq.ParquetFile(ruta_datos / "SE_ALFA_3min.parquet").metadata.num_row_groups == 3

    # SE_BETA: standard multi-row-group increasing timestamps
    df_beta = _make_substation_df(
        "SE_BETA",
        [
            "2025-02-01 01:00:00",
            "2025-02-01 01:03:00",
            "2025-02-01 01:06:00",
            "2025-02-01 01:09:00",
        ],
        [12.345, 15.678, 18.901, 22.346],
        [15.0, 19.0, 25.432, 25.432],
    )
    _write_multi_row_group_parquet(ruta_datos / "SE_BETA_3min.parquet", df_beta, row_group_size=2)

    # SE_GAMMA: missing coordinates
    df_gamma = _make_substation_df(
        "SE_GAMMA",
        ["2025-03-01 10:00:00", "2025-03-01 10:03:00"],
        [5.1, 7.894],
        [8.555, 8.555],
    )
    df_gamma.to_parquet(ruta_datos / "SE_GAMMA_3min.parquet", index=False)

    # SE_EMPTY: 0-row Parquet file must be skipped
    df_empty = _make_substation_df("SE_EMPTY", [], [], [])
    df_empty.to_parquet(ruta_datos / "SE_EMPTY_3min.parquet", index=False)

    actual = loader.cargar_resumen_sistema()
    expected = _reference_cargar_resumen_sistema(ruta_datos, coords_df)

    assert actual is not None
    assert expected is not None
    assert list(actual.columns) == [
        "Subestacion",
        "Ultimo_MW",
        "Pico_Historico_MW",
        "Ultimo_Registro",
        "Latitud",
        "Longitud",
    ]
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False)
    assert all(isinstance(ts, pd.Timestamp) for ts in actual["Ultimo_Registro"])
    # Verify first-row coordinate semantics for duplicate SE_ALFA
    alfa_row = actual.loc[actual["Subestacion"] == "SE_ALFA"].iloc[0]
    assert alfa_row["Latitud"] == pytest.approx(-17.39)
    assert alfa_row["Longitud"] == pytest.approx(-66.15)


def test_overview_returns_none_when_all_files_empty(tmp_path, monkeypatch):
    ruta_datos, _ = _setup_loader_env(tmp_path, monkeypatch, coords_df=None)
    df_empty = _make_substation_df("SE_EMPTY", [], [], [])
    df_empty.to_parquet(ruta_datos / "SE_EMPTY_3min.parquet", index=False)

    assert loader.cargar_resumen_sistema() is None


def test_overview_fallback_when_statistics_missing_or_all_null_row_group(
    tmp_path, monkeypatch
):
    coords_df = pd.DataFrame(
        [
            {"Subestacion": "SE_NOSTATS", "Latitud": -17.0, "Longitud": -65.0},
            {"Subestacion": "SE_NULLRG", "Latitud": -18.0, "Longitud": -64.0},
        ]
    )
    ruta_datos, _ = _setup_loader_env(tmp_path, monkeypatch, coords_df=coords_df)

    # File 1: written with write_statistics=False
    df_nostats = _make_substation_df(
        "SE_NOSTATS",
        ["2025-04-01 00:00:00", "2025-04-01 00:03:00", "2025-04-01 00:06:00"],
        [11.1, 22.2, 33.336],
        [44.444, 55.556, 33.336],
    )
    _write_multi_row_group_parquet(
        ruta_datos / "SE_NOSTATS_3min.parquet",
        df_nostats,
        row_group_size=2,
        write_statistics=False,
    )

    # File 2: second row group has all-null Max_Diario_MW -> triggers 3-column fallback
    df_nullrg = _make_substation_df(
        "SE_NULLRG",
        [
            "2025-05-01 00:00:00",
            "2025-05-01 00:03:00",
            "2025-05-01 00:06:00",
            "2025-05-01 00:09:00",
        ],
        [10.0, 20.0, 30.0, 41.239],
        [50.125, 50.125, np.nan, np.nan],
    )
    _write_multi_row_group_parquet(
        ruta_datos / "SE_NULLRG_3min.parquet",
        df_nullrg,
        row_group_size=2,
    )

    read_parquet_calls = []
    real_read_parquet = pd.read_parquet

    def spy_read_parquet(path, *args, **kwargs):
        read_parquet_calls.append(kwargs.get("columns"))
        return real_read_parquet(path, *args, **kwargs)

    with patch("src.etl.loader.pd.read_parquet", side_effect=spy_read_parquet):
        actual = loader.cargar_resumen_sistema()

    expected = _reference_cargar_resumen_sistema(ruta_datos, coords_df)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False)

    # Both files must have fallen back to 3-column pd.read_parquet (never full 7 columns)
    assert len(read_parquet_calls) == 2
    for cols in read_parquet_calls:
        assert cols == ["Timestamp", "MW", "Max_Diario_MW"]


def test_overview_regression_unused_columns_never_read_on_fast_path(tmp_path, monkeypatch):
    ruta_datos, _ = _setup_loader_env(tmp_path, monkeypatch, coords_df=None)

    df = _make_substation_df(
        "SE_FAST",
        [
            "2025-06-01 00:00:00",
            "2025-06-01 00:03:00",
            "2025-06-01 00:06:00",
            "2025-06-01 00:09:00",
        ],
        [10.0, 20.0, 30.0, 45.67],
        [60.0, 60.0, 55.0, 55.0],
    )
    _write_multi_row_group_parquet(ruta_datos / "SE_FAST_3min.parquet", df, row_group_size=2)

    row_group_reads = []
    real_read_row_group = pq.ParquetFile.read_row_group

    def spy_read_row_group(self, i, columns=None, *args, **kwargs):
        row_group_reads.append((i, list(columns) if columns is not None else None))
        return real_read_row_group(self, i, columns=columns, *args, **kwargs)

    with (
        patch.object(pq.ParquetFile, "read_row_group", spy_read_row_group),
        patch(
            "src.etl.loader.pd.read_parquet",
            side_effect=AssertionError("pd.read_parquet must not be called on metadata fast path"),
        ),
        patch(
            "src.etl.loader.cargar_datos_subestacion",
            side_effect=AssertionError("cargar_datos_subestacion must not be called"),
        ),
    ):
        resumen = loader.cargar_resumen_sistema()

    assert resumen is not None
    assert len(resumen) == 1
    assert resumen.iloc[0]["Ultimo_MW"] == pytest.approx(45.67)
    assert resumen.iloc[0]["Pico_Historico_MW"] == pytest.approx(60.0)
    assert resumen.iloc[0]["Ultimo_Registro"] == pd.Timestamp("2025-06-01 00:09:00")
    # Only the last row group (index 1) and only the MW column were read
    assert row_group_reads == [(1, ["MW"])]


def test_resolver_archivo_subestacion_sanitized_raw_fallback_and_traversal_block(
    tmp_path, monkeypatch
):
    ruta_datos, _ = _setup_loader_env(tmp_path, monkeypatch, coords_df=None)

    df = _make_substation_df(
        "S.E. Altiplano",
        ["2025-01-01 00:00:00"],
        [12.34],
        [20.0],
    )
    # Write under raw name with punctuation (sanitized name "SE Altiplano" does not exist)
    raw_file = ruta_datos / "S.E. Altiplano_3min.parquet"
    df.to_parquet(raw_file, index=False)

    assert loader._resolver_archivo_subestacion("S.E. Altiplano") == raw_file.resolve()
    assert loader.cargar_datos_subestacion("S.E. Altiplano") is not None

    # Traversal names must still be blocked
    outside = tmp_path / "escape_3min.parquet"
    df.to_parquet(outside, index=False)
    assert loader._resolver_archivo_subestacion("../escape") is None


def test_overview_cold_cache_benchmark_61_substations(tmp_path, monkeypatch):
    """
    Benchmarks cold-cache cargar_resumen_sistema across 61 multi-row-group
    substation Parquet files against the 1,417.0 ms baseline and verifies
    faster execution than full-DataFrame reads.
    """
    num_subs = 61
    rows_per_sub = 4_000
    row_group_size = 1_000
    timestamps = pd.date_range("2025-01-01", periods=rows_per_sub, freq="3min")

    coords_rows = []
    ruta_datos, _ = _setup_loader_env(tmp_path, monkeypatch, coords_df=None)

    rng = np.random.default_rng(42)
    base_fechas = [t.date() for t in timestamps]
    base_horas = [t.time() for t in timestamps]

    for i in range(num_subs):
        sub_name = f"SE_{i:02d}"
        coords_rows.append(
            {
                "Subestacion": sub_name,
                "Latitud": -17.0 - i * 0.01,
                "Longitud": -66.0 - i * 0.01,
            }
        )
        mw = np.round(rng.uniform(10.0, 120.0, size=rows_per_sub), 3)
        max_diario = np.round(rng.uniform(80.0, 150.0, size=rows_per_sub), 3)
        df_sub = pd.DataFrame(
            {
                "Timestamp": timestamps,
                "Subestacion": [sub_name] * rows_per_sub,
                "MW": mw,
                "Max_Diario_MW": max_diario,
                "Hora_Pico_Reg": ["19:30"] * rows_per_sub,
                "Fecha_Real": base_fechas,
                "Hora_Real": base_horas,
            }
        )
        _write_multi_row_group_parquet(
            ruta_datos / f"{sub_name}_3min.parquet",
            df_sub,
            row_group_size=row_group_size,
        )

    coords_df = pd.DataFrame(coords_rows)
    coords_df.to_csv(tmp_path / "subestacion_con_coordenadas.csv", index=False)

    loader.obtener_subestaciones.clear()
    loader.cargar_coordenadas_subestaciones.clear()
    loader.cargar_resumen_sistema.clear()

    t0 = time.perf_counter()
    resumen_opt = loader.cargar_resumen_sistema()
    opt_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    resumen_ref = _reference_cargar_resumen_sistema(ruta_datos, coords_df)
    ref_ms = (time.perf_counter() - t1) * 1000.0

    assert resumen_opt is not None
    assert len(resumen_opt) == num_subs
    pd.testing.assert_frame_equal(resumen_opt, resumen_ref, check_dtype=False)

    # Must be well below the 1,417.0 ms baseline and faster than full-DataFrame reads
    assert opt_ms < 1417.0, f"Optimized overview took {opt_ms:.1f} ms (>= 1417.0 ms baseline)"
    assert opt_ms < ref_ms, (
        f"Expected optimized overview ({opt_ms:.1f} ms) to beat full read ({ref_ms:.1f} ms)"
    )
