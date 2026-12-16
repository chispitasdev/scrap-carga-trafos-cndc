import errno
import fcntl
import os
import sys
import time
from pathlib import Path

from src.config import PROJECT_ROOT
from src.etl import job_manager
from src.etl import procesar_datos
from src.etl import scrap_clima
from src.etl import scrap_cndc
from src.etl.atomic_io import write_text_atomic

_DEFAULT_LOCK_FILE = PROJECT_ROOT / "data" / ".etl_refresh.lock"
_DEFAULT_LAST_RUN_FILE = PROJECT_ROOT / "data" / ".etl_last_run"
LOCK_FILE = _DEFAULT_LOCK_FILE
LAST_RUN_FILE = _DEFAULT_LAST_RUN_FILE
DEFAULT_COOLDOWN_SECONDS = 300


def _resolve_flock_path() -> Path:
    if LOCK_FILE != _DEFAULT_LOCK_FILE:
        return Path(LOCK_FILE)
    env_lock = os.environ.get(job_manager.ETL_LOCK_PATH_ENV)
    if env_lock:
        return Path(env_lock).parent / ".etl_refresh.lock"
    return Path(LOCK_FILE)


def _resolve_last_run_path(last_run_file: Path | None = None) -> Path:
    if last_run_file is not None:
        return Path(last_run_file)
    if LAST_RUN_FILE != _DEFAULT_LAST_RUN_FILE:
        return Path(LAST_RUN_FILE)
    env_lock = os.environ.get(job_manager.ETL_LOCK_PATH_ENV)
    if env_lock:
        return Path(env_lock).parent / ".etl_last_run"
    return Path(LAST_RUN_FILE)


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


def _read_last_run_timestamp(last_run_file: Path | None = None) -> float | None:
    target = _resolve_last_run_path(last_run_file)
    try:
        content = target.read_text(encoding="utf-8").strip()
        return float(content) if content else None
    except (OSError, ValueError):
        return None


def get_cooldown_remaining(
    cooldown_seconds: float | None = None,
    last_run_file: Path | None = None,
) -> float:
    """Return remaining cooldown seconds (> 0 if active, 0.0 otherwise)."""
    cooldown = _get_cooldown_seconds(cooldown_seconds)
    if cooldown <= 0:
        return 0.0
    last_run = _read_last_run_timestamp(last_run_file)
    if last_run is None:
        return 0.0
    remaining = cooldown - (time.time() - last_run)
    return remaining if remaining > 0 else 0.0


def main(cooldown_seconds: float | None = None) -> bool:
    flock_path = _resolve_flock_path()
    last_run_path = _resolve_last_run_path()
    jm_lock_path = (
        flock_path.parent / "etl.lock"
        if LOCK_FILE != _DEFAULT_LOCK_FILE and not os.environ.get(job_manager.ETL_LOCK_PATH_ENV)
        else None
    )
    jm_status_path = (
        flock_path.parent / "etl_status.json"
        if LOCK_FILE != _DEFAULT_LOCK_FILE and not os.environ.get(job_manager.ETL_STATUS_PATH_ENV)
        else None
    )

    flock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(flock_path, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                print("[SKIP] Ya existe una actualización en ejecución.")
                return False
            raise

        try:
            env_run_id = os.environ.get(job_manager.ETL_RUN_ID_ENV)
            acquired, lock_info = job_manager.acquire_lock(
                run_id=env_run_id,
                lock_path=jm_lock_path,
                status_path=jm_status_path,
            )
            if not acquired:
                active_pid = lock_info.get("pid") if lock_info else "desconocido"
                print(
                    f"[WARN] Ya existe una actualización en curso (PID {active_pid}). Se omite la ejecución duplicada."
                )
                return False

            run_id = lock_info["run_id"] if lock_info else env_run_id
            pid = os.getpid()

            try:
                remaining = get_cooldown_remaining(
                    cooldown_seconds=cooldown_seconds,
                    last_run_file=last_run_path,
                )
                if remaining > 0:
                    print(
                        f"[SKIP] Cooldown activo ({int(remaining)}s restantes desde la última actualización)."
                    )
                    return False

                print("=== INICIANDO ACTUALIZACIÓN COMPLETA DEL SISTEMA ===")
                job_manager.init_running_status(
                    run_id=run_id,
                    pid=pid,
                    started_at=lock_info.get("started_at") if lock_info else None,
                    status_path=jm_status_path,
                )

                # PASO 1: Descargar nuevos datos del CNDC
                print("\n--- PASO 1: DESCARGA CNDC ---")
                job_manager.update_stage_status(
                    "descarga_cndc", "running", run_id=run_id, pid=pid, status_path=jm_status_path
                )
                scrap_cndc.descargar_incremental()
                job_manager.update_stage_status(
                    "descarga_cndc", "completed", run_id=run_id, pid=pid, status_path=jm_status_path
                )

                # PASO 2: Procesar los excels descargados
                print("\n--- PASO 2: PROCESAMIENTO Y LIMPIEZA ---")
                job_manager.update_stage_status(
                    "procesamiento", "running", run_id=run_id, pid=pid, status_path=jm_status_path
                )
                procesar_datos.main_procesamiento()
                job_manager.update_stage_status(
                    "procesamiento", "completed", run_id=run_id, pid=pid, status_path=jm_status_path
                )

                # PASO 3: Descargar clima para los nuevos datos
                print("\n--- PASO 3: DESCARGA DE CLIMA ---")
                job_manager.update_stage_status(
                    "descarga_clima", "running", run_id=run_id, pid=pid, status_path=jm_status_path
                )
                scrap_clima.main()
                job_manager.update_stage_status(
                    "descarga_clima", "completed", run_id=run_id, pid=pid, status_path=jm_status_path
                )

                write_text_atomic(last_run_path, f"{time.time():.6f}\n")
                job_manager.mark_job_completed(
                    run_id=run_id, pid=pid, status_path=jm_status_path
                )
                print("\n=== ¡TODO ACTUALIZADO EXITOSAMENTE! ===")
                return True
            except Exception as exc:
                job_manager.mark_job_failed(
                    str(exc), run_id=run_id, pid=pid, status_path=jm_status_path
                )
                print(f"[ERROR] Falló la actualización de datos: {exc}", file=sys.stderr)
                raise
            finally:
                job_manager.release_lock(pid=pid, run_id=run_id, lock_path=jm_lock_path)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
    finally:
        lock_fh.close()


if __name__ == "__main__":
    main()
