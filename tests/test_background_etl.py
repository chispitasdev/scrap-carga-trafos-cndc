from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

import actualizar_datos
from src.etl import job_manager, loader


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def test_atomic_write_json_writes_valid_json_without_leftover_tmp(tmp_path: Path):
    target = tmp_path / "etl_status.json"
    payload = {"state": "running", "pid": 1234, "stage": "descarga_cndc"}

    job_manager.atomic_write_json(target, payload)

    assert target.exists()
    assert json.loads(target.read_text(encoding="utf-8")) == payload
    tmp_files = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert tmp_files == []


def test_three_stage_order_and_structured_progress_updates(tmp_path: Path, monkeypatch):
    lock_path = tmp_path / "etl.lock"
    status_path = tmp_path / "etl_status.json"
    monkeypatch.setenv(job_manager.ETL_LOCK_PATH_ENV, str(lock_path))
    monkeypatch.setenv(job_manager.ETL_STATUS_PATH_ENV, str(status_path))
    monkeypatch.delenv(job_manager.ETL_RUN_ID_ENV, raising=False)

    call_order: list[str] = []
    observed_running_stages: list[str | None] = []

    def fake_cndc():
        call_order.append("descarga_cndc")
        status = job_manager.read_json_file(status_path)
        observed_running_stages.append(status["current_stage"])
        assert status["stages"]["descarga_cndc"]["status"] == "running"
        assert status["stages"]["procesamiento"]["status"] == "pending"
        assert status["stages"]["descarga_clima"]["status"] == "pending"
        assert lock_path.exists()

    def fake_proc():
        call_order.append("procesamiento")
        status = job_manager.read_json_file(status_path)
        observed_running_stages.append(status["current_stage"])
        assert status["stages"]["descarga_cndc"]["status"] == "completed"
        assert status["stages"]["procesamiento"]["status"] == "running"
        assert status["stages"]["descarga_clima"]["status"] == "pending"

    def fake_clima():
        call_order.append("descarga_clima")
        status = job_manager.read_json_file(status_path)
        observed_running_stages.append(status["current_stage"])
        assert status["stages"]["descarga_cndc"]["status"] == "completed"
        assert status["stages"]["procesamiento"]["status"] == "completed"
        assert status["stages"]["descarga_clima"]["status"] == "running"

    monkeypatch.setattr(actualizar_datos.scrap_cndc, "descargar_incremental", fake_cndc)
    monkeypatch.setattr(actualizar_datos.procesar_datos, "main_procesamiento", fake_proc)
    monkeypatch.setattr(actualizar_datos.scrap_clima, "main", fake_clima)

    ok = actualizar_datos.main()
    assert ok is True
    assert call_order == ["descarga_cndc", "procesamiento", "descarga_clima"]
    assert observed_running_stages == ["descarga_cndc", "procesamiento", "descarga_clima"]
    assert not lock_path.exists()

    final_status = job_manager.get_job_status(lock_path=lock_path, status_path=status_path)
    assert final_status["state"] == "completed"
    assert final_status["is_running"] is False
    assert final_status["last_completed_at"] is not None
    assert final_status["error"] is None
    for stage_key, _ in job_manager.PIPELINE_STAGES:
        assert final_status["stages"][stage_key]["status"] == "completed"
        assert final_status["stages"][stage_key]["started_at"] is not None
        assert final_status["stages"][stage_key]["completed_at"] is not None


