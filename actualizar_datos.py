import os
import sys

from src.etl import job_manager
from src.etl import scrap_cndc
from src.etl import procesar_datos
from src.etl import scrap_clima


def main():
    env_run_id = os.environ.get(job_manager.ETL_RUN_ID_ENV)
    acquired, lock_info = job_manager.acquire_lock(run_id=env_run_id)
    if not acquired:
        active_pid = lock_info.get("pid") if lock_info else "desconocido"
        print(
            f"[WARN] Ya existe una actualización en curso (PID {active_pid}). Se omite la ejecución duplicada."
        )
        return False

    run_id = lock_info["run_id"] if lock_info else env_run_id
    pid = os.getpid()

    try:
        print("=== INICIANDO ACTUALIZACIÓN COMPLETA DEL SISTEMA ===")
        job_manager.init_running_status(
            run_id=run_id,
            pid=pid,
            started_at=lock_info.get("started_at") if lock_info else None,
        )

        # PASO 1: Descargar nuevos datos del CNDC
        print("\n--- PASO 1: DESCARGA CNDC ---")
        job_manager.update_stage_status("descarga_cndc", "running", run_id=run_id, pid=pid)
        scrap_cndc.descargar_incremental()
        job_manager.update_stage_status("descarga_cndc", "completed", run_id=run_id, pid=pid)

        # PASO 2: Procesar los excels descargados
        print("\n--- PASO 2: PROCESAMIENTO Y LIMPIEZA ---")
        job_manager.update_stage_status("procesamiento", "running", run_id=run_id, pid=pid)
        procesar_datos.main_procesamiento()
        job_manager.update_stage_status("procesamiento", "completed", run_id=run_id, pid=pid)

        # PASO 3: Descargar clima para los nuevos datos
        print("\n--- PASO 3: DESCARGA DE CLIMA ---")
        job_manager.update_stage_status("descarga_clima", "running", run_id=run_id, pid=pid)
        scrap_clima.main()
        job_manager.update_stage_status("descarga_clima", "completed", run_id=run_id, pid=pid)

        job_manager.mark_job_completed(run_id=run_id, pid=pid)
        print("\n=== ¡TODO ACTUALIZADO EXITOSAMENTE! ===")
        return True
    except Exception as exc:
        job_manager.mark_job_failed(str(exc), run_id=run_id, pid=pid)
        print(f"[ERROR] Falló la actualización de datos: {exc}", file=sys.stderr)
        raise
    finally:
        job_manager.release_lock(pid=pid, run_id=run_id)


if __name__ == "__main__":
    main()
