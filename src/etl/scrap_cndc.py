from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import time

import requests
from requests.adapters import HTTPAdapter

from src.etl.atomic_io import write_text_atomic

# --- CONFIGURACIÓN ---
# Definir raíz del proyecto (2 niveles arriba: src/etl -> src -> root)
PROJECT_ROOT = Path(__file__).resolve().parents[2]

RUTA_BASE = PROJECT_ROOT / "data" / "cndc"

# Límites de seguridad para descargas HTTP
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024  # 25 MiB
MIN_DOWNLOAD_BYTES = 1001  # Rechazar respuestas de 1000 bytes o menos
DOWNLOAD_CHUNK_SIZE = 65536  # 64 KiB

# Concurrencia y caché negativa
DEFAULT_MAX_WORKERS = 6
DEFAULT_RECHECK_WINDOW_DAYS = 7
DEFAULT_CACHE_TTL_DAYS = 90
UNAVAILABLE_CACHE_FILENAME = ".unavailable_dates.json"
RATE_LIMIT_BACKOFF_SECONDS = 0.5

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}

# Patrón 1: WordPress 2026 XLSX directo (sin compresión)
NEW_BASE_URL = "https://www.cndc.bo/wp-content/uploads/mem/estadisticas/diaria/{year}/{month}/deener_{ddmmyy}.xlsx"
# Patrón 2: WordPress 2025 ZIP (sin subcarpeta de mes)
WP_ZIP_2025_URL = "https://www.cndc.bo/wp-content/uploads/mem/estadisticas/diaria/{year}/deener_{ddmmyy}.zip"
# Patrón 3: Antiguo directo ZIP
OLD_BASE_URL = "https://www.cndc.bo/media/archivos/boletindiario/deener_{ddmmyy}.zip"


def construir_urls_candidatas(fecha):
    """
    Construye la lista ordenada de tuplas (url, nombre_archivo) para una fecha,
    enrutando primero el patrón correspondiente al año objetivo y manteniendo
    los demás patrones como fallbacks.
    """
    year_4d = fecha.strftime("%Y")
    month_2d = fecha.strftime("%m")
    ddmmyy = fecha.strftime("%d%m%y")

    xlsx_url = NEW_BASE_URL.format(year=year_4d, month=month_2d, ddmmyy=ddmmyy)
    xlsx_candidate = (xlsx_url, f"deener_{ddmmyy}.xlsx")
    xls_candidate = (xlsx_url.replace(".xlsx", ".xls"), f"deener_{ddmmyy}.xls")
    wp_zip_candidate = (
        WP_ZIP_2025_URL.format(year=year_4d, ddmmyy=ddmmyy),
        f"deener_{ddmmyy}.zip",
    )
    old_zip_candidate = (
        OLD_BASE_URL.format(ddmmyy=ddmmyy),
        f"deener_{ddmmyy}.zip",
    )

    if fecha.year <= 2024:
        return [old_zip_candidate, wp_zip_candidate, xlsx_candidate, xls_candidate]
    if fecha.year == 2025:
        return [wp_zip_candidate, xlsx_candidate, xls_candidate, old_zip_candidate]
    return [xlsx_candidate, xls_candidate, wp_zip_candidate, old_zip_candidate]


def obtener_ruta_cache_no_disponibles():
    """Retorna la ruta del archivo JSON de caché negativa dentro de RUTA_BASE."""
    return Path(RUTA_BASE) / UNAVAILABLE_CACHE_FILENAME