def test_stage_failure_records_error_releases_lock_and_preserves_last_completed(
    tmp_path: Path, monkeypatch
):
    lock_path = tmp_path / "etl.lock"
    status_path = tmp_path / "etl_status.json"
    monkeypatch.setenv(job_manager.ETL_LOCK_PATH_ENV, str(lock_path))
    monkeypatch.setenv(job_manager.ETL_STATUS_PATH_ENV, str(status_path))
    monkeypatch.delenv(job_manager.ETL_RUN_ID_ENV, raising=False)

    # Seed a previous successful completion timestamp.
    previous_ts = "2026-12-01T10:00:00+00:00"
    job_manager.atomic_write_json(
        status_path,
        {
            "run_id": "prev-run",
            "state": "completed",
            "last_completed_at": previous_ts,
        },
    )

    monkeypatch.setattr(actualizar_datos.scrap_cndc, "descargar_incremental", lambda: None)
    monkeypatch.setattr(
        actualizar_datos.procesar_datos,
        "main_procesamiento",
        mock.Mock(side_effect=RuntimeError("CNDC workbook corrupto")),
    )
    clima_mock = mock.Mock()
    monkeypatch.setattr(actualizar_datos.scrap_clima, "main", clima_mock)

    with pytest.raises(RuntimeError, match="CNDC workbook corrupto"):
        actualizar_datos.main()

    clima_mock.assert_not_called()
    assert not lock_path.exists()

    status = job_manager.get_job_status(lock_path=lock_path, status_path=status_path)
    assert status["state"] == "failed"
    assert status["is_running"] is False
    assert "CNDC workbook corrupto" in status["error"]
    assert status["last_completed_at"] == previous_ts
    assert status["stages"]["descarga_cndc"]["status"] == "completed"
    assert status["stages"]["procesamiento"]["status"] == "failed"
    assert status["stages"]["descarga_clima"]["status"] == "pending"


