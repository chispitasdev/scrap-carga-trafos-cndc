from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
import zipfile

import pandas as pd
import pytest

from src.etl import loader, paths, procesar_datos, scrap_clima


class MockWeatherResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {
            "hourly": {
                "time": [
                    "2025-01-01T00:00",
                    "2025-01-01T01:00",
                    "2025-01-01T02:00",
                ],
                "temperature_2m": [18.5, 19.0, 20.2],
            }
        }


# ---------------------------------------------------------------------------
# Unit tests for src/etl/paths.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_name", "expected"),
    [
        ("Cochabamba", "Cochabamba"),
        ("San José", "San José"),
        ("Valle Hermoso - Norte", "Valle Hermoso - Norte"),
        ("Urubó 230kV", "Urubó 230kV"),
        ("Peña Blanca", "Peña Blanca"),
        ("SE_Norte-1", "SE_Norte-1"),
        ("S.E. Altiplano", "SE Altiplano"),
        ("  Aranjuez  ", "Aranjuez"),
    ],
)
def test_sanitizar_nombre_accepts_legitimate_names(raw_name, expected):
    assert paths.sanitizar_nombre(raw_name) == expected


@pytest.mark.parametrize(
    "bad_name",
    [
        "../../traversal_canary",
        "../secret",
        "sub/../../escape",
        "sub/nested",
        "sub\\nested",
        "/abs/path",
        "/tmp/foo",
        "..",
        ".",
        "...",
        "",
        "   ",
        "!!!",
        "sub\x00name",
        None,
        float("nan"),
    ],
)
def test_sanitizar_nombre_rejects_malicious_or_empty_names(bad_name):
    with pytest.raises(ValueError):
        paths.sanitizar_nombre(bad_name)


def test_resolver_ruta_subestacion_valid_names_contained(tmp_path):
    base = tmp_path / "data" / "SE_Carga_3min_parquet"
    base.mkdir(parents=True)

    resolved = paths.resolver_ruta_subestacion(base, "San José - Norte", "_3min.parquet")
    assert resolved == (base.resolve() / "San José - Norte_3min.parquet")
    assert resolved.is_relative_to(base.resolve())


@pytest.mark.parametrize(
    "bad_name",
    [
        "../../traversal_canary",
        "../outside",
        "/tmp/evil",
        "..",
        ".",
        "",
        "   ",
        "a/b",
        "a\\b",
    ],
)
def test_resolver_ruta_subestacion_rejects_traversal_and_absolute(tmp_path, bad_name):
    base = tmp_path / "data" / "SE_Clima_3min_parquet"
    base.mkdir(parents=True)

    with pytest.raises(ValueError):
        paths.resolver_ruta_subestacion(base, bad_name, "_clima.parquet")


def test_resolver_ruta_subestacion_rejects_bad_suffix(tmp_path):
    base = tmp_path / "data"
    base.mkdir(parents=True)

    with pytest.raises(ValueError):
        paths.resolver_ruta_subestacion(base, "Cochabamba", "/../evil.parquet")


def test_resolver_ruta_subestacion_rejects_symlink_escape(tmp_path):
    base = tmp_path / "data" / "SE_Carga_3min_parquet"
    base.mkdir(parents=True)
    outside = tmp_path / "outside.parquet"
    outside.write_text("secret")

    link = base / "Cochabamba_3min.parquet"
    link.symlink_to(outside)

    with pytest.raises(ValueError):
        paths.resolver_ruta_subestacion(base, "Cochabamba", "_3min.parquet")


# ---------------------------------------------------------------------------
# Integration tests for src/etl/scrap_clima.py & src/etl/loader.py
# ---------------------------------------------------------------------------


