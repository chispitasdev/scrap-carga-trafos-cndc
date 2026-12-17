from datetime import date
from unittest import mock

import pandas as pd
import pytest

from src.etl import scrap_clima


def _setup_clima_env(tmp_path, monkeypatch):
    ruta_coords = tmp_path / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"
    ruta_carga = tmp_path / "data" / "SE_Carga_3min_parquet"
    ruta_clima_parquet = tmp_path / "data" / "SE_Clima_3min_parquet"
    ruta_clima_csv = tmp_path / "data" / "SE_Clima_3min"

    ruta_coords.parent.mkdir(parents=True, exist_ok=True)
    ruta_carga.mkdir(parents=True, exist_ok=True)
    ruta_clima_parquet.mkdir(parents=True, exist_ok=True)
    ruta_clima_csv.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(scrap_clima, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(scrap_clima, "RUTA_COORDENADAS", ruta_coords)
    monkeypatch.setattr(scrap_clima, "RUTA_CARGA_PARQUET", ruta_carga)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_PARQUET", ruta_clima_parquet)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_CSV", ruta_clima_csv)

    return ruta_coords, ruta_carga, ruta_clima_parquet, ruta_clima_csv


def _make_hourly_response(times, temps):
    resp = mock.MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "hourly": {
            "time": times,
            "temperature_2m": temps,
        }
    }
    return resp


def _write_carga(ruta_carga, sub_name, timestamps):
    df = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(timestamps),
            "Subestacion": [sub_name] * len(timestamps),
            "MW": [10.0] * len(timestamps),
        }
    )
    df.to_parquet(ruta_carga / f"{sub_name}_3min.parquet", index=False)


def _write_clima(ruta_clima_parquet, sub_name, timestamps, temps):
    df = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(timestamps),
            "Temperatura_C": temps,
            "Subestacion": [sub_name] * len(timestamps),
        }
    )
    df.to_parquet(ruta_clima_parquet / f"{sub_name}_clima.parquet", index=False)


def test_up_to_date_substation_skips_api_and_lazy_reads_only_timestamp(
    tmp_path, monkeypatch
):
    _, ruta_carga, ruta_clima_parquet, _ = _setup_clima_env(tmp_path, monkeypatch)
    sub = "SE_ALFA"

    _write_carga(ruta_carga, sub, ["2025-01-01 00:00:00", "2025-01-02 23:00:00"])
    _write_clima(
        ruta_clima_parquet,
        sub,
        ["2025-01-01 00:00:00", "2025-01-02 23:00:00"],
        [20.0, 22.0],
    )

    real_read_parquet = pd.read_parquet
    read_calls = []

    def tracking_read_parquet(path, *args, **kwargs):
        read_calls.append((str(path), kwargs.get("columns")))
        return real_read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(scrap_clima.pd, "read_parquet", tracking_read_parquet)

    fake_session = mock.MagicMock()
    called_api = scrap_clima.procesar_clima_subestacion(
        sub, -17.78, -63.18, session=fake_session
    )

    assert called_api is False
    fake_session.get.assert_not_called()
    assert len(read_calls) == 2
    assert all(cols == ["Timestamp"] for _, cols in read_calls)


def test_incremental_merge_after_complete_day_lazy_reads_full_parquet_once(
    tmp_path, monkeypatch
):
    _, ruta_carga, ruta_clima_parquet, ruta_clima_csv = _setup_clima_env(
        tmp_path, monkeypatch
    )
    sub = "SE_BETA"

    _write_carga(ruta_carga, sub, ["2025-01-01 00:00:00", "2025-01-02 12:00:00"])
    _write_clima(
        ruta_clima_parquet,
        sub,
        ["2025-01-01 00:00:00", "2025-01-01 23:00:00"],
        [18.0, 21.0],
    )

    real_read_parquet = pd.read_parquet
    clima_reads = []

    def tracking_read_parquet(path, *args, **kwargs):
        if str(path).endswith("_clima.parquet"):
            clima_reads.append(kwargs.get("columns"))
        return real_read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(scrap_clima.pd, "read_parquet", tracking_read_parquet)

    fake_session = mock.MagicMock()
    fake_session.get.return_value = _make_hourly_response(
        ["2025-01-02T00:00", "2025-01-02T01:00"],
        [22.0, 23.0],
    )

    called_api = scrap_clima.procesar_clima_subestacion(
        sub, -17.78, -63.18, session=fake_session
    )

    assert called_api is True
    # First read is Timestamp-only for freshness; second is full read after API returns data
    assert clima_reads == [["Timestamp"], None]

    # Verified 23:00 rule: start_date must be next day (2025-01-02)
    _, kwargs = fake_session.get.call_args
    assert kwargs["params"]["start_date"] == "2025-01-02"
    assert kwargs["params"]["end_date"] == "2025-01-02"
    assert kwargs["timeout"] == scrap_clima.REQUEST_TIMEOUT

    merged = real_read_parquet(ruta_clima_parquet / f"{sub}_clima.parquet")
    assert list(merged.columns) == ["Timestamp", "Temperatura_C", "Subestacion"]
    assert merged["Timestamp"].min() == pd.Timestamp("2025-01-01 00:00:00")
    assert merged["Timestamp"].max() == pd.Timestamp("2025-01-02 01:00:00")
    assert (ruta_clima_csv / f"{sub}_clima.csv").exists()