def test_background_worker_nonblocking_and_prevents_duplicate_launches(tmp_path: Path):
    lock_path = tmp_path / "etl.lock"
    status_path = tmp_path / "etl_status.json"
    log_path = tmp_path / "etl_worker.log"
    marker_file = tmp_path / "runs.log"

    worker_script = tmp_path / "fake_worker.py"
    worker_script.write_text(
        textwrap.dedent(
            f"""
            import os, sys, time
            from pathlib import Path
            sys.path.insert(0, {str(job_manager.PROJECT_ROOT)!r})
            from src.etl import job_manager

            env_run_id = os.environ.get(job_manager.ETL_RUN_ID_ENV)
            acquired, lock_info = job_manager.acquire_lock(run_id=env_run_id)
            if not acquired:
                sys.exit(0)
            run_id = lock_info["run_id"]
            pid = os.getpid()
            try:
                with Path({str(marker_file)!r}).open("a", encoding="utf-8") as f:
                    f.write(f"{{pid}}\\n")
                job_manager.update_stage_status("descarga_cndc", "running", run_id=run_id, pid=pid)
                time.sleep(0.8)
                job_manager.update_stage_status("descarga_cndc", "completed", run_id=run_id, pid=pid)
                job_manager.mark_job_completed(run_id=run_id, pid=pid)
            finally:
                job_manager.release_lock(pid=pid, run_id=run_id)
            """
        ),
        encoding="utf-8",
    )

    t0 = time.perf_counter()
    started, status = job_manager.start_background_update(
        worker_script=worker_script,
        lock_path=lock_path,
        status_path=status_path,
        log_path=log_path,
        python_executable=sys.executable,
    )
    elapsed = time.perf_counter() - t0

    assert started is True
    assert elapsed < 1.0, f"Expected < 1s non-blocking launch, took {elapsed:.3f}s"
    assert status["is_running"] is True

    # Concurrent duplicate launch attempts must all be rejected.
    results: list[bool] = []
    barrier = threading.Barrier(4)

    def try_duplicate():
        barrier.wait()
        ok, _ = job_manager.start_background_update(
            worker_script=worker_script,
            lock_path=lock_path,
            status_path=status_path,
            log_path=log_path,
            python_executable=sys.executable,
        )
        results.append(ok)

    threads = [threading.Thread(target=try_duplicate) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == [False, False, False, False]

    # Wait for the single background worker to finish.
    assert _wait_until(
        lambda: not job_manager.get_job_status(
            lock_path=lock_path, status_path=status_path
        )["is_running"],
        timeout=5.0,
    )

    final_status = job_manager.get_job_status(lock_path=lock_path, status_path=status_path)
    assert final_status["state"] == "completed"
    assert not lock_path.exists()
    runs = [line.strip() for line in marker_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(runs) == 1


def test_stale_lockfile_recovery_after_sigkill(tmp_path: Path):
    lock_path = tmp_path / "etl.lock"
    status_path = tmp_path / "etl_status.json"
    log_path = tmp_path / "etl_worker.log"

    worker_script = tmp_path / "hanging_worker.py"
    worker_script.write_text(
        textwrap.dedent(
            f"""
            import os, sys, time
            sys.path.insert(0, {str(job_manager.PROJECT_ROOT)!r})
            from src.etl import job_manager

            env_run_id = os.environ.get(job_manager.ETL_RUN_ID_ENV)
            acquired, lock_info = job_manager.acquire_lock(run_id=env_run_id)
            if not acquired:
                sys.exit(1)
            run_id = lock_info["run_id"]
            pid = os.getpid()
            job_manager.update_stage_status("descarga_cndc", "running", run_id=run_id, pid=pid)
            time.sleep(30)
            """
        ),
        encoding="utf-8",
    )

    started, status = job_manager.start_background_update(
        worker_script=worker_script,
        lock_path=lock_path,
        status_path=status_path,
        log_path=log_path,
        python_executable=sys.executable,
    )
    assert started is True

    # Wait until the worker claims the lock and updates status with its PID.
    assert _wait_until(
        lambda: (job_manager.read_json_file(status_path) or {}).get("current_stage") == "descarga_cndc",
        timeout=3.0,
    )
    worker_pid = job_manager.read_json_file(lock_path)["pid"]
    assert job_manager.is_pid_alive(worker_pid)

    # Simulate an abrupt crash (SIGKILL) leaving a stale lockfile behind.
    os.kill(worker_pid, signal.SIGKILL)
    assert _wait_until(lambda: not job_manager.is_pid_alive(worker_pid), timeout=3.0)
    assert lock_path.exists()

    # Next status check must detect the dead PID, delete the stale lock, and mark failed.
    recovered = job_manager.get_job_status(lock_path=lock_path, status_path=status_path)
    assert recovered["recovered_stale_lock"] is True
    assert recovered["is_running"] is False
    assert recovered["state"] == "failed"
    assert str(worker_pid) in (recovered["error"] or "")
    assert not lock_path.exists()


def test_targeted_cache_invalidation_preserves_static_caches(tmp_path: Path, monkeypatch):
    ruta_datos = tmp_path / "SE_Carga_3min_parquet"
    ruta_clima = tmp_path / "SE_Clima_3min_parquet"
    ruta_sub = tmp_path / "SUBESTACIONES"
    ruta_trafos = tmp_path / "TRANSFORMADORES"
    for d in (ruta_datos, ruta_clima, ruta_sub, ruta_trafos):
        d.mkdir(parents=True, exist_ok=True)

    coords_csv = ruta_sub / "subestacion_con_coordenadas.csv"
    coords_csv.write_text("Subestacion,Latitud,Longitud\nSE_TEST,-17.78,-63.18\n", encoding="utf-8")

    meta_csv = ruta_trafos / "metadatos_ATRs.csv"
    meta_csv.write_text("Subestacion,Capacidad_MVA\nSE_TEST,100\n", encoding="utf-8")

    df_carga_v1 = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(["2026-12-15 12:00:00"]),
            "MW": [42.0],
            "Max_Diario_MW": [42.0],
            "Hora_Pico_Reg": ["12:00"],
        }
    )
    df_carga_v1.to_parquet(ruta_datos / "SE_TEST_3min.parquet", index=False)

    df_clima_v1 = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(["2026-12-15 12:00:00"]),
            "Temperatura_C": [25.0],
        }
    )
    df_clima_v1.to_parquet(ruta_clima / "SE_TEST_clima.parquet", index=False)

    monkeypatch.setattr(loader, "RUTA_DATOS", ruta_datos)
    monkeypatch.setattr(loader, "RUTA_CLIMA", ruta_clima)
    monkeypatch.setattr(loader, "RUTA_COORDENADAS", coords_csv)
    monkeypatch.setattr(loader, "RUTA_TRANSFORMADORES", ruta_trafos)

    # Start with clean caches for this test.
    loader.limpiar_caches_dinamicos()
    loader.cargar_coordenadas_subestaciones.clear()
    loader.cargar_metadatos_trafos.clear()

    # Warm all 6 caches.
    assert loader.obtener_subestaciones() == ["SE_TEST"]
    assert loader.cargar_datos_subestacion("SE_TEST")["MW"].iloc[0] == 42.0
    assert loader.cargar_datos_clima("SE_TEST")["Temperatura_C"].iloc[0] == 25.0
    assert loader.cargar_resumen_sistema()["Ultimo_MW"].iloc[0] == 42.0
    assert loader.cargar_coordenadas_subestaciones()["Latitud"].iloc[0] == -17.78
    assert loader.cargar_metadatos_trafos()["Capacidad_MVA"].iloc[0] == 100

    # Mutate all underlying files on disk (dynamic AND static).
    df_carga_v2 = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(["2026-12-16 12:00:00"]),
            "MW": [55.5],
            "Max_Diario_MW": [55.5],
            "Hora_Pico_Reg": ["12:00"],
        }
    )
    df_carga_v2.to_parquet(ruta_datos / "SE_TEST_3min.parquet", index=False)
    df_carga_v2.to_parquet(ruta_datos / "SE_NEW_3min.parquet", index=False)

    df_clima_v2 = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(["2026-12-16 12:00:00"]),
            "Temperatura_C": [31.2],
        }
    )
    df_clima_v2.to_parquet(ruta_clima / "SE_TEST_clima.parquet", index=False)

    coords_csv.write_text("Subestacion,Latitud,Longitud\nSE_TEST,-99.99,-99.99\n", encoding="utf-8")
    meta_csv.write_text("Subestacion,Capacidad_MVA\nSE_TEST,999\n", encoding="utf-8")

    # Invoke targeted cache invalidation.
    loader.limpiar_caches_dinamicos()

    # Dynamic loaders MUST reflect new disk contents.
    assert loader.obtener_subestaciones() == ["SE_NEW", "SE_TEST"]
    assert loader.cargar_datos_subestacion("SE_TEST")["MW"].iloc[0] == 55.5
    assert loader.cargar_datos_clima("SE_TEST")["Temperatura_C"].iloc[0] == 31.2
    resumen = loader.cargar_resumen_sistema()
    assert resumen.loc[resumen["Subestacion"] == "SE_TEST", "Ultimo_MW"].iloc[0] == 55.5

    # Static loaders MUST remain warm (serving previously cached values, not re-reading disk).
    assert loader.cargar_coordenadas_subestaciones()["Latitud"].iloc[0] == -17.78
    assert loader.cargar_metadatos_trafos()["Capacidad_MVA"].iloc[0] == 100


