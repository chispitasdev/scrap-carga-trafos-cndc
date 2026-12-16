from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import PROJECT_ROOT

DEFAULT_STATE_DIR = PROJECT_ROOT / "data"
DEFAULT_LOCK_PATH = DEFAULT_STATE_DIR / "etl.lock"
DEFAULT_STATUS_PATH = DEFAULT_STATE_DIR / "etl_status.json"
DEFAULT_LOG_PATH = DEFAULT_STATE_DIR / "etl_worker.log"
DEFAULT_WORKER_SCRIPT = PROJECT_ROOT / "actualizar_datos.py"

ETL_RUN_ID_ENV = "CNDC_ETL_RUN_ID"
ETL_LOCK_PATH_ENV = "CNDC_ETL_LOCK_PATH"
ETL_STATUS_PATH_ENV = "CNDC_ETL_STATUS_PATH"

PIPELINE_STAGES: tuple[tuple[str, str], ...] = (
    ("descarga_cndc", "Paso 1/3: Descarga CNDC"),
    ("procesamiento", "Paso 2/3: Procesamiento y limpieza"),
    ("descarga_clima", "Paso 3/3: Descarga de clima"),
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_lock_path(lock_path: Path | None = None) -> Path:
    if lock_path is not None:
        return Path(lock_path)
    env_path = os.environ.get(ETL_LOCK_PATH_ENV)
    return Path(env_path) if env_path else DEFAULT_LOCK_PATH


def _resolve_status_path(status_path: Path | None = None) -> Path:
    if status_path is not None:
        return Path(status_path)
    env_path = os.environ.get(ETL_STATUS_PATH_ENV)
    return Path(env_path) if env_path else DEFAULT_STATUS_PATH


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write a JSON document using a same-directory temp file and os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(payload, tmp_file, ensure_ascii=False, indent=2)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_json_file(path: Path) -> dict[str, Any] | None:
    """Safely read a JSON file, returning None if missing or unreadable."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def is_pid_alive(pid: int | None) -> bool:
    """Return True if the given process ID is alive and not a zombie."""
    if not isinstance(pid, int) or pid <= 0:
        return False

    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(
                handle, ctypes.byref(exit_code)
            ):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)

    # On Linux, check /proc/<pid>/stat first so zombie/dead children are not treated as alive.
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.exists():
        try:
            stat_content = proc_stat.read_text(encoding="utf-8", errors="ignore")
            rparen = stat_content.rfind(")")
            if rparen != -1:
                fields = stat_content[rparen + 2 :].split()
                if fields and fields[0] in {"Z", "X", "x"}:
                    return False
        except OSError:
            return False

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _empty_stages() -> dict[str, dict[str, Any]]:
    return {
        key: {
            "label": label,
            "status": "pending",
            "started_at": None,
            "completed_at": None,
        }
        for key, label in PIPELINE_STAGES
    }


def _default_idle_status(last_completed_at: str | None = None) -> dict[str, Any]:
    return {
        "run_id": None,
        "state": "idle",
        "pid": None,
        "started_at": None,
        "updated_at": None,
        "finished_at": None,
        "last_completed_at": last_completed_at,
        "current_stage": None,
        "current_stage_label": None,
        "stages": _empty_stages(),
        "error": None,
        "is_running": False,
        "recovered_stale_lock": False,
    }


def _create_lock_exclusively(lock_path: Path, payload: dict[str, Any]) -> bool:
    """Create lock_path atomically with O_CREAT | O_EXCL. Returns False if it already exists."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(
            str(lock_path),
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o644,
        )
    except FileExistsError:
        return False

    try:
        content = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        return True
    except Exception:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _mark_unexpected_termination(
    status_path: Path,
    dead_pid: int | None,
) -> dict[str, Any]:
    now = _now_iso()
    existing = read_json_file(status_path) or {}
    last_completed_at = existing.get("last_completed_at")
    stages = existing.get("stages") if isinstance(existing.get("stages"), dict) else _empty_stages()

    for stage_info in stages.values():
        if isinstance(stage_info, dict) and stage_info.get("status") == "running":
            stage_info["status"] = "failed"
            stage_info["completed_at"] = now

    pid_desc = f" (PID {dead_pid})" if dead_pid else ""
    recovered = {
        "run_id": existing.get("run_id"),
        "state": "failed",
        "pid": dead_pid,
        "started_at": existing.get("started_at"),
        "updated_at": now,
        "finished_at": now,
        "last_completed_at": last_completed_at,
        "current_stage": existing.get("current_stage"),
        "current_stage_label": existing.get("current_stage_label"),
        "stages": stages,
        "error": f"El proceso en segundo plano{pid_desc} terminó inesperadamente sin liberar el bloqueo.",
    }
    atomic_write_json(status_path, recovered)
    return recovered