def test_incremental_merge_incomplete_day_redownloads_and_deduplicates(
    tmp_path, monkeypatch
):
    _, ruta_carga, ruta_clima_parquet, _ = _setup_clima_env(tmp_path, monkeypatch)
    sub = "SE_GAMMA"

    _write_carga(ruta_carga, sub, ["2025-01-01 00:00:00", "2025-01-01 23:00:00"])
    # Last timestamp is 15:00 (< 23:00), so day 2025-01-01 must be re-downloaded
    _write_clima(
        ruta_clima_parquet,
        sub,
        ["2025-01-01 00:00:00", "2025-01-01 15:00:00"],
        [10.0, 15.0],
    )

    fake_session = mock.MagicMock()
    fake_session.get.return_value = _make_hourly_response(
        ["2025-01-01T15:00", "2025-01-01T16:00"],
        [99.0, 100.0],
    )

    called_api = scrap_clima.procesar_clima_subestacion(
        sub, -17.78, -63.18, session=fake_session
    )

    assert called_api is True
    _, kwargs = fake_session.get.call_args
    assert kwargs["params"]["start_date"] == "2025-01-01"
    assert kwargs["params"]["end_date"] == "2025-01-01"

    merged = pd.read_parquet(ruta_clima_parquet / f"{sub}_clima.parquet")
    row_15 = merged.loc[merged["Timestamp"] == pd.Timestamp("2025-01-01 15:00:00")]
    assert len(row_15) == 1
    assert row_15["Temperatura_C"].iloc[0] == pytest.approx(99.0)


@pytest.mark.parametrize("corrupt_mode", ["garbage_bytes", "missing_timestamp_col"])
def test_corrupted_parquet_falls_back_to_full_download(
    tmp_path, monkeypatch, corrupt_mode
):
    _, ruta_carga, ruta_clima_parquet, _ = _setup_clima_env(tmp_path, monkeypatch)
    sub = "SE_CORRUPT"

    _write_carga(ruta_carga, sub, ["2025-01-01 00:00:00", "2025-01-03 12:00:00"])

    target_parquet = ruta_clima_parquet / f"{sub}_clima.parquet"
    if corrupt_mode == "garbage_bytes":
        target_parquet.write_bytes(b"not a valid parquet file")
    else:
        pd.DataFrame({"OtherCol": [1, 2, 3]}).to_parquet(target_parquet, index=False)

    fake_session = mock.MagicMock()
    fake_session.get.return_value = _make_hourly_response(
        ["2025-01-01T00:00", "2025-01-01T01:00"],
        [20.0, 21.0],
    )

    called_api = scrap_clima.procesar_clima_subestacion(
        sub, -17.78, -63.18, session=fake_session
    )

    assert called_api is True
    _, kwargs = fake_session.get.call_args
    # Full range from carga start_date to end_date
    assert kwargs["params"]["start_date"] == "2025-01-01"
    assert kwargs["params"]["end_date"] == "2025-01-03"

    repaired = pd.read_parquet(target_parquet)
    assert list(repaired.columns) == ["Timestamp", "Temperatura_C", "Subestacion"]
    assert not repaired.empty


def test_api_error_returns_true_for_rate_limit_pacing_and_skips_full_read(
    tmp_path, monkeypatch
):
    _, ruta_carga, ruta_clima_parquet, _ = _setup_clima_env(tmp_path, monkeypatch)
    sub = "SE_ERR"

    _write_carga(ruta_carga, sub, ["2025-01-01 00:00:00", "2025-01-02 12:00:00"])
    _write_clima(
        ruta_clima_parquet,
        sub,
        ["2025-01-01 00:00:00", "2025-01-01 23:00:00"],
        [18.0, 21.0],
    )

    real_read_parquet = pd.read_parquet
    clima_reads = []

    def tracking_read_parquet(path, *args, **kwargs):
        if str(path).endswith("_clima.parquet"):
            clima_reads.append(kwargs.get("columns"))
        return real_read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(scrap_clima.pd, "read_parquet", tracking_read_parquet)

    fake_session = mock.MagicMock()
    fake_session.get.side_effect = RuntimeError("timeout")

    called_api = scrap_clima.procesar_clima_subestacion(
        sub, -17.78, -63.18, session=fake_session
    )

    assert called_api is True
    # Only Timestamp column was read; full history was never loaded after API failed
    assert clima_reads == [["Timestamp"]]


