import http.server
import io
import socketserver
import threading
import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
import requests

from src.etl import procesar_datos, scrap_cndc


def _crear_workbook_cndc_bytes(subestacion="SE_TEST", mw_base=10.5):
    """Genera un archivo .xlsx válido en memoria con el formato esperado por CNDC."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Retiros"

    horas = [f"{h:02d}:00" for h in range(1, 25)]
    ws.append(["BOLETIN DIARIO CNDC"])
    ws.append(["RETIROS (MWh)", "MAXIMA", "HORA", *horas])
    ws.append([subestacion, mw_base + 2.0, "19:00", *[mw_base + (i % 3) for i in range(24)]])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class _ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


def _start_http_server(handler_cls):
    server = _ReusableTCPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


# =============================================================================
# Tests de límites de descarga HTTP (src/etl/scrap_cndc.py)
# =============================================================================


def test_http_rejects_oversized_content_length(tmp_path):
    """Rechaza respuestas cuya cabecera Content-Length excede el límite sin leer el cuerpo."""

    class OversizedHeaderHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(30 * 1024 * 1024))
            self.end_headers()
            # No es necesario enviar los 30 MiB; el cliente debe cortar al leer cabeceras.

        def log_message(self, format, *args):
            pass

    server, port = _start_http_server(OversizedHeaderHandler)
    try:
        destino = tmp_path / "2026-01-01" / "deener_010126.xlsx"
        session = requests.Session()
        ok = scrap_cndc.descargar_archivo_con_limite(
            session,
            f"http://127.0.0.1:{port}/deener_010126.xlsx",
            destino,
            max_bytes=1024 * 1024,
        )
        assert ok is False
        assert not destino.exists()
        assert list(tmp_path.rglob(".tmp_cndc_*")) == []
    finally:
        server.shutdown()
        server.server_close()


def test_http_rejects_oversized_stream_without_content_length(tmp_path):
    """Rechaza respuestas chunked sin Content-Length cuando el flujo supera el límite y borra temporales."""

    class ChunkedOversizedHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            chunk_data = b"A" * 65536
            chunk_header = f"{len(chunk_data):x}\r\n".encode("ascii")
            try:
                for _ in range(40):  # ~2.5 MiB
                    self.wfile.write(chunk_header + chunk_data + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, format, *args):
            pass

    server, port = _start_http_server(ChunkedOversizedHandler)
    try:
        destino = tmp_path / "2026-01-02" / "deener_020126.xlsx"
        session = requests.Session()
        ok = scrap_cndc.descargar_archivo_con_limite(
            session,
            f"http://127.0.0.1:{port}/deener_020126.xlsx",
            destino,
            max_bytes=512 * 1024,
        )
        assert ok is False
        assert not destino.exists()
        assert list(tmp_path.rglob(".tmp_cndc_*")) == []
    finally:
        server.shutdown()
        server.server_close()


def test_http_rejects_small_response_at_or_below_1000_bytes(tmp_path):
    """Rechaza respuestas de 1000 bytes o menos y limpia el archivo temporal."""

    class SmallHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            payload = b"X" * 1000
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    server, port = _start_http_server(SmallHandler)
    try:
        destino = tmp_path / "2026-01-03" / "deener_030126.xlsx"
        session = requests.Session()
        ok = scrap_cndc.descargar_archivo_con_limite(
            session,
            f"http://127.0.0.1:{port}/deener_030126.xlsx",
            destino,
        )
        assert ok is False
        assert not destino.exists()
        assert list(tmp_path.rglob(".tmp_cndc_*")) == []
    finally:
        server.shutdown()
        server.server_close()


def test_http_accepts_valid_response(tmp_path):
    """Descarga y guarda correctamente una respuesta válida dentro de los límites."""
    valid_bytes = _crear_workbook_cndc_bytes()
    assert len(valid_bytes) > 1000

    class ValidHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(valid_bytes)))
            self.end_headers()
            self.wfile.write(valid_bytes)

        def log_message(self, format, *args):
            pass

    server, port = _start_http_server(ValidHandler)
    try:
        destino = tmp_path / "2026-01-04" / "deener_040126.xlsx"
        session = requests.Session()
        ok = scrap_cndc.descargar_archivo_con_limite(
            session,
            f"http://127.0.0.1:{port}/deener_040126.xlsx",
            destino,
        )
        assert ok is True
        assert destino.exists()
        assert destino.read_bytes() == valid_bytes
        assert list(tmp_path.rglob(".tmp_cndc_*")) == []
    finally:
        server.shutdown()
        server.server_close()


def test_regression_part_b_60mib_http_response_rejected(tmp_path, monkeypatch):
    """
    Regresión Parte B: Una respuesta HTTP de 60 MiB desde un servidor local debe ser
    rechazada y no guardada por scrap_cndc.descargar_incremental().
    """
    total_size = 60 * 1024 * 1024

    class LargeResponseHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(total_size))
            self.end_headers()
            block = b"\x00" * (1024 * 1024)
            sent = 0
            try:
                while sent < total_size:
                    self.wfile.write(block)
                    sent += len(block)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, format, *args):
            pass

    server, port = _start_http_server(LargeResponseHandler)
    try:
        base_dir = tmp_path / "cndc"
        monkeypatch.setattr(scrap_cndc, "RUTA_BASE", base_dir)
        monkeypatch.setattr(
            scrap_cndc,
            "obtener_fechas_faltantes_cndc",
            lambda: [datetime(2026, 1, 1)],
        )
        monkeypatch.setattr(
            scrap_cndc,
            "NEW_BASE_URL",
            f"http://127.0.0.1:{port}/{{year}}/{{month}}/deener_{{ddmmyy}}.xlsx",
        )
        monkeypatch.setattr(
            scrap_cndc,
            "WP_ZIP_2025_URL",
            f"http://127.0.0.1:{port}/{{year}}/deener_{{ddmmyy}}.zip",
        )
        monkeypatch.setattr(
            scrap_cndc,
            "OLD_BASE_URL",
            f"http://127.0.0.1:{port}/old/deener_{{ddmmyy}}.zip",
        )

        scrap_cndc.descargar_incremental()

        saved_files = list(base_dir.rglob("deener_*"))
        assert saved_files == []
        assert list(base_dir.rglob(".tmp_cndc_*")) == []
    finally:
        server.shutdown()
        server.server_close()


# =============================================================================
# Tests de validación ZIP y XLSX (src/etl/procesar_datos.py)
# =============================================================================


def test_regression_part_a_zip_bomb_rejected_before_decompression(tmp_path, monkeypatch):
    """
    Regresión Parte A: Un miembro .xlsx de 60 MiB descomprimidos dentro de un .zip de ~61 KB
    debe ser rechazado antes de descomprimirse.
    """
    raw_dir = tmp_path / "data" / "cndc"
    out_dir = tmp_path / "data" / "SE_Carga_3min"
    parquet_dir = tmp_path / "data" / "SE_Carga_3min_parquet"
    day_dir = raw_dir / "2026-01-01"
    day_dir.mkdir(parents=True)

    zip_path = day_dir / "deener_010126.zip"
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        zf.writestr("deener_010126.xlsx", b"\x00" * (60 * 1024 * 1024))

    monkeypatch.setattr(procesar_datos, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(procesar_datos, "RUTA_DATOS_RAW", raw_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA", out_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA_PARQUET", parquet_dir)
    monkeypatch.setattr(
        procesar_datos,
        "ARCHIVO_SUBESTACIONES",
        tmp_path / "no_existe.csv",
    )

    decompressed_bytes_read = 0
    orig_read = zipfile.ZipExtFile.read

    def counting_read(self, n=-1):
        nonlocal decompressed_bytes_read
        data = orig_read(self, n)
        decompressed_bytes_read += len(data)
        return data

    monkeypatch.setattr(zipfile.ZipExtFile, "read", counting_read)

    procesar_datos.main_procesamiento()

    assert decompressed_bytes_read == 0
    assert decompressed_bytes_read < 50 * 1024 * 1024


def test_zip_rejects_high_compression_ratio(tmp_path):
    """Rechaza un ZIP con razón de compresión superior a 100:1 incluso si pesa menos de 50 MiB."""
    zip_path = tmp_path / "high_ratio.zip"
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        zf.writestr("deener_010126.xlsx", b"\x00" * (5 * 1024 * 1024))

    with zipfile.ZipFile(zip_path, "r") as zf:
        with pytest.raises(procesar_datos.ArchiveLimitError, match="razón de compresión"):
            procesar_datos.validar_archivo_zip(zf)


def test_zip_rejects_excessive_entry_count(tmp_path):
    """Rechaza un ZIP que contiene más entradas que el límite permitido."""
    zip_path = tmp_path / "many_entries.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for i in range(procesar_datos.MAX_ZIP_ENTRIES + 1):
            zf.writestr(f"file_{i}.txt", b"ok")

    with zipfile.ZipFile(zip_path, "r") as zf:
        with pytest.raises(procesar_datos.ArchiveLimitError, match="límite de entradas"):
            procesar_datos.validar_archivo_zip(zf)


def test_zip_rejects_cumulative_uncompressed_size(tmp_path):
    """Rechaza un ZIP cuyo tamaño acumulado entre entradas excede el límite."""
    zip_path = tmp_path / "cumulative.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("a.bin", b"A" * 600)
        zf.writestr("b.bin", b"B" * 600)

    with zipfile.ZipFile(zip_path, "r") as zf:
        with pytest.raises(procesar_datos.ArchiveLimitError, match="acumulado"):
            procesar_datos.validar_archivo_zip(zf, max_uncompressed_bytes=1000)


def test_xlsx_rejects_oversized_inner_xml_part(tmp_path):
    """Rechaza un .xlsx cuya parte XML interna es una bomba de compresión antes de openpyxl."""
    xlsx_path = tmp_path / "xml_bomb.xlsx"
    with zipfile.ZipFile(
        xlsx_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        zf.writestr("xl/worksheets/sheet1.xml", b" " * (60 * 1024 * 1024))

    with pytest.raises(procesar_datos.ArchiveLimitError):
        procesar_datos.validar_y_cargar_excel(xlsx_path, nombre=xlsx_path.name)

    # También debe retornar None de forma segura si se llama directamente a procesar_excel_a_tidy
    result = procesar_datos.procesar_excel_a_tidy(xlsx_path, "2026-01-01", None)
    assert result is None


def test_nested_zip_containing_xlsx_xml_bomb_rejected_before_openpyxl(tmp_path, monkeypatch):
    """Rechaza un .xlsx con bomba XML interna empaquetado dentro de un .zip externo válido."""
    raw_dir = tmp_path / "data" / "cndc"
    out_dir = tmp_path / "data" / "SE_Carga_3min"
    parquet_dir = tmp_path / "data" / "SE_Carga_3min_parquet"
    day_dir = raw_dir / "2026-01-05"
    day_dir.mkdir(parents=True)

    inner_buf = io.BytesIO()
    with zipfile.ZipFile(
        inner_buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as inner_zf:
        inner_zf.writestr("xl/worksheets/sheet1.xml", b" " * (60 * 1024 * 1024))

    outer_zip = day_dir / "deener_050126.zip"
    with zipfile.ZipFile(outer_zip, "w", compression=zipfile.ZIP_STORED) as outer_zf:
        outer_zf.writestr("deener_050126.xlsx", inner_buf.getvalue())

    monkeypatch.setattr(procesar_datos, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(procesar_datos, "RUTA_DATOS_RAW", raw_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA", out_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA_PARQUET", parquet_dir)
    monkeypatch.setattr(procesar_datos, "ARCHIVO_SUBESTACIONES", tmp_path / "no_existe.csv")

    called_read_excel = False

    def fail_if_called(*args, **kwargs):
        nonlocal called_read_excel
        called_read_excel = True
        raise AssertionError("pd.read_excel no debería invocarse para un .xlsx malicioso")

    monkeypatch.setattr(pd, "read_excel", fail_if_called)

    procesar_datos.main_procesamiento()
    assert called_read_excel is False


def test_legacy_xls_checks_raw_size_without_zip_error(tmp_path):
    """Archivos binarios .xls heredados verifican tamaño bruto sin fallar por no ser ZIP."""
    small_xls = tmp_path / "small.xls"
    small_xls.write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 2048)

    buf = procesar_datos.validar_y_cargar_excel(
        small_xls, nombre=small_xls.name, max_bytes=10 * 1024
    )
    assert isinstance(buf, io.BytesIO)
    assert buf.getbuffer().nbytes == 2052

    oversized_xls = tmp_path / "huge.xls"
    oversized_xls.write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 5000)
    with pytest.raises(procesar_datos.ArchiveLimitError):
        procesar_datos.validar_y_cargar_excel(
            oversized_xls, nombre=oversized_xls.name, max_bytes=4096
        )


def test_valid_cndc_workbooks_direct_and_zipped_process_end_to_end(tmp_path, monkeypatch):
    """Verifica que libros CNDC válidos (directo .xlsx y dentro de .zip) se procesan normalmente."""
    raw_dir = tmp_path / "data" / "cndc"
    out_dir = tmp_path / "data" / "SE_Carga_3min"
    parquet_dir = tmp_path / "data" / "SE_Carga_3min_parquet"

    # Día 1: .xlsx dentro de .zip
    day1 = raw_dir / "2026-01-01"
    day1.mkdir(parents=True)
    wb1_bytes = _crear_workbook_cndc_bytes(subestacion="SE_NORTE", mw_base=20.0)
    with zipfile.ZipFile(day1 / "deener_010126.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("deener_010126.xlsx", wb1_bytes)

    # Día 2: .xlsx directo
    day2 = raw_dir / "2026-01-02"
    day2.mkdir(parents=True)
    wb2_bytes = _crear_workbook_cndc_bytes(subestacion="SE_NORTE", mw_base=25.0)
    (day2 / "deener_020126.xlsx").write_bytes(wb2_bytes)

    sub_csv = tmp_path / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"
    sub_csv.parent.mkdir(parents=True)
    pd.DataFrame({"Subestacion": ["SE_NORTE"]}).to_csv(sub_csv, index=False)

    monkeypatch.setattr(procesar_datos, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(procesar_datos, "RUTA_DATOS_RAW", raw_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA", out_dir)
    monkeypatch.setattr(procesar_datos, "RUTA_SALIDA_PARQUET", parquet_dir)
    monkeypatch.setattr(procesar_datos, "ARCHIVO_SUBESTACIONES", sub_csv)

    procesar_datos.main_procesamiento()

    parquet_out = parquet_dir / "SE_NORTE_3min.parquet"
    assert parquet_out.exists()

    df_out = pd.read_parquet(parquet_out)
    assert not df_out.empty
    assert set(df_out["Subestacion"].unique()) == {"SE_NORTE"}
    fechas = set(pd.to_datetime(df_out["Timestamp"]).dt.strftime("%Y-%m-%d").unique())
    assert "2026-01-01" in fechas
    assert "2026-01-02" in fechas
