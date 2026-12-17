"""Regression tests ensuring sidebar refresh errors are sanitized and logged server-side."""

from __future__ import annotations

import logging
import stat
import tomllib
from pathlib import Path
from unittest import mock

import pytest
from streamlit.testing.v1 import AppTest

import actualizar_datos
import app as cndc_app
from src.etl import job_manager, loader

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_PATH = str(REPO_ROOT / "app.py")
STREAMLIT_CONFIG_PATH = REPO_ROOT / ".streamlit" / "config.toml"


def _find_refresh_button(at: AppTest):
    matches = [
        b
        for b in at.sidebar.button
        if "Actualizar Datos CNDC" in (b.label or "")
    ]
    assert len(matches) == 1, f"Expected 1 refresh button, found {len(matches)}"
    return matches[0]


def test_streamlit_config_disables_client_error_details() -> None:
    """Ensure .streamlit/config.toml disables client-side error details (CWE-209)."""
    with STREAMLIT_CONFIG_PATH.open("rb") as fp:
        config = tomllib.load(fp)

    assert "client" in config
    assert config["client"]["showErrorDetails"] == "none"


def test_sidebar_refresh_readonly_data_dir_sanitizes_error_and_logs_server_side(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Clicking refresh against a read-only data directory must not leak paths or OS errors."""
    readonly_data_dir = tmp_path / "data"
    readonly_data_dir.mkdir(parents=True, exist_ok=True)
    readonly_data_dir.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)

    lock_path = readonly_data_dir / "etl.lock"
    status_path = readonly_data_dir / "etl_status.json"

    monkeypatch.setenv("CNDC_ADMIN_TOKEN", "test-admin-secret")
    monkeypatch.setenv(job_manager.ETL_LOCK_PATH_ENV, str(lock_path))
    monkeypatch.setenv(job_manager.ETL_STATUS_PATH_ENV, str(status_path))

    try:
        with (
            caplog.at_level(logging.ERROR),
            mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
            mock.patch.object(loader, "obtener_subestaciones", return_value=[]),
        ):
            at = AppTest.from_file(APP_PATH)
            at.run(timeout=15)
            at.sidebar.text_input(key="cndc_admin_token").input("test-admin-secret").run(timeout=15)
            target_btn = _find_refresh_button(at)
            target_btn.click().run(timeout=15)

        assert not at.exception, f"Unexpected unhandled Streamlit exception: {at.exception}"
        assert len(at.sidebar.error) == 1
        joined = "\n".join(e.value for e in at.sidebar.error)
        assert cndc_app.GENERIC_REFRESH_ERROR_MSG in joined
        assert str(readonly_data_dir) not in joined
        assert str(tmp_path) not in joined
        assert "Errno" not in joined
        assert "Permission denied" not in joined

        # Verify full exception details were logged server-side for operators
        error_records = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert any(
            "Error al actualizar datos del CNDC" in r.getMessage()
            and r.exc_info is not None
            and isinstance(r.exc_info[1], PermissionError)
            for r in error_records
        ), f"Expected server-side PermissionError log, got: {error_records}"
    finally:
        readonly_data_dir.chmod(stat.S_IRWXU)


def test_sidebar_failed_background_status_sanitizes_error_for_unauthenticated_users(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failed background job status must render a generic message without leaking raw paths."""
    monkeypatch.delenv("CNDC_ADMIN_TOKEN", raising=False)
    leaked_path = "/srv/internal/app/data/SE_Clima_3min_parquet"
    raw_error = f"[Errno 13] Permission denied: '{leaked_path}'"

    failed_status = {
        "run_id": "run-fail-123",
        "state": "failed",
        "is_running": False,
        "error": raw_error,
        "last_completed_at": None,
    }

    with (
        caplog.at_level(logging.ERROR),
        mock.patch.object(job_manager, "get_job_status", return_value=failed_status),
        mock.patch.object(loader, "obtener_subestaciones", return_value=[]),
    ):
        at = AppTest.from_file(APP_PATH)
        at.run(timeout=15)

    assert not at.exception
    assert len(at.sidebar.error) == 1
    joined = "\n".join(e.value for e in at.sidebar.error)
    assert cndc_app.GENERIC_REFRESH_ERROR_MSG in joined
    assert leaked_path not in joined
    assert "Errno" not in joined
    assert "Permission denied" not in joined

    # Raw details must still be recorded in server logs
    assert any(
        "run-fail-123" in r.getMessage() and leaked_path in r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.ERROR
    )


def test_sidebar_status_read_permission_error_is_sanitized_and_logged(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If get_job_status raises PermissionError (e.g. stale lock on read-only dir), sanitize UI."""
    monkeypatch.delenv("CNDC_ADMIN_TOKEN", raising=False)
    leaked_path = "/srv/internal/app/data/etl.lock"

    with (
        caplog.at_level(logging.ERROR),
        mock.patch.object(
            job_manager,
            "get_job_status",
            side_effect=PermissionError(13, "Permission denied", leaked_path),
        ),
        mock.patch.object(loader, "obtener_subestaciones", return_value=[]),
    ):
        at = AppTest.from_file(APP_PATH)
        at.run(timeout=15)

    assert not at.exception
    assert len(at.sidebar.error) == 1
    joined = "\n".join(e.value for e in at.sidebar.error)
    assert cndc_app.GENERIC_REFRESH_ERROR_MSG in joined
    assert leaked_path not in joined
    assert "Errno" not in joined
    assert "Permission denied" not in joined

    assert any(
        r.exc_info is not None and isinstance(r.exc_info[1], PermissionError)
        for r in caplog.records
        if r.levelno >= logging.ERROR
    )
