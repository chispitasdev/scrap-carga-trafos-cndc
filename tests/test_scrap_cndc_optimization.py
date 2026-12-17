import http.server
import io
import json
import socketserver
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone

import openpyxl
import pandas as pd
import pytest
import requests

from src.etl import procesar_datos, scrap_cndc


def _crear_workbook_cndc_bytes(subestacion="SE_TEST", mw_base=15.0):
    """Genera un archivo .xlsx válido en memoria con el formato esperado por CNDC."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Retiros"

    horas = [f"{h:02d}:00" for h in range(1, 25)]
    ws.append(["BOLETIN DIARIO CNDC"])
    ws.append(["RETIROS (MWh)", "MAXIMA", "HORA", *horas])
    ws.append(
        [subestacion, mw_base + 2.0, "19:00", *[mw_base + (i % 3) for i in range(24)]]
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _crear_zip_cndc_bytes(ddmmyy, subestacion="SE_TEST", mw_base=15.0):
    """Genera un .zip válido conteniendo un libro CNDC .xlsx."""
    xlsx_bytes = _crear_workbook_cndc_bytes(subestacion=subestacion, mw_base=mw_base)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"deener_{ddmmyy}.xlsx", xlsx_bytes)
    return buf.getvalue()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_threaded_server(handler_cls):
    server = _ThreadedHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _patch_base_urls(monkeypatch, port):
    monkeypatch.setattr(
        scrap_cndc,
        "NEW_BASE_URL",
        f"http://127.0.0.1:{port}/wp/{{year}}/{{month}}/deener_{{ddmmyy}}.xlsx",
    )
    monkeypatch.setattr(
        scrap_cndc,
        "WP_ZIP_2025_URL",
        f"http://127.0.0.1:{port}/wp/{{year}}/deener_{{ddmmyy}}.zip",
    )
    monkeypatch.setattr(
        scrap_cndc,
        "OLD_BASE_URL",
        f"http://127.0.0.1:{port}/legacy/deener_{{ddmmyy}}.zip",
    )


# =============================================================================
# 1. Year-ordered URL routing tests
# =============================================================================


def test_construir_urls_candidatas_orders_by_year_and_keeps_all_fallbacks():
    urls_2024 = scrap_cndc.construir_urls_candidatas(datetime(2024, 10, 15))
    assert len(urls_2024) == 4
    assert urls_2024[0][0].startswith("https://www.cndc.bo/media/archivos/boletindiario/")
    assert urls_2024[0][1] == "deener_151024.zip"
    assert urls_2024[1][0].endswith("/2024/deener_151024.zip")
    assert urls_2024[2][0].endswith("/2024/10/deener_151024.xlsx")
    assert urls_2024[3][0].endswith("/2024/10/deener_151024.xls")

    urls_2025 = scrap_cndc.construir_urls_candidatas(datetime(2025, 6, 5))
    assert len(urls_2025) == 4
    assert urls_2025[0][0].endswith("/2025/deener_050625.zip")
    assert urls_2025[0][1] == "deener_050625.zip"
    assert urls_2025[1][0].endswith("/2025/06/deener_050625.xlsx")
    assert urls_2025[2][0].endswith("/2025/06/deener_050625.xls")
    assert urls_2025[3][0].startswith("https://www.cndc.bo/media/archivos/boletindiario/")

    urls_2026 = scrap_cndc.construir_urls_candidatas(datetime(2026, 3, 20))
    assert len(urls_2026) == 4
    assert urls_2026[0][0].endswith("/2026/03/deener_200326.xlsx")
    assert urls_2026[0][1] == "deener_200326.xlsx"
    assert urls_2026[1][0].endswith("/2026/03/deener_200326.xls")
    assert urls_2026[2][0].endswith("/2026/deener_200326.zip")
    assert urls_2026[3][0].startswith("https://www.cndc.bo/media/archivos/boletindiario/")


# =============================================================================
# 2. Mock-server integration: zero year-mismatch 404s + fallback resilience
# =============================================================================


def test_cold_backfill_routes_directly_to_primary_url_per_year(tmp_path, monkeypatch):
    fechas = [
        datetime(2024, 9, 10),
        datetime(2025, 5, 11),
        datetime(2026, 2, 12),
    ]
    payloads = {
        "/legacy/deener_100924.zip": _crear_zip_cndc_bytes("100924"),
        "/wp/2025/deener_110525.zip": _crear_zip_cndc_bytes("110525"),
        "/wp/2026/02/deener_120226.xlsx": _crear_workbook_cndc_bytes(),
    }

    request_log = []
    log_lock = threading.Lock()

    class YearRoutedHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            with log_lock:
                request_log.append(self.path)
            data = payloads.get(self.path)
            if data is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    server, port = _start_threaded_server(YearRoutedHandler)
    try:
        base_dir = tmp_path / "cndc"
        monkeypatch.setattr(scrap_cndc, "RUTA_BASE", base_dir)
        monkeypatch.setattr(scrap_cndc, "obtener_fechas_faltantes_cndc", lambda: fechas)
        _patch_base_urls(monkeypatch, port)

        scrap_cndc.descargar_incremental(max_workers=3)

        # Exactly 1 request per available date (0 wasted year-mismatch 404 probes)
        assert len(request_log) == len(fechas)
        assert set(request_log) == set(payloads.keys())
        assert (base_dir / "2024-09-10" / "deener_100924.zip").exists()
        assert (base_dir / "2025-05-11" / "deener_110525.zip").exists()
        assert (base_dir / "2026-02-12" / "deener_120226.xlsx").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_fallback_succeeds_when_file_relocated_to_secondary_pattern(tmp_path, monkeypatch):
    # A 2024 date relocated to the WordPress XLSX directory
    fecha = datetime(2024, 11, 2)
    relocated_path = "/wp/2024/11/deener_021124.xlsx"
    xlsx_data = _crear_workbook_cndc_bytes()
    requested = []

    class RelocatedHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requested.append(self.path)
            if self.path == relocated_path:
                self.send_response(200)
                self.send_header("Content-Length", str(len(xlsx_data)))
                self.end_headers()
                self.wfile.write(xlsx_data)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def log_message(self, format, *args):
            pass

    server, port = _start_threaded_server(RelocatedHandler)
    try:
        base_dir = tmp_path / "cndc"
        monkeypatch.setattr(scrap_cndc, "RUTA_BASE", base_dir)
        monkeypatch.setattr(scrap_cndc, "obtener_fechas_faltantes_cndc", lambda: [fecha])
        _patch_base_urls(monkeypatch, port)

        scrap_cndc.descargar_incremental(max_workers=2)

        assert (base_dir / "2024-11-02" / "deener_021124.xlsx").exists()
        # Verified order: legacy zip -> wp zip -> wp xlsx (stopped before .xls)
        assert requested == [
            "/legacy/deener_021124.zip",
            "/wp/2024/deener_021124.zip",
            relocated_path,
        ]
    finally:
        server.shutdown()
        server.server_close()


# =============================================================================
# 3. Non-200 HTTP response closing test
# =============================================================================


def test_non_200_response_invokes_close_via_context_manager(tmp_path):
    closed_statuses = []

    class FakeResponse:
        def __init__(self, status_code):
            self.status_code = status_code
            self.headers = {}
            self.closed = False

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self.close()
            return False

        def close(self):
            self.closed = True
            closed_statuses.append(self.status_code)

        def iter_content(self, chunk_size=65536):
            return iter(())

    class FakeSession:
        def __init__(self, status_code):
            self.status_code = status_code
            self.last_response = None

        def get(self, url, stream=True, timeout=12):
            self.last_response = FakeResponse(self.status_code)
            return self.last_response

    for code in (404, 500, 503):
        sess = FakeSession(code)
        ok, status = scrap_cndc._descargar_archivo_con_estado(
            sess, "https://example.invalid/file.xlsx", tmp_path / "2026-01-01" / "f.xlsx"
        )
        assert ok is False
        assert status == code
        assert sess.last_response is not None
        assert sess.last_response.closed is True

    assert closed_statuses == [404, 500, 503]


# =============================================================================
# 4. Negative cache tests (404 persistence, 7-day window, TTL, transient errors)
# =============================================================================


def test_negative_cache_skips_old_404_dates_and_retries_recent_and_transient_errors(
    tmp_path, monkeypatch
):
    now = datetime(2026, 12, 16, 12, 0, 0)
    old_404_date = datetime(2025, 1, 1)  # > 7 days old -> cached & skipped on run 2
    recent_404_date = now - timedelta(days=2)  # <= 7 days old -> rechecked on run 2
    transient_503_date = datetime(2025, 1, 2)  # 503 -> NOT cached, retried on run 2
    timeout_date = datetime(2025, 1, 3)  # Timeout -> NOT cached, retried on run 2

    recent_ddmmyy = recent_404_date.strftime("%d%m%y")
    recent_path = f"/wp/{recent_404_date.strftime('%Y')}/{recent_404_date.strftime('%m')}/deener_{recent_ddmmyy}.xlsx"
    valid_xlsx = _crear_workbook_cndc_bytes()

    state = {
        "publish_recent": False,
        "requests": [],
    }
    lock = threading.Lock()

    class NegativeCacheHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                state["requests"].append(self.path)
            if "020125" in self.path:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == recent_path and state["publish_recent"]:
                self.send_response(200)
                self.send_header("Content-Length", str(len(valid_xlsx)))
                self.end_headers()
                self.wfile.write(valid_xlsx)
                return
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server, port = _start_threaded_server(NegativeCacheHandler)
    try:
        base_dir = tmp_path / "cndc"
        monkeypatch.setattr(scrap_cndc, "RUTA_BASE", base_dir)
        _patch_base_urls(monkeypatch, port)

        # Simulate timeout specifically for 2025-01-03 (030125)
        orig_download = scrap_cndc._descargar_archivo_con_estado

        def patched_download(session, url, destino, **kwargs):
            if "030125" in url:
                raise requests.Timeout("simulated timeout")
            return orig_download(session, url, destino, **kwargs)

        monkeypatch.setattr(scrap_cndc, "_descargar_archivo_con_estado", patched_download)

        target_dates = [old_404_date, recent_404_date, transient_503_date, timeout_date]

        def fake_missing():
            cache = scrap_cndc.cargar_cache_no_disponibles()
            result = []
            for dt in target_dates:
                d = base_dir / dt.strftime("%Y-%m-%d")
                if not d.exists() or not any(d.iterdir()):
                    if not scrap_cndc.fecha_excluida_por_cache(dt, cache, ahora=now):
                        result.append(dt)
            return result

        monkeypatch.setattr(scrap_cndc, "obtener_fechas_faltantes_cndc", fake_missing)

        # --- Run 1 ---
        scrap_cndc.descargar_incremental(max_workers=4)

        cache_file = base_dir / ".unavailable_dates.json"
        assert cache_file.exists()
        cache_data = json.loads(cache_file.read_text(encoding="utf-8"))

        # Only definitive all-404 dates are cached; 503 and Timeout are NOT cached
        assert "2025-01-01" in cache_data
        assert recent_404_date.strftime("%Y-%m-%d") in cache_data
        assert "2025-01-02" not in cache_data
        assert "2025-01-03" not in cache_data
        assert cache_data["2025-01-01"]["date"] == "2025-01-01"
        assert "last_checked" in cache_data["2025-01-01"]

        # --- Run 2: Delayed bulletin for recent_404_date is now published ---
        state["requests"].clear()
        state["publish_recent"] = True

        scrap_cndc.descargar_incremental(max_workers=4)

        # Old 404 date (2025-01-01 -> 010125) must produce ZERO HTTP requests
        assert not any("010125" in p for p in state["requests"])
        # Transient 503 date (020125) was retried
        assert any("020125" in p for p in state["requests"])
        # Recent date was rechecked and downloaded automatically
        assert (
            base_dir / recent_404_date.strftime("%Y-%m-%d") / f"deener_{recent_ddmmyy}.xlsx"
        ).exists()

        # Once downloaded, the recent date is removed from negative cache
        updated_cache = json.loads(cache_file.read_text(encoding="utf-8"))
        assert recent_404_date.strftime("%Y-%m-%d") not in updated_cache
        assert "2025-01-01" in updated_cache
    finally:
        server.shutdown()
        server.server_close()


def test_obtener_fechas_faltantes_respects_ttl_and_corrupt_cache(tmp_path, monkeypatch):
    base_dir = tmp_path / "cndc"
    base_dir.mkdir(parents=True)
    monkeypatch.setattr(scrap_cndc, "RUTA_BASE", base_dir)

    now = datetime(2024, 9, 20, 12, 0, 0, tzinfo=timezone.utc)
    fresh_ts = (now - timedelta(days=5)).isoformat()
    expired_ts = (now - timedelta(days=120)).isoformat()

    cache = {
        "2024-09-01": {"date": "2024-09-01", "last_checked": fresh_ts},
        "2024-09-02": {"date": "2024-09-02", "last_checked": expired_ts},
        "2024-09-18": {"date": "2024-09-18", "last_checked": fresh_ts},  # within 7 days
    }
    scrap_cndc.guardar_cache_no_disponibles(cache)

    faltantes = scrap_cndc.obtener_fechas_faltantes_cndc(
        recheck_window_days=7,
        cache_ttl_days=90,
        ahora=now.replace(tzinfo=None),
    )
    faltantes_str = {d.strftime("%Y-%m-%d") for d in faltantes}

    assert "2024-09-01" not in faltantes_str  # skipped (old + fresh cache)
    assert "2024-09-02" in faltantes_str  # retried (expired TTL)
    assert "2024-09-18" in faltantes_str  # retried (within 7-day recheck window)

    # Corrupt cache file should fall back cleanly to empty cache
    (base_dir / ".unavailable_dates.json").write_text("{corrupt json", encoding="utf-8")
    assert scrap_cndc.cargar_cache_no_disponibles() == {}


# =============================================================================
# 5. Regression benchmark: sequential fixed-order baseline vs optimized pool
# =============================================================================


def test_benchmark_year_routed_pool_beats_sequential_baseline(tmp_path, monkeypatch):
    # 12 synthetic dates: 4 in 2024, 4 in 2025, 4 in 2026
    fechas = [
        datetime(2024, 9, d) for d in range(1, 5)
    ] + [
        datetime(2025, 5, d) for d in range(1, 5)
    ] + [
        datetime(2026, 2, d) for d in range(1, 5)
    ]

    payloads = {}
    for dt in fechas:
        ddmmyy = dt.strftime("%d%m%y")
        if dt.year == 2024:
            payloads[f"/legacy/deener_{ddmmyy}.zip"] = _crear_zip_cndc_bytes(ddmmyy)
        elif dt.year == 2025:
            payloads[f"/wp/2025/deener_{ddmmyy}.zip"] = _crear_zip_cndc_bytes(ddmmyy)
        else:
            payloads[f"/wp/2026/02/deener_{ddmmyy}.xlsx"] = _crear_workbook_cndc_bytes()

    latency_s = 0.02
    request_counter = {"count": 0}
    lock = threading.Lock()

    class LatencyHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            time.sleep(latency_s)
            with lock:
                request_counter["count"] += 1
            data = payloads.get(self.path)
            if data is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    server, port = _start_threaded_server(LatencyHandler)
    try:
        new_url = f"http://127.0.0.1:{port}/wp/{{year}}/{{month}}/deener_{{ddmmyy}}.xlsx"
        wp2025_url = f"http://127.0.0.1:{port}/wp/{{year}}/deener_{{ddmmyy}}.zip"
        old_url = f"http://127.0.0.1:{port}/legacy/deener_{{ddmmyy}}.zip"

        # --- Sequential fixed 2026-first baseline (original algorithm) ---
        baseline_dir = tmp_path / "baseline"
        baseline_dir.mkdir()
        request_counter["count"] = 0
        t0 = time.perf_counter()
        with requests.Session() as sess:
            for dt in fechas:
                y, m, ddmmyy = dt.strftime("%Y"), dt.strftime("%m"), dt.strftime("%d%m%y")
                fixed_urls = [
                    (new_url.format(year=y, month=m, ddmmyy=ddmmyy), f"deener_{ddmmyy}.xlsx"),
                    (new_url.format(year=y, month=m, ddmmyy=ddmmyy).replace(".xlsx", ".xls"), f"deener_{ddmmyy}.xls"),
                    (wp2025_url.format(year=y, ddmmyy=ddmmyy), f"deener_{ddmmyy}.zip"),
                    (old_url.format(ddmmyy=ddmmyy), f"deener_{ddmmyy}.zip"),
                ]
                for url, fname in fixed_urls:
                    if scrap_cndc.descargar_archivo_con_limite(
                        sess, url, baseline_dir / dt.strftime("%Y-%m-%d") / fname
                    ):
                        break
                time.sleep(0.1)
        baseline_elapsed = time.perf_counter() - t0
        baseline_requests = request_counter["count"]

        # --- Optimized year-routed bounded thread pool ---
        opt_dir = tmp_path / "optimized"
        monkeypatch.setattr(scrap_cndc, "RUTA_BASE", opt_dir)
        monkeypatch.setattr(scrap_cndc, "obtener_fechas_faltantes_cndc", lambda: fechas)
        _patch_base_urls(monkeypatch, port)

        request_counter["count"] = 0
        t1 = time.perf_counter()
        scrap_cndc.descargar_incremental(max_workers=6)
        opt_elapsed = time.perf_counter() - t1
        opt_requests = request_counter["count"]

        # Baseline probes 4*4 (2024) + 4*3 (2025) + 4*1 (2026) = 32 requests
        assert baseline_requests == 32
        # Optimized issues exactly 1 request per date (0 wasted year-mismatch probes)
        assert opt_requests == 12
        # Wall-clock runtime drops by at least 75% (> 4x speedup)
        reduction = 1.0 - (opt_elapsed / baseline_elapsed)
        assert reduction >= 0.75, (
            f"Expected >= 75% runtime reduction, got {reduction:.1%} "
            f"(baseline={baseline_elapsed:.3f}s, optimized={opt_elapsed:.3f}s)"
        )
    finally:
        server.shutdown()
        server.server_close()


# =============================================================================
# 6. End-to-end compatibility with procesar_datos.py
# =============================================================================


def test_downloaded_files_and_negative_cache_process_cleanly_in_procesar_datos(
    tmp_path, monkeypatch
):
    fechas = [
        datetime(2024, 9, 10),
        datetime(2025, 5, 11),
        datetime(2026, 2, 12),
        datetime(2025, 5, 12),  # 404 -> triggers .unavailable_dates.json creation
    ]
    payloads = {
        "/legacy/deener_100924.zip": _crear_zip_cndc_bytes("100924", subestacion="SE_SUR", mw_base=18.0),
        "/wp/2025/deener_110525.zip": _crear_zip_cndc_bytes("110525", subestacion="SE_SUR", mw_base=20.0),
        "/wp/2026/02/deener_120226.xlsx": _crear_workbook_cndc_bytes(subestacion="SE_SUR", mw_base=22.0),
    }

    class EndToEndHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = payloads.get(self.path)
            if data is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    server, port = _start_threaded_server(EndToEndHandler)
    try:
        raw_dir = tmp_path / "data" / "cndc"
        out_dir = tmp_path / "data" / "SE_Carga_3min"
        parquet_dir = tmp_path / "data" / "SE_Carga_3min_parquet"
        sub_csv = tmp_path / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"
        sub_csv.parent.mkdir(parents=True)
        pd.DataFrame({"Subestacion": ["SE_SUR"]}).to_csv(sub_csv, index=False)

        monkeypatch.setattr(scrap_cndc, "RUTA_BASE", raw_dir)
        monkeypatch.setattr(scrap_cndc, "obtener_fechas_faltantes_cndc", lambda: fechas)
        _patch_base_urls(monkeypatch, port)

        scrap_cndc.descargar_incremental(max_workers=4)

        assert (raw_dir / ".unavailable_dates.json").exists()

        monkeypatch.setattr(procesar_datos, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(procesar_datos, "RUTA_DATOS_RAW", raw_dir)
        monkeypatch.setattr(procesar_datos, "RUTA_SALIDA", out_dir)
        monkeypatch.setattr(procesar_datos, "RUTA_SALIDA_PARQUET", parquet_dir)
        monkeypatch.setattr(procesar_datos, "ARCHIVO_SUBESTACIONES", sub_csv)

        procesar_datos.main_procesamiento()

        parquet_out = parquet_dir / "SE_SUR_3min.parquet"
        assert parquet_out.exists()
        df_out = pd.read_parquet(parquet_out)
        assert not df_out.empty
        fechas_procesadas = set(
            pd.to_datetime(df_out["Timestamp"]).dt.strftime("%Y-%m-%d").unique()
        )
        assert {"2024-09-10", "2025-05-11", "2026-02-12"}.issubset(fechas_procesadas)
    finally:
        server.shutdown()
        server.server_close()
