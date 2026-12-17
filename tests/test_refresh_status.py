from __future__ import annotations

import re
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

import actualizar_datos
from src.etl import job_manager

APP_PATH = str(Path(__file__).resolve().parents[1] / "app.py")
TIME_SUFFIX_RE = re.compile(r"\(\d{2}:\d{2}:\d{2}\)$")


def _find_sidebar_button(at: AppTest, label_fragment: str):
    return [
        btn
        for btn in at.sidebar.button
        if label_fragment in (btn.label or "")
    ]


def test_success_alert_persists_after_rerun_and_view_switch_until_dismissed(monkeypatch):
    monkeypatch.setenv("CNDC_ADMIN_TOKEN", "secret-token")

    current_status = {"is_running": False, "state": "idle"}

    def fake_start_background_update():
        current_status.clear()
        current_status.update(
            {
                "run_id": "run-success-1",
                "state": "completed",
                "is_running": False,
                "finished_at": "2026-12-16T14:25:30+00:00",
                "last_completed_at": "2026-12-16T14:25:30+00:00",
            }
        )
        return True, dict(current_status)

    with (
        mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
        mock.patch.object(
            job_manager, "start_background_update", side_effect=fake_start_background_update
        ),
        mock.patch.object(
            job_manager, "get_job_status", side_effect=lambda: dict(current_status)
        ),
    ):
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert at.sidebar.success == []
        assert _find_sidebar_button(at, "Cerrar aviso") == []

        at.sidebar.text_input(key="cndc_admin_token").input("secret-token").run()
        refresh_btn = _find_sidebar_button(at, "Actualizar Datos CNDC")[0]
        at = refresh_btn.click().run()

        assert len(at.sidebar.success) == 1
        success_msg = at.sidebar.success[0].value
        assert "¡Datos actualizados con éxito!" in success_msg
        assert TIME_SUFFIX_RE.search(success_msg)
        assert at.session_state["cndc_refresh_status"]["level"] == "success"
        assert at.session_state["cndc_refresh_status"]["message"] == success_msg

        # Alert persists across sidebar view switches (reruns).
        at.sidebar.radio[0].set_value("⚡ Análisis por Subestación").run()
        assert len(at.sidebar.success) == 1
        assert at.sidebar.success[0].value == success_msg

        # Clicking "Cerrar aviso" removes session state entry and hides alert immediately.
        dismiss_btns = _find_sidebar_button(at, "Cerrar aviso")
        assert len(dismiss_btns) == 1
        at = dismiss_btns[0].click().run()

        assert "cndc_refresh_status" not in at.session_state
        assert at.sidebar.success == []
        assert _find_sidebar_button(at, "Cerrar aviso") == []

        # Alert stays dismissed on subsequent reruns for the same run_id.
        at = at.run()
        assert "cndc_refresh_status" not in at.session_state
        assert at.sidebar.success == []


def test_error_alert_persists_after_exception_and_failed_job(monkeypatch):
    monkeypatch.setenv("CNDC_ADMIN_TOKEN", "secret-token")

    with (
        mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
        mock.patch.object(
            job_manager,
            "start_background_update",
            side_effect=RuntimeError("Falla de red CNDC"),
        ),
        mock.patch.object(
            job_manager,
            "get_job_status",
            return_value={"is_running": False, "state": "idle"},
        ),
    ):
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        at.sidebar.text_input(key="cndc_admin_token").input("secret-token").run()
        refresh_btn = _find_sidebar_button(at, "Actualizar Datos CNDC")[0]
        at = refresh_btn.click().run()

        assert len(at.sidebar.error) == 1
        error_msg = at.sidebar.error[0].value
        assert "Falla de red CNDC" in error_msg
        assert TIME_SUFFIX_RE.search(error_msg)
        assert at.session_state["cndc_refresh_status"]["level"] == "error"

        # Persists on another rerun until dismissed.
        at = at.run()
        assert len(at.sidebar.error) == 1
        assert at.sidebar.error[0].value == error_msg

        dismiss_btn = _find_sidebar_button(at, "Cerrar aviso")[0]
        at = dismiss_btn.click().run()
        assert "cndc_refresh_status" not in at.session_state
        assert at.sidebar.error == []