def cargar_cache_no_disponibles(cache_path=None):
    """Carga el archivo de fechas confirmadas como no disponibles (404)."""
    ruta = Path(cache_path) if cache_path is not None else obtener_ruta_cache_no_disponibles()
    if not ruta.exists():
        return {}
    try:
        raw = json.loads(ruta.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        return raw
    except (OSError, ValueError) as exc:
        print(f" [WARN] No se pudo leer caché negativa ({ruta}): {exc}")
        return {}


def guardar_cache_no_disponibles(cache, cache_path=None):
    """Persiste la caché negativa de forma atómica."""
    ruta = Path(cache_path) if cache_path is not None else obtener_ruta_cache_no_disponibles()
    payload = json.dumps(cache, indent=2, sort_keys=True) + "\n"
    write_text_atomic(ruta, payload, encoding="utf-8")


def _parse_iso_utc(ts_raw):
    if not isinstance(ts_raw, str) or not ts_raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(ts_raw.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def fecha_excluida_por_cache(
    fecha,
    cache,
    ahora=None,
    recheck_window_days=DEFAULT_RECHECK_WINDOW_DAYS,
    cache_ttl_days=DEFAULT_CACHE_TTL_DAYS,
):
    """
    Determina si `fecha` debe omitirse según la caché negativa.
    Solo excluye fechas fuera de la ventana reciente (`recheck_window_days`)
    cuya entrada en caché no haya expirado (`cache_ttl_days`).
    """
    fecha_str = fecha.strftime("%Y-%m-%d")
    entry = cache.get(fecha_str)
    if entry is None:
        return False

    now_dt = ahora if ahora is not None else datetime.now()
    edad_dias = (now_dt.date() - fecha.date()).days
    if edad_dias <= recheck_window_days:
        return False

    if isinstance(entry, dict):
        ts_raw = entry.get("last_checked") or entry.get("checked_at")
    elif isinstance(entry, str):
        ts_raw = entry
    else:
        return False

    checked_at = _parse_iso_utc(ts_raw)
    if checked_at is None:
        return False

    if cache_ttl_days is not None:
        if ahora is None:
            now_utc = datetime.now(timezone.utc)
        elif ahora.tzinfo is None:
            now_utc = ahora.replace(tzinfo=timezone.utc)
        else:
            now_utc = ahora.astimezone(timezone.utc)
        if (now_utc - checked_at) > timedelta(days=cache_ttl_days):
            return False

    return True


def _resolver_max_workers(max_workers=None):
    if max_workers is not None:
        return max(1, int(max_workers))
    raw = os.environ.get("CNDC_MAX_WORKERS")
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return DEFAULT_MAX_WORKERS


def _crear_session(pool_size=DEFAULT_MAX_WORKERS):
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(DEFAULT_HEADERS)
    return session


def _descargar_archivo_con_estado(
    session,
    url,
    destino,
    max_bytes=MAX_DOWNLOAD_BYTES,
    min_bytes=MIN_DOWNLOAD_BYTES,
    chunk_size=DOWNLOAD_CHUNK_SIZE,
    timeout=12,
):
    """
    Descarga una URL por streaming en un archivo temporal aplicando un límite
    estricto de bytes (tanto por cabecera Content-Length como durante el flujo).
    Retorna (True, 200) si el archivo fue validado y guardado en `destino`,
    o (False, status_code) en caso contrario.
    """
    destino = Path(destino)
    tmp_path = None

    try:
        with session.get(url, stream=True, timeout=timeout) as resp:
            status_code = getattr(resp, "status_code", None)
            if status_code != 200:
                return False, status_code

            content_length_raw = resp.headers.get("Content-Length")
            if content_length_raw is not None:
                try:
                    content_length = int(content_length_raw.strip())
                except (ValueError, AttributeError):
                    content_length = None

                if content_length is not None and content_length > max_bytes:
                    print(
                        f" [WARN] Descarga rechazada ({url}): Content-Length "
                        f"{content_length} excede el límite de {max_bytes} bytes."
                    )
                    return False, status_code

            tmp_dir = destino.parent if destino.parent.exists() else destino.parent.parent
            tmp_dir.mkdir(parents=True, exist_ok=True)

            total_bytes = 0
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=tmp_dir, prefix=".tmp_cndc_", delete=False
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                for chunk in resp.iter_content(chunk_size=chunk_size):
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        print(
                            f" [WARN] Descarga abortada ({url}): flujo excedió "
                            f"el límite de {max_bytes} bytes."
                        )
                        return False, status_code
                    tmp_file.write(chunk)

            if total_bytes < min_bytes:
                return False, status_code

            destino.parent.mkdir(parents=True, exist_ok=True)
            tmp_path.replace(destino)
            tmp_path = None
            return True, status_code
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def descargar_archivo_con_limite(
    session,
    url,
    destino,
    max_bytes=MAX_DOWNLOAD_BYTES,
    min_bytes=MIN_DOWNLOAD_BYTES,
    chunk_size=DOWNLOAD_CHUNK_SIZE,
    timeout=12,
):
    """
    Descarga una URL por streaming en un archivo temporal aplicando un límite
    estricto de bytes (tanto por cabecera Content-Length como durante el flujo).
    Retorna True si el archivo fue validado y guardado en `destino`, False en caso contrario.
    """
    ok, _ = _descargar_archivo_con_estado(
        session,
        url,
        destino,
        max_bytes=max_bytes,
        min_bytes=min_bytes,
        chunk_size=chunk_size,
        timeout=timeout,
    )
    return ok


def obtener_fechas_faltantes_cndc(
    recheck_window_days=DEFAULT_RECHECK_WINDOW_DAYS,
    cache_ttl_days=DEFAULT_CACHE_TTL_DAYS,
    ahora=None,
):
    """
    Escanea desde 2024-09-01 hasta hoy y retorna una lista de fechas (datetime)
    cuyas carpetas en data/cndc/ no existen o están vacías, excluyendo las fechas
    confirmadas como no disponibles en la caché negativa fuera de la ventana
    reciente de reintento.
    """
    fecha_inicio = datetime(2024, 9, 1)
    fecha_fin = ahora if ahora is not None else datetime.now()
    fecha_fin_naive = fecha_fin.replace(tzinfo=None)
    cache = cargar_cache_no_disponibles()
    cur = fecha_inicio
    faltantes = []

    while cur <= fecha_fin_naive:
        fecha_dir = Path(RUTA_BASE) / cur.strftime("%Y-%m-%d")
        if not fecha_dir.exists() or not any(fecha_dir.iterdir()):
            if not fecha_excluida_por_cache(
                cur,
                cache,
                ahora=fecha_fin,
                recheck_window_days=recheck_window_days,
                cache_ttl_days=cache_ttl_days,
            ):
                faltantes.append(cur)
        cur += timedelta(days=1)

    return faltantes


def _descargar_fecha(fecha_actual, obtener_session):
    """
    Intenta descargar el boletín CNDC para `fecha_actual` siguiendo el orden
    de URLs basado en el año. Retorna un dict con el resultado de la fecha.
    """
    fecha_dir = fecha_actual.strftime("%Y-%m-%d")
    urls_a_probar = construir_urls_candidatas(fecha_actual)
    session = obtener_session()

    all_404 = True
    for url, nombre_archivo in urls_a_probar:
        archivo_path = Path(RUTA_BASE) / fecha_dir / nombre_archivo
        try:
            ok, status_code = _descargar_archivo_con_estado(session, url, archivo_path)
            if ok:
                return {
                    "fecha_dir": fecha_dir,
                    "descargado": True,
                    "nombre_archivo": nombre_archivo,
                    "all_404": False,
                }
            if status_code != 404:
                all_404 = False
                if status_code == 429 and RATE_LIMIT_BACKOFF_SECONDS > 0:
                    time.sleep(RATE_LIMIT_BACKOFF_SECONDS)
        except Exception:
            all_404 = False
            continue

    return {
        "fecha_dir": fecha_dir,
        "descargado": False,
        "nombre_archivo": None,
        "all_404": all_404,
    }


def descargar_incremental(
    max_workers=None,
    recheck_window_days=None,
    cache_ttl_days=None,
):
    print("[INFO] ACTUALIZANDO CNDC (SCANNER DE FECHAS FALTANTES)...")

    Path(RUTA_BASE).mkdir(parents=True, exist_ok=True)

    if recheck_window_days is None and cache_ttl_days is None:
        fechas_a_descargar = obtener_fechas_faltantes_cndc()
    else:
        kwargs = {}
        if recheck_window_days is not None:
            kwargs["recheck_window_days"] = recheck_window_days
        if cache_ttl_days is not None:
            kwargs["cache_ttl_days"] = cache_ttl_days
        fechas_a_descargar = obtener_fechas_faltantes_cndc(**kwargs)

    print(f"[DATE] Detectadas {len(fechas_a_descargar)} fechas pendientes por descargar.")

    if not fechas_a_descargar:
        print("[OK] Todos los días requeridos ya están descargados en data/cndc.")
        return

    workers = min(_resolver_max_workers(max_workers), len(fechas_a_descargar))
    thread_local = threading.local()
    sessions_lock = threading.Lock()
    created_sessions = []

    def obtener_session():
        sess = getattr(thread_local, "session", None)
        if sess is None:
            sess = _crear_session(pool_size=workers)
            thread_local.session = sess
            with sessions_lock:
                created_sessions.append(sess)
        return sess

    cache = cargar_cache_no_disponibles()
    cache_modificado = False
    count_ok = 0

    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(_descargar_fecha, fecha_actual, obtener_session): fecha_actual
                for fecha_actual in fechas_a_descargar
            }
            for future in as_completed(futures):
                resultado = future.result()
                fecha_dir = resultado["fecha_dir"]
                if resultado["descargado"]:
                    print(f" [DOWN] {fecha_dir} -> [OK {resultado['nombre_archivo']}]")
                    count_ok += 1
                    if fecha_dir in cache:
                        del cache[fecha_dir]
                        cache_modificado = True
                else:
                    print(f" [DOWN] {fecha_dir} -> [X No disponible]")
                    if resultado["all_404"]:
                        cache[fecha_dir] = {
                            "date": fecha_dir,
                            "last_checked": datetime.now(timezone.utc).isoformat(),
                        }
                        cache_modificado = True
    finally:
        for sess in created_sessions:
            try:
                sess.close()
            except Exception:
                pass
        if cache_modificado:
            guardar_cache_no_disponibles(cache)

    print(f"[FIN] Descarga de CNDC terminada. Se descargaron {count_ok} días nuevos.")


if __name__ == "__main__":
    descargar_incremental()