def recover_stale_lock(
    lock_path: Path | None = None,
    status_path: Path | None = None,
) -> bool:
    """Remove a stale lockfile if its recorded PID is no longer alive. Returns True if recovered."""
    lock_file = _resolve_lock_path(lock_path)
    status_file = _resolve_status_path(status_path)

    if not lock_file.exists():
        return False

    lock_data = read_json_file(lock_file)
    if lock_data is None:
        # Corrupt or empty lockfile: remove and recover if status was running.
        lock_file.unlink(missing_ok=True)
        existing_status = read_json_file(status_file)
        if existing_status and existing_status.get("state") == "running":
            _mark_unexpected_termination(status_file, existing_status.get("pid"))
        return True

    pid = lock_data.get("pid")
    if is_pid_alive(pid):
        return False

    lock_file.unlink(missing_ok=True)
    existing_status = read_json_file(status_file)
    if existing_status and existing_status.get("state") == "running":
        _mark_unexpected_termination(status_file, pid)
    return True


def acquire_lock(
    run_id: str | None = None,
    pid: int | None = None,
    lock_path: Path | None = None,
    status_path: Path | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """
    Acquire the ETL lockfile for the current worker process.
    Supports claiming a pre-created launcher lock matching `run_id`.
    Returns (acquired, lock_data).
    """
    lock_file = _resolve_lock_path(lock_path)
    status_file = _resolve_status_path(status_path)
    worker_pid = pid if pid is not None else os.getpid()

    # Claim pre-created launcher lock if run_id matches.
    if run_id and lock_file.exists():
        existing = read_json_file(lock_file)
        if existing and existing.get("run_id") == run_id:
            claimed = {
                "pid": worker_pid,
                "started_at": existing.get("started_at") or _now_iso(),
                "run_id": run_id,
                "launching": False,
            }
            atomic_write_json(lock_file, claimed)
            return True, claimed

    # Clean up stale lock if present.
    recover_stale_lock(lock_path=lock_file, status_path=status_file)

    effective_run_id = run_id or uuid.uuid4().hex
    payload = {
        "pid": worker_pid,
        "started_at": _now_iso(),
        "run_id": effective_run_id,
        "launching": False,
    }
    if _create_lock_exclusively(lock_file, payload):
        return True, payload

    # Lock already exists; verify whether holder is alive.
    existing = read_json_file(lock_file)
    if existing and is_pid_alive(existing.get("pid")):
        return False, existing

    # Holder died between check and create; recover once and retry.
    recover_stale_lock(lock_path=lock_file, status_path=status_file)
    if _create_lock_exclusively(lock_file, payload):
        return True, payload

    return False, read_json_file(lock_file)


def release_lock(
    pid: int | None = None,
    run_id: str | None = None,
    lock_path: Path | None = None,
) -> bool:
    """Release lock_path only if it belongs to the specified pid/run_id."""
    lock_file = _resolve_lock_path(lock_path)
    if not lock_file.exists():
        return False

    existing = read_json_file(lock_file)
    target_pid = pid if pid is not None else os.getpid()
    if existing is not None:
        same_pid = existing.get("pid") == target_pid
        same_run = run_id is not None and existing.get("run_id") == run_id
        if not (same_pid or same_run):
            return False

    try:
        lock_file.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def init_running_status(
    run_id: str,
    pid: int | None,
    started_at: str | None = None,
    status_path: Path | None = None,
) -> dict[str, Any]:
    """Initialize structured running status while preserving last_completed_at."""
    status_file = _resolve_status_path(status_path)
    existing = read_json_file(status_file) or {}
    now = started_at or _now_iso()
    payload = {
        "run_id": run_id,
        "state": "running",
        "pid": pid,
        "started_at": now,
        "updated_at": now,
        "finished_at": None,
        "last_completed_at": existing.get("last_completed_at"),
        "current_stage": None,
        "current_stage_label": "Iniciando actualización...",
        "stages": _empty_stages(),
        "error": None,
    }
    atomic_write_json(status_file, payload)
    return payload


def update_stage_status(
    stage_key: str,
    stage_state: str,
    run_id: str | None = None,
    pid: int | None = None,
    status_path: Path | None = None,
) -> dict[str, Any]:
    """Update structured progress when a pipeline stage starts, completes, or fails."""
    status_file = _resolve_status_path(status_path)
    now = _now_iso()
    status = read_json_file(status_file)
    if not status or (run_id and status.get("run_id") != run_id):
        status = init_running_status(
            run_id=run_id or uuid.uuid4().hex,
            pid=pid if pid is not None else os.getpid(),
            started_at=now,
            status_path=status_file,
        )

    stages = status.get("stages")
    if not isinstance(stages, dict):
        stages = _empty_stages()
        status["stages"] = stages

    stage_labels = dict(PIPELINE_STAGES)
    stage_label = stage_labels.get(stage_key, stage_key)
    stage_entry = stages.setdefault(
        stage_key,
        {
            "label": stage_label,
            "status": "pending",
            "started_at": None,
            "completed_at": None,
        },
    )

    stage_entry["status"] = stage_state
    if stage_state == "running":
        stage_entry["started_at"] = now
        stage_entry["completed_at"] = None
        status["current_stage"] = stage_key
        status["current_stage_label"] = stage_label
    elif stage_state in {"completed", "failed"}:
        if not stage_entry.get("started_at"):
            stage_entry["started_at"] = now
        stage_entry["completed_at"] = now
        status["current_stage"] = stage_key
        status["current_stage_label"] = stage_label

    status["pid"] = pid if pid is not None else os.getpid()
    status["updated_at"] = now
    atomic_write_json(status_file, status)
    return status


def mark_job_completed(
    run_id: str | None = None,
    pid: int | None = None,
    status_path: Path | None = None,
) -> dict[str, Any]:
    """Mark the ETL job as completed and update last_completed_at."""
    status_file = _resolve_status_path(status_path)
    now = _now_iso()
    status = read_json_file(status_file) or _default_idle_status()
    status.update(
        {
            "run_id": run_id or status.get("run_id"),
            "state": "completed",
            "pid": pid if pid is not None else status.get("pid") or os.getpid(),
            "updated_at": now,
            "finished_at": now,
            "last_completed_at": now,
            "current_stage": None,
            "current_stage_label": "Actualización completada",
            "error": None,
        }
    )
    status.pop("is_running", None)
    status.pop("recovered_stale_lock", None)
    atomic_write_json(status_file, status)
    return status


def mark_job_failed(
    error_message: str,
    run_id: str | None = None,
    pid: int | None = None,
    status_path: Path | None = None,
) -> dict[str, Any]:
    """Mark the ETL job as failed, preserving last_completed_at."""
    status_file = _resolve_status_path(status_path)
    now = _now_iso()
    status = read_json_file(status_file) or _default_idle_status()
    stages = status.get("stages")
    if isinstance(stages, dict):
        for stage_info in stages.values():
            if isinstance(stage_info, dict) and stage_info.get("status") == "running":
                stage_info["status"] = "failed"
                stage_info["completed_at"] = now

    status.update(
        {
            "run_id": run_id or status.get("run_id"),
            "state": "failed",
            "pid": pid if pid is not None else status.get("pid") or os.getpid(),
            "updated_at": now,
            "finished_at": now,
            "error": str(error_message),
        }
    )
    status.pop("is_running", None)
    status.pop("recovered_stale_lock", None)
    atomic_write_json(status_file, status)
    return status


def get_job_status(
    lock_path: Path | None = None,
    status_path: Path | None = None,
) -> dict[str, Any]:
    """
    Read the current ETL job status and automatically recover any stale lockfile.
    Always returns a normalized dict including `is_running` and `recovered_stale_lock`.
    """
    lock_file = _resolve_lock_path(lock_path)
    status_file = _resolve_status_path(status_path)

    recovered = recover_stale_lock(lock_path=lock_file, status_path=status_file)
    lock_data = read_json_file(lock_file)
    status_data = read_json_file(status_file)

    lock_alive = bool(lock_data and is_pid_alive(lock_data.get("pid")))

    if not lock_alive and status_data and status_data.get("state") == "running":
        status_pid = status_data.get("pid")
        if not is_pid_alive(status_pid):
            status_data = _mark_unexpected_termination(status_file, status_pid)
            recovered = True

    if status_data is None:
        result = _default_idle_status()
        if lock_alive and lock_data:
            result.update(
                {
                    "run_id": lock_data.get("run_id"),
                    "state": "running",
                    "pid": lock_data.get("pid"),
                    "started_at": lock_data.get("started_at"),
                    "current_stage_label": "Actualización en curso...",
                    "is_running": True,
                }
            )
        result["recovered_stale_lock"] = recovered
        return result

    result = _default_idle_status(last_completed_at=status_data.get("last_completed_at"))
    result.update(status_data)
    result["is_running"] = lock_alive or (
        result.get("state") == "running" and is_pid_alive(result.get("pid"))
    )
    if result["is_running"]:
        result["state"] = "running"
        if lock_data and lock_data.get("pid"):
            result["pid"] = lock_data["pid"]
    result["recovered_stale_lock"] = recovered
    return result


def start_background_update(
    worker_script: Path | None = None,
    lock_path: Path | None = None,
    status_path: Path | None = None,
    log_path: Path | None = None,
    python_executable: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    """
    Launch `actualizar_datos.py` as a detached background process if no active job holds the lock.
    Returns (started, current_status).
    """
    lock_file = _resolve_lock_path(lock_path)
    status_file = _resolve_status_path(status_path)
    log_file = Path(log_path) if log_path is not None else DEFAULT_LOG_PATH
    script_path = Path(worker_script) if worker_script is not None else DEFAULT_WORKER_SCRIPT
    py_exe = python_executable or sys.executable

    # Recover any stale lock before attempting acquisition.
    recover_stale_lock(lock_path=lock_file, status_path=status_file)

    run_id = uuid.uuid4().hex
    started_at = _now_iso()
    initial_lock = {
        "pid": os.getpid(),
        "started_at": started_at,
        "run_id": run_id,
        "launching": True,
    }
    if not _create_lock_exclusively(lock_file, initial_lock):
        return False, get_job_status(lock_path=lock_file, status_path=status_file)

    init_running_status(
        run_id=run_id,
        pid=None,
        started_at=started_at,
        status_path=status_file,
    )

    env = os.environ.copy()
    env[ETL_RUN_ID_ENV] = run_id
    env[ETL_LOCK_PATH_ENV] = str(lock_file)
    env[ETL_STATUS_PATH_ENV] = str(status_file)

    popen_kwargs: dict[str, Any] = {
        "cwd": str(PROJECT_ROOT),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    log_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log_file.open("a", encoding="utf-8") as log_handle:
            popen_kwargs["stdout"] = log_handle
            popen_kwargs["stderr"] = subprocess.STDOUT
            proc = subprocess.Popen([py_exe, str(script_path)], **popen_kwargs)
    except Exception as exc:
        lock_file.unlink(missing_ok=True)
        mark_job_failed(
            f"No se pudo iniciar el proceso en segundo plano: {exc}",
            run_id=run_id,
            pid=None,
            status_path=status_file,
        )
        return False, get_job_status(lock_path=lock_file, status_path=status_file)

    # Update lockfile with child PID only if child hasn't already claimed or finished it.
    current_lock = read_json_file(lock_file)
    if (
        current_lock is not None
        and current_lock.get("run_id") == run_id
        and current_lock.get("launching") is True
    ):
        atomic_write_json(
            lock_file,
            {
                "pid": proc.pid,
                "started_at": started_at,
                "run_id": run_id,
                "launching": True,
            },
        )

    current_status = read_json_file(status_file)
    if (
        current_status is not None
        and current_status.get("run_id") == run_id
        and current_status.get("state") == "running"
        and current_status.get("pid") is None
    ):
        current_status["pid"] = proc.pid
        current_status["updated_at"] = _now_iso()
        atomic_write_json(status_file, current_status)

    return True, get_job_status(lock_path=lock_file, status_path=status_file)