def _setup_workspace(tmp_path, monkeypatch):
    work_app = tmp_path / "app"
    ruta_coords = work_app / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"
    ruta_carga = work_app / "data" / "SE_Carga_3min_parquet"
    ruta_clima_parquet = work_app / "data" / "SE_Clima_3min_parquet"
    ruta_clima_csv = work_app / "data" / "SE_Clima_3min"

    ruta_coords.parent.mkdir(parents=True, exist_ok=True)
    ruta_carga.mkdir(parents=True, exist_ok=True)
    ruta_clima_parquet.mkdir(parents=True, exist_ok=True)
    ruta_clima_csv.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(scrap_clima, "PROJECT_ROOT", work_app)
    monkeypatch.setattr(scrap_clima, "RUTA_COORDENADAS", ruta_coords)
    monkeypatch.setattr(scrap_clima, "RUTA_CARGA_PARQUET", ruta_carga)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_PARQUET", ruta_clima_parquet)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_CSV", ruta_clima_csv)
    monkeypatch.setattr(scrap_clima.time, "sleep", lambda _: None)

    monkeypatch.setattr(loader, "PROJECT_ROOT", work_app)
    monkeypatch.setattr(loader, "RUTA_DATOS", ruta_carga)
    monkeypatch.setattr(loader, "RUTA_CLIMA", ruta_clima_parquet)
    monkeypatch.setattr(loader, "RUTA_COORDENADAS", ruta_coords)
    loader.cargar_datos_subestacion.clear()
    loader.cargar_datos_clima.clear()

    return work_app, ruta_coords, ruta_carga, ruta_clima_parquet, ruta_clima_csv


def test_traversal_proof_script_blocked_end_to_end(tmp_path, monkeypatch):
    """Reproduces the task verification check and ensures zero traversal reads/writes."""
    work_app, ruta_coords, ruta_carga, ruta_clima_parquet, ruta_clima_csv = (
        _setup_workspace(tmp_path, monkeypatch)
    )

    traversal_name = "../../traversal_canary"

    # Seed outside canary Parquet files to prove loader & obtener_rango_fechas never read them
    df_canary = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(["2024-01-01 00:00:00"]),
            "MW": [99.0],
            "Temperatura_C": [25.0],
        }
    )
    canary_load = work_app / "traversal_canary_3min.parquet"
    df_canary.to_parquet(canary_load, index=False)

    pd.DataFrame(
        [
            {
                "Subestacion": traversal_name,
                "Latitud": -17.39,
                "Longitud": -66.15,
            }
        ]
    ).to_csv(ruta_coords, index=False)

    with patch(
        "src.etl.scrap_clima.requests.get", return_value=MockWeatherResponse()
    ) as mock_get:
        scrap_clima.main()
        scrap_clima.procesar_clima_subestacion(traversal_name, -17.39, -66.15)
        mock_get.assert_not_called()

    assert not (work_app / "traversal_canary_clima.parquet").exists()
    assert not (work_app / "traversal_canary_clima.csv").exists()
    assert list(ruta_clima_parquet.iterdir()) == []
    assert list(ruta_clima_csv.iterdir()) == []

    # Now place a climate canary outside data/ and ensure loader refuses to read it
    df_canary.to_parquet(work_app / "traversal_canary_clima.parquet", index=False)
    assert loader.cargar_datos_subestacion(traversal_name) is None
    assert loader.cargar_datos_clima(traversal_name) is None


def test_obtener_rango_fechas_ignores_outside_traversal_file(tmp_path, monkeypatch):
    work_app, _, _, _, _ = _setup_workspace(tmp_path, monkeypatch)
    df_canary = pd.DataFrame(
        {"Timestamp": pd.to_datetime(["2020-05-01 12:00:00", "2020-05-02 12:00:00"])}
    )
    df_canary.to_parquet(work_app / "traversal_canary_3min.parquet", index=False)

    start_date, end_date = scrap_clima.obtener_rango_fechas("../../traversal_canary")
    today = datetime.now().date()
    assert end_date == today
    assert start_date == today - timedelta(days=365)


def test_loader_rejects_absolute_and_invalid_paths(tmp_path, monkeypatch):
    _, _, _, _, _ = _setup_workspace(tmp_path, monkeypatch)

    abs_target = tmp_path / "abs_secret"
    df_secret = pd.DataFrame(
        {"Timestamp": pd.to_datetime(["2025-01-01 00:00:00"]), "MW": [12.3]}
    )
    df_secret.to_parquet(Path(f"{abs_target}_3min.parquet"), index=False)
    df_secret.to_parquet(Path(f"{abs_target}_clima.parquet"), index=False)

    for bad_input in [str(abs_target), "..", ".", "", "   ", "../abs_secret"]:
        assert loader.cargar_datos_subestacion(bad_input) is None
        assert loader.cargar_datos_clima(bad_input) is None