def test_descargar_clima_uses_session_and_explicit_timeout():
    fake_session = mock.MagicMock()
    fake_session.get.return_value = _make_hourly_response(
        ["2025-01-01T00:00", "2025-01-01T01:00"],
        [19.5, 20.5],
    )

    with mock.patch.object(scrap_clima.requests, "get") as bare_get:
        df = scrap_clima.descargar_clima(
            -17.78, -63.18, date(2025, 1, 1), date(2025, 1, 1), session=fake_session
        )

    assert df is not None and len(df) == 2
    bare_get.assert_not_called()
    fake_session.get.assert_called_once()
    _, kwargs = fake_session.get.call_args
    assert kwargs["timeout"] == scrap_clima.REQUEST_TIMEOUT
    assert kwargs["timeout"] > 0


def test_main_reuses_single_session_and_sleeps_only_on_api_calls(
    tmp_path, monkeypatch
):
    ruta_coords, ruta_carga, ruta_clima_parquet, _ = _setup_clima_env(
        tmp_path, monkeypatch
    )

    # Sub1: up-to-date (no API, no sleep)
    _write_carga(ruta_carga, "SE_OK", ["2025-01-01 00:00:00", "2025-01-02 23:00:00"])
    _write_clima(
        ruta_clima_parquet,
        "SE_OK",
        ["2025-01-01 00:00:00", "2025-01-02 23:00:00"],
        [20.0, 21.0],
    )

    # Sub2 & Sub3: need download (API called via same session, sleep called twice)
    _write_carga(ruta_carga, "SE_DL1", ["2025-01-01 00:00:00", "2025-01-01 23:00:00"])
    _write_carga(ruta_carga, "SE_DL2", ["2025-01-01 00:00:00", "2025-01-01 23:00:00"])

    pd.DataFrame(
        [
            {"Subestacion": "SE_OK", "Latitud": -17.1, "Longitud": -63.1},
            {"Subestacion": "SE_DL1", "Latitud": -17.2, "Longitud": -63.2},
            {"Subestacion": "../../invalid", "Latitud": -17.3, "Longitud": -63.3},
            {"Subestacion": "SE_DL2", "Latitud": -17.4, "Longitud": -63.4},
        ]
    ).to_csv(ruta_coords, index=False)

    created_sessions = []

    class TrackingSession:
        def __init__(self):
            self.get_calls = 0
            self.closed = False
            created_sessions.append(self)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            self.closed = True

        def get(self, url, params=None, timeout=None):
            self.get_calls += 1
            return _make_hourly_response(
                ["2025-01-01T00:00", "2025-01-01T01:00"],
                [20.0, 21.0],
            )

    sleep_calls = []
    monkeypatch.setattr(scrap_clima.requests, "Session", TrackingSession)
    monkeypatch.setattr(scrap_clima.time, "sleep", lambda s: sleep_calls.append(s))

    scrap_clima.main()

    assert len(created_sessions) == 1
    assert created_sessions[0].closed is True
    assert created_sessions[0].get_calls == 2
    assert sleep_calls == [1.5, 1.5]


def test_61_substation_noop_run_zero_sleeps_and_zero_full_parquet_reads(
    tmp_path, monkeypatch
):
    ruta_coords, ruta_carga, ruta_clima_parquet, _ = _setup_clima_env(
        tmp_path, monkeypatch
    )

    rows = []
    for i in range(61):
        sub = f"SE_{i:02d}"
        rows.append({"Subestacion": sub, "Latitud": -17.0 - i * 0.01, "Longitud": -63.0})
        _write_carga(ruta_carga, sub, ["2025-01-01 00:00:00", "2025-01-05 23:00:00"])
        _write_clima(
            ruta_clima_parquet,
            sub,
            ["2025-01-01 00:00:00", "2025-01-05 23:00:00"],
            [20.0, 24.0],
        )

    pd.DataFrame(rows).to_csv(ruta_coords, index=False)

    real_read_parquet = pd.read_parquet
    full_reads = []
    timestamp_reads = 0

    def tracking_read_parquet(path, *args, **kwargs):
        nonlocal timestamp_reads
        cols = kwargs.get("columns")
        if cols == ["Timestamp"]:
            timestamp_reads += 1
        else:
            full_reads.append((str(path), cols))
        return real_read_parquet(path, *args, **kwargs)

    sleep_calls = []
    fake_session = mock.MagicMock()
    fake_session.__enter__.return_value = fake_session
    fake_session.__exit__.return_value = False

    monkeypatch.setattr(scrap_clima.pd, "read_parquet", tracking_read_parquet)
    monkeypatch.setattr(scrap_clima.time, "sleep", lambda s: sleep_calls.append(s))
    monkeypatch.setattr(scrap_clima.requests, "Session", lambda: fake_session)

    scrap_clima.main()

    assert sleep_calls == []
    assert full_reads == []
    assert timestamp_reads == 61 * 2  # 1 carga + 1 clima per substation
    fake_session.get.assert_not_called()