def test_failed_background_job_persists_error_and_dismisses_cleanly(monkeypatch):
    monkeypatch.setenv("CNDC_ADMIN_TOKEN", "secret-token")

    failed_status = {
        "run_id": "run-failed-1",
        "state": "failed",
        "is_running": False,
        "finished_at": "2026-12-16T15:10:05+00:00",
        "error": "Archivo Excel corrupto",
    }

    with (
        mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
        mock.patch.object(
            job_manager,
            "get_job_status",
            return_value=dict(failed_status),
        ),
    ):
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()

        assert len(at.sidebar.error) == 1
        error_msg = at.sidebar.error[0].value
        assert "Archivo Excel corrupto" in error_msg
        assert TIME_SUFFIX_RE.search(error_msg)
        assert at.session_state["cndc_refresh_status"]["level"] == "error"

        dismiss_btn = _find_sidebar_button(at, "Cerrar aviso")[0]
        at = dismiss_btn.click().run()
        assert "cndc_refresh_status" not in at.session_state
        assert at.sidebar.error == []


def test_repeat_refreshes_update_timestamp_in_status_message(monkeypatch):
    monkeypatch.setenv("CNDC_ADMIN_TOKEN", "secret-token")

    run_counter = {"n": 0}
    timestamps = [
        "2026-12-16T10:00:01+00:00",
        "2026-12-16T10:05:42+00:00",
    ]
    current_status = {"is_running": False, "state": "idle"}

    def fake_start_background_update():
        idx = run_counter["n"]
        run_counter["n"] += 1
        ts = timestamps[idx]
        current_status.clear()
        current_status.update(
            {
                "run_id": f"run-repeat-{idx + 1}",
                "state": "completed",
                "is_running": False,
                "finished_at": ts,
                "last_completed_at": ts,
            }
        )
        return True, dict(current_status)

    with (
        mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
        mock.patch.object(
            job_manager, "start_background_update", side_effect=fake_start_background_update
        ),
        mock.patch.object(
            job_manager, "get_job_status", side_effect=lambda: dict(current_status)
        ),
    ):
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        at.sidebar.text_input(key="cndc_admin_token").input("secret-token").run()

        # First refresh
        at = _find_sidebar_button(at, "Actualizar Datos CNDC")[0].click().run()
        assert len(at.sidebar.success) == 1
        first_msg = at.sidebar.success[0].value
        assert TIME_SUFFIX_RE.search(first_msg)

        # Second refresh updates timestamp text so screen readers announce the update
        at = _find_sidebar_button(at, "Actualizar Datos CNDC")[0].click().run()
        assert len(at.sidebar.success) == 1
        second_msg = at.sidebar.success[0].value
        assert TIME_SUFFIX_RE.search(second_msg)
        assert second_msg != first_msg


def test_clicking_refresh_clears_previous_status_when_new_job_starts(monkeypatch):
    monkeypatch.setenv("CNDC_ADMIN_TOKEN", "secret-token")

    current_status = {
        "run_id": "run-old",
        "state": "completed",
        "is_running": False,
        "finished_at": "2026-12-16T09:00:00+00:00",
        "last_completed_at": "2026-12-16T09:00:00+00:00",
    }

    def fake_start_background_update():
        current_status.clear()
        current_status.update(
            {
                "run_id": "run-new",
                "state": "running",
                "is_running": True,
                "current_stage_label": "Paso 1/3: Descarga CNDC",
            }
        )
        return True, dict(current_status)

    with (
        mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
        mock.patch.object(
            job_manager, "start_background_update", side_effect=fake_start_background_update
        ),
        mock.patch.object(
            job_manager, "get_job_status", side_effect=lambda: dict(current_status)
        ),
    ):
        at = AppTest.from_file(APP_PATH, default_timeout=15).run()
        assert len(at.sidebar.success) == 1
        assert "cndc_refresh_status" in at.session_state

        at.sidebar.text_input(key="cndc_admin_token").input("secret-token").run()
        at = _find_sidebar_button(at, "Actualizar Datos CNDC")[0].click().run()

        assert "cndc_refresh_status" not in at.session_state
        assert at.sidebar.success == []
        assert _find_sidebar_button(at, "Cerrar aviso") == []