def test_direct_cli_main_skips_when_live_lock_exists(tmp_path: Path, monkeypatch):
    lock_path = tmp_path / "etl.lock"
    status_path = tmp_path / "etl_status.json"
    monkeypatch.setenv(job_manager.ETL_LOCK_PATH_ENV, str(lock_path))
    monkeypatch.setenv(job_manager.ETL_STATUS_PATH_ENV, str(status_path))
    monkeypatch.delenv(job_manager.ETL_RUN_ID_ENV, raising=False)

    # Simulate an already active process holding the lock (current PID is alive).
    active_lock = {
        "pid": os.getpid(),
        "started_at": "2026-12-16T20:00:00+00:00",
        "run_id": "already-running",
        "launching": False,
    }
    job_manager.atomic_write_json(lock_path, active_lock)

    cndc_mock = mock.Mock()
    monkeypatch.setattr(actualizar_datos.scrap_cndc, "descargar_incremental", cndc_mock)

    result = actualizar_datos.main()

    assert result is False
    cndc_mock.assert_not_called()
    assert job_manager.read_json_file(lock_path) == active_lock


def test_app_sync_caches_invokes_targeted_clear_once_per_run_id(monkeypatch):
    import app

    tracker = {"last_applied_run_id": None}
    monkeypatch.setattr(app, "_estado_refresco_cache", lambda: tracker)
    clear_mock = mock.Mock()
    monkeypatch.setattr(app.loader, "limpiar_caches_dinamicos", clear_mock)

    # Running / failed states should not clear caches.
    assert app._sincronizar_caches_tras_actualizacion({"state": "running", "run_id": "r1"}) is False
    assert app._sincronizar_caches_tras_actualizacion({"state": "failed", "run_id": "r1"}) is False
    clear_mock.assert_not_called()

    # Completed run clears dynamic caches once.
    assert app._sincronizar_caches_tras_actualizacion({"state": "completed", "run_id": "r1"}) is True
    assert clear_mock.call_count == 1

    # Repeated check for the same run_id is a no-op.
    assert app._sincronizar_caches_tras_actualizacion({"state": "completed", "run_id": "r1"}) is False
    assert clear_mock.call_count == 1

    # Next completed run triggers targeted clear again.
    assert app._sincronizar_caches_tras_actualizacion({"state": "completed", "run_id": "r2"}) is True
    assert clear_mock.call_count == 2

