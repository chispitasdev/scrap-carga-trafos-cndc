import math
import socket
import threading
import time
from datetime import date
from unittest import mock

import pandas as pd
import pytest
import requests

from src.etl import scrap_clima


def test_request_timeout_constant_is_bounded_and_safe():
    timeout = scrap_clima.REQUEST_TIMEOUT
    if isinstance(timeout, tuple):
        assert len(timeout) == 2
        connect_t, read_t = timeout
        assert all(
            isinstance(v, (int, float)) and math.isfinite(v) and v > 0
            for v in (connect_t, read_t)
        )
        assert read_t >= 15
    else:
        assert isinstance(timeout, (int, float)) and math.isfinite(timeout)
        assert timeout >= 15


def test_descargar_clima_aborts_on_stalling_tcp_server(monkeypatch, capsys):
    """Verify descargar_clima aborts promptly against a stalling local TCP server."""
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)

    accepted = threading.Event()
    stop_event = threading.Event()

    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind(("127.0.0.1", 0))
    server_sock.listen(1)
    server_sock.settimeout(5.0)
    port = server_sock.getsockname()[1]

    def stall_server():
        conn = None
        try:
            conn, _ = server_sock.accept()
            accepted.set()
            # Keep the socket open without replying until teardown
            stop_event.wait(timeout=10.0)
        except OSError:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            try:
                server_sock.close()
            except OSError:
                pass

    thread = threading.Thread(target=stall_server, daemon=True)
    thread.start()

    try:
        monkeypatch.setattr(
            scrap_clima, "API_URL", f"http://127.0.0.1:{port}/v1/archive"
        )
        monkeypatch.setattr(scrap_clima, "REQUEST_TIMEOUT", 0.5)

        start = time.monotonic()
        result = scrap_clima.descargar_clima(
            -16.5, -68.15, date(2025, 1, 1), date(2025, 1, 2)
        )
        elapsed = time.monotonic() - start
    finally:
        stop_event.set()
        thread.join(timeout=2.0)

    assert accepted.is_set(), "Expected request to connect to local stalling server"
    assert result is None
    assert elapsed < 5.0, f"descargar_clima took too long ({elapsed:.2f}s)"

    captured = capsys.readouterr()
    assert "[WARN]" in captured.out
    assert "Timeout" in captured.out


@pytest.mark.parametrize(
    "exc_cls",
    [requests.ReadTimeout, requests.ConnectTimeout],
)
def test_descargar_clima_handles_connect_and_read_timeout(exc_cls, capsys):
    with mock.patch.object(
        scrap_clima.requests, "get", side_effect=exc_cls("simulated timeout")
    ) as m_get:
        result = scrap_clima.descargar_clima(
            -16.5, -68.15, date(2025, 1, 1), date(2025, 1, 2)
        )

    assert result is None
    _, kwargs = m_get.call_args
    assert kwargs["timeout"] == scrap_clima.REQUEST_TIMEOUT

    captured = capsys.readouterr()
    assert "[WARN]" in captured.out
    assert "Timeout" in captured.out
    assert "[ERROR]" not in captured.out


def test_procesar_clima_subestacion_preserves_history_and_continues_on_timeout(
    tmp_path, monkeypatch
):
    """Timed-out substation keeps its historical files intact while other substations succeed."""
    ruta_coords = tmp_path / "coords.csv"
    ruta_carga = tmp_path / "carga"
    ruta_clima_parquet = tmp_path / "clima_parquet"
    ruta_clima_csv = tmp_path / "clima_csv"
    for d in (ruta_carga, ruta_clima_parquet, ruta_clima_csv):
        d.mkdir(parents=True, exist_ok=True)

    pd.DataFrame(
        {
            "Subestacion": ["SE_TIMEOUT", "SE_OK"],
            "Latitud": [-16.50, -17.78],
            "Longitud": [-68.15, -63.18],
        }
    ).to_csv(ruta_coords, index=False)

    # Seed load range for both substations covering 2025-01-01 to 2025-01-02
    for sub in ("SE_TIMEOUT", "SE_OK"):
        pd.DataFrame(
            {
                "Timestamp": pd.to_datetime(
                    ["2025-01-01 00:00:00", "2025-01-02 23:00:00"]
                )
            }
        ).to_parquet(ruta_carga / f"{sub}_3min.parquet", index=False)

    # Seed existing historical climate files for SE_TIMEOUT (only 2025-01-01)
    hist_df = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(
                ["2025-01-01 00:00:00", "2025-01-01 23:00:00"]
            ),
            "Temperatura_C": [12.5, 14.0],
            "Subestacion": ["SE_TIMEOUT", "SE_TIMEOUT"],
        }
    )
    hist_parquet = ruta_clima_parquet / "SE_TIMEOUT_clima.parquet"
    hist_csv = ruta_clima_csv / "SE_TIMEOUT_clima.csv"
    hist_df.to_parquet(hist_parquet, index=False)
    hist_df.to_csv(hist_csv, index=False, encoding="utf-8-sig")
    hist_parquet_bytes = hist_parquet.read_bytes()
    hist_csv_bytes = hist_csv.read_bytes()

    monkeypatch.setattr(scrap_clima, "RUTA_COORDENADAS", ruta_coords)
    monkeypatch.setattr(scrap_clima, "RUTA_CARGA_PARQUET", ruta_carga)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_PARQUET", ruta_clima_parquet)
    monkeypatch.setattr(scrap_clima, "RUTA_CLIMA_CSV", ruta_clima_csv)
    monkeypatch.setattr(scrap_clima.time, "sleep", lambda _: None)

    def fake_get(url, params=None, timeout=None):
        assert timeout == scrap_clima.REQUEST_TIMEOUT
        if params["latitude"] == -16.50:
            raise requests.ReadTimeout("stalled upstream")
        resp = mock.MagicMock()
        resp.json.return_value = {
            "hourly": {
                "time": ["2025-01-01T00:00", "2025-01-01T01:00"],
                "temperature_2m": [25.0, 26.0],
            }
        }
        return resp

    with mock.patch.object(scrap_clima.requests, "get", side_effect=fake_get):
        scrap_clima.main()

    # Timed-out substation's existing historical files remain untouched
    assert hist_parquet.read_bytes() == hist_parquet_bytes
    assert hist_csv.read_bytes() == hist_csv_bytes

    # Subsequent substation still completed normally
    ok_parquet = ruta_clima_parquet / "SE_OK_clima.parquet"
    ok_csv = ruta_clima_csv / "SE_OK_clima.csv"
    assert ok_parquet.exists()
    assert ok_csv.exists()
    df_ok = pd.read_parquet(ok_parquet)
    assert not df_ok.empty
    assert (df_ok["Subestacion"] == "SE_OK").all()