def test_legitimate_substation_roundtrip_scrap_clima_and_loader(tmp_path, monkeypatch):
    _, _, ruta_carga, ruta_clima_parquet, ruta_clima_csv = _setup_workspace(
        tmp_path, monkeypatch
    )

    sub_name = "San José - Norte"
    df_carga = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(["2025-01-01 00:00:00", "2025-01-01 03:00:00"]),
            "Subestacion": [sub_name, sub_name],
            "MW": [42.0, 45.5],
            "Max_Diario_MW": [45.5, 45.5],
        }
    )
    df_carga.to_parquet(ruta_carga / f"{sub_name}_3min.parquet", index=False)

    with patch("src.etl.scrap_clima.requests.get", return_value=MockWeatherResponse()):
        scrap_clima.procesar_clima_subestacion(sub_name, -17.39, -66.15)

    expected_parquet = ruta_clima_parquet / f"{sub_name}_clima.parquet"
    expected_csv = ruta_clima_csv / f"{sub_name}_clima.csv"
    assert expected_parquet.exists()
    assert expected_csv.exists()

    loaded_carga = loader.cargar_datos_subestacion(sub_name)
    loaded_clima = loader.cargar_datos_clima(sub_name)
    assert loaded_carga is not None and len(loaded_carga) == 2
    assert loaded_clima is not None and not loaded_clima.empty
    assert list(loaded_clima.columns) == ["Timestamp", "Temperatura_C", "Subestacion"]


def test_scrap_clima_sanitizes_punctuation_in_output_filenames(tmp_path, monkeypatch):
    _, _, _, ruta_clima_parquet, ruta_clima_csv = _setup_workspace(
        tmp_path, monkeypatch
    )

    with patch("src.etl.scrap_clima.requests.get", return_value=MockWeatherResponse()):
        scrap_clima.procesar_clima_subestacion("S.E. Urubó (230kV)", -17.75, -63.20)

    assert (ruta_clima_parquet / "SE Urubó 230kV_clima.parquet").exists()
    assert (ruta_clima_csv / "SE Urubó 230kV_clima.csv").exists()
    assert not (ruta_clima_parquet / "S.E. Urubó (230kV)_clima.parquet").exists()


# ---------------------------------------------------------------------------
# Integration test for src/etl/procesar_datos.py
# ---------------------------------------------------------------------------


def test_procesar_datos_reuses_shared_path_helper_and_blocks_traversal(
    tmp_path, monkeypatch
):
    work_app = tmp_path / "app"
    ruta_raw = work_app / "data" / "cndc"
    ruta_salida = work_app / "data" / "SE_Carga_3min"
    ruta_parquet = work_app / "data" / "SE_Carga_3min_parquet"
    day_dir = ruta_raw / "2025-01-01"
    day_dir.mkdir(parents=True, exist_ok=True)
    # Create a valid minimal ZIP-backed .xlsx so validar_y_cargar_excel succeeds
    # before main_procesamiento invokes procesar_excel_a_tidy
    with zipfile.ZipFile(day_dir / "dummy.xlsx", "w") as zf:
        zf.writestr("xl/workbook.xml", b"<workbook/>")

    monkeypatch.setattr(procesar_datos, "PROJECT_ROOT", work_app)
    monkeypatch.setattr(procesar_datos, "RUTA_DATOS_RAW", ruta_raw)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA", ruta_salida)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA_PARQUET", ruta_parquet)
    monkeypatch.setattr(
        procesar_datos,
        "ARCHIVO_SUBESTACIONES",
        work_app / "data" / "SUBESTACIONES" / "missing.csv",
    )

    df_tidy = pd.DataFrame(
        {
            "Fecha": ["2025-01-01", "2025-01-01", "2025-01-01", "2025-01-01"],
            "Subestacion": [
                "Peña Blanca",
                "Peña Blanca",
                "../../traversal_canary",
                "../../traversal_canary",
            ],
            "Max_Diario_MW": [10.0, 10.0, 5.0, 5.0],
            "Hora_Pico_Reg": ["01:00", "01:00", "01:00", "01:00"],
            "Hora_Str": ["00:00", "01:00", "00:00", "01:00"],
            "MW": [8.0, 10.0, 4.0, 5.0],
        }
    )

    with patch.object(procesar_datos, "procesar_excel_a_tidy", return_value=df_tidy):
        procesar_datos.main_procesamiento(export_csv=True)

    assert (ruta_salida / "Peña Blanca_3min.csv").exists()
    assert (ruta_parquet / "Peña Blanca_3min.parquet").exists()
    assert not (work_app / "traversal_canary_3min.csv").exists()
    assert not (work_app / "traversal_canary_3min.parquet").exists()
