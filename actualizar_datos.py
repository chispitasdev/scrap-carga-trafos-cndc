import errno
import fcntl
import os
import time

from src.config import PROJECT_ROOT
from src.etl import procesar_datos
from src.etl import scrap_clima
from src.etl import scrap_cndc
from src.etl.atomic_io import write_text_atomic

LOCK_FILE = PROJECT_ROOT / "data" / ".etl_refresh.lock"
LAST_RUN_FILE = PROJECT_ROOT / "data" / ".etl_last_run"
DEFAULT_COOLDOWN_SECONDS = 300


def _get_cooldown_seconds(override=None) -> float:
    if override is not None:
        return max(0.0, float(override))
    raw = os.environ.get("CNDC_ETL_COOLDOWN_SECONDS")
    if raw is None:
        return float(DEFAULT_COOLDOWN_SECONDS)
    try:
        return max(0.0, float(raw))
    except ValueError:
        return float(DEFAULT_COOLDOWN_SECONDS)


def _read_last_run_timestamp() -> float | None:
    try:
        content = LAST_RUN_FILE.read_text(encoding="utf-8").strip()
        return float(content) if content else None
    except (OSError, ValueError):
        return None


def main(cooldown_seconds: float | None = None) -> bool:
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(LOCK_FILE, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                print("[SKIP] Ya existe una actualización en ejecución.")
                return False
            raise

        try:
            cooldown = _get_cooldown_seconds(cooldown_seconds)
            if cooldown > 0:
                last_run = _read_last_run_timestamp()
                if last_run is not None:
                    elapsed = time.time() - last_run
                    if elapsed < cooldown:
                        remaining = int(cooldown - elapsed)
                        print(
                            f"[SKIP] Cooldown activo ({remaining}s restantes desde la última actualización)."
                        )
                        return False

            print("=== INICIANDO ACTUALIZACIÓN COMPLETA DEL SISTEMA ===")

            # PASO 1: Descargar nuevos datos del CNDC
            print("\n--- PASO 1: DESCARGA CNDC ---")
            scrap_cndc.descargar_incremental()

            # PASO 2: Procesar los excels descargados
            print("\n--- PASO 2: PROCESAMIENTO Y LIMPIEZA ---")
            procesar_datos.main_procesamiento()

            # PASO 3: Descargar clima para los nuevos datos
            print("\n--- PASO 3: DESCARGA DE CLIMA ---")
            scrap_clima.main()

            write_text_atomic(LAST_RUN_FILE, f"{time.time():.6f}\n")
            print("\n=== ¡TODO ACTUALIZADO EXITOSAMENTE! ===")
            return True
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
    finally:
        lock_fh.close()


if __name__ == "__main__":
    main()
