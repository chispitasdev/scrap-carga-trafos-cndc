import fcntl
import threading
import time
from datetime import date
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import actualizar_datos
import app as cndc_app
from src.etl import atomic_io, job_manager, loader, procesar_datos, scrap_clima, scrap_cndc

APP_PATH = str(Path(__file__).resolve().parents[1] / "app.py")


def _find_refresh_buttons(at: AppTest):
    return [
        b
        for b in at.sidebar.button
        if "Actualizar Datos CNDC" in (b.label or "")
    ]


class TestSidebarAuthGate:
    def test_unauthenticated_unconfigured_hides_button_and_blocks_etl(self, monkeypatch):
        """Exact reproduction check: unconfigured deployment hides refresh control and never triggers ETL."""
        monkeypatch.delenv("CNDC_ADMIN_TOKEN", raising=False)
        etl_calls = []
        bg_calls = []
        cache_clears = []

        def spy_etl_main(*args, **kwargs):
            etl_calls.append((args, kwargs))

        def spy_bg_start(*args, **kwargs):
            bg_calls.append((args, kwargs))
            return True, {"is_running": True, "state": "running"}

        def spy_cache_clear(*args, **kwargs):
            cache_clears.append((args, kwargs))

        with (
            mock.patch.object(actualizar_datos, "main", side_effect=spy_etl_main),
            mock.patch.object(job_manager, "start_background_update", side_effect=spy_bg_start),
            mock.patch.object(job_manager, "get_job_status", return_value={"is_running": False, "state": "idle"}),
            mock.patch.object(st.cache_data, "clear", side_effect=spy_cache_clear),
            mock.patch.object(loader, "limpiar_caches_dinamicos", side_effect=spy_cache_clear),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            target_buttons = _find_refresh_buttons(at)
            assert target_buttons == []
            if target_buttons and not getattr(target_buttons[0], "disabled", False):
                target_buttons[0].click().run()
                assert not etl_calls, "Unauthenticated session triggered actualizar_datos.main()"
                assert not bg_calls, "Unauthenticated session triggered start_background_update()"

        assert not etl_calls
        assert not bg_calls
        assert not cache_clears

    def test_configured_token_rejects_missing_token(self, monkeypatch):
        """When CNDC_ADMIN_TOKEN is set, clicking without a token is rejected with a generic error."""
        monkeypatch.setenv("CNDC_ADMIN_TOKEN", "super-secret-token")
        etl_calls = []
        bg_calls = []
        cache_clears = []

        with (
            mock.patch.object(actualizar_datos, "main", side_effect=lambda *a, **kw: etl_calls.append(1)),
            mock.patch.object(
                job_manager,
                "start_background_update",
                side_effect=lambda *a, **kw: (bg_calls.append(1) or True, {"is_running": True}),
            ),
            mock.patch.object(job_manager, "get_job_status", return_value={"is_running": False, "state": "idle"}),
            mock.patch.object(st.cache_data, "clear", side_effect=lambda *a, **kw: cache_clears.append(1)),
            mock.patch.object(loader, "limpiar_caches_dinamicos", side_effect=lambda *a, **kw: cache_clears.append(1)),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            target_buttons = _find_refresh_buttons(at)
            assert len(target_buttons) == 1
            at = target_buttons[0].click().run()

        assert not etl_calls
        assert not bg_calls
        assert not cache_clears
        assert any("Credenciales inválidas" in e.value for e in at.sidebar.error)

    def test_configured_token_rejects_invalid_token(self, monkeypatch):
        """Invalid admin token is rejected without invoking ETL or clearing cache."""
        monkeypatch.setenv("CNDC_ADMIN_TOKEN", "super-secret-token")
        etl_calls = []
        bg_calls = []
        cache_clears = []

        with (
            mock.patch.object(actualizar_datos, "main", side_effect=lambda *a, **kw: etl_calls.append(1)),
            mock.patch.object(
                job_manager,
                "start_background_update",
                side_effect=lambda *a, **kw: (bg_calls.append(1) or True, {"is_running": True}),
            ),
            mock.patch.object(job_manager, "get_job_status", return_value={"is_running": False, "state": "idle"}),
            mock.patch.object(st.cache_data, "clear", side_effect=lambda *a, **kw: cache_clears.append(1)),
            mock.patch.object(loader, "limpiar_caches_dinamicos", side_effect=lambda *a, **kw: cache_clears.append(1)),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="cndc_admin_token").input("wrong-token").run()
            target_buttons = _find_refresh_buttons(at)
            at = target_buttons[0].click().run()

        assert not etl_calls
        assert not bg_calls
        assert not cache_clears
        assert any("Credenciales inválidas" in e.value for e in at.sidebar.error)

    def test_configured_token_accepts_valid_token(self, monkeypatch):
        """Valid admin token launches background ETL update."""
        monkeypatch.setenv("CNDC_ADMIN_TOKEN", "super-secret-token")
        bg_calls = []

        def spy_bg_start(*args, **kwargs):
            bg_calls.append(1)
            return True, {"is_running": True, "state": "running"}

        with (
            mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
            mock.patch.object(job_manager, "start_background_update", side_effect=spy_bg_start),
            mock.patch.object(job_manager, "get_job_status", return_value={"is_running": False, "state": "idle"}),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="cndc_admin_token").input("super-secret-token").run()
            target_buttons = _find_refresh_buttons(at)
            target_buttons[0].click().run()

        assert len(bg_calls) == 1

    def test_valid_token_when_etl_skipped_does_not_clear_cache(self, monkeypatch):
        """When cooldown is active or job is already running, cache is not cleared and warning is shown."""
        monkeypatch.setenv("CNDC_ADMIN_TOKEN", "super-secret-token")
        cache_clears = []

        with (
            mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=0.0),
            mock.patch.object(
                job_manager,
                "start_background_update",
                return_value=(False, {"is_running": False, "state": "idle"}),
            ),
            mock.patch.object(job_manager, "get_job_status", return_value={"is_running": False, "state": "idle"}),
            mock.patch.object(st.cache_data, "clear", side_effect=lambda *a, **kw: cache_clears.append(1)),
            mock.patch.object(loader, "limpiar_caches_dinamicos", side_effect=lambda *a, **kw: cache_clears.append(1)),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="cndc_admin_token").input("super-secret-token").run()
            target_buttons = _find_refresh_buttons(at)
            at = target_buttons[0].click().run()

        assert not cache_clears
        assert len(at.sidebar.warning) >= 1

    def test_valid_token_during_cooldown_warns_without_starting_worker(self, monkeypatch):
        """When cooldown is active, valid admin token shows warning and does not launch background worker."""
        monkeypatch.setenv("CNDC_ADMIN_TOKEN", "super-secret-token")
        bg_calls = []

        with (
            mock.patch.object(actualizar_datos, "get_cooldown_remaining", return_value=120.0),
            mock.patch.object(
                job_manager,
                "start_background_update",
                side_effect=lambda *a, **kw: (bg_calls.append(1) or True, {"is_running": True}),
            ),
            mock.patch.object(job_manager, "get_job_status", return_value={"is_running": False, "state": "idle"}),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="cndc_admin_token").input("super-secret-token").run()
            target_buttons = _find_refresh_buttons(at)
            at = target_buttons[0].click().run()

        assert not bg_calls
        assert len(at.sidebar.warning) >= 1

    def test_verify_admin_token_constant_time(self):
        assert cndc_app._verify_admin_token("abc", "abc") is True
        assert cndc_app._verify_admin_token("abc", "abd") is False
        assert cndc_app._verify_admin_token("", "abc") is False
        assert cndc_app._verify_admin_token(None, "abc") is False
        assert cndc_app._verify_admin_token("abc", None) is False
        # Non-ASCII tokens must not raise TypeError in hmac.compare_digest
        assert cndc_app._verify_admin_token("cláve-ñ", "cláve-ñ") is True


class TestETLLockingAndCooldown:
    def test_concurrent_run_exits_cleanly_without_running_etl(self, tmp_path, monkeypatch):
        lock_path = tmp_path / ".etl_refresh.lock"
        last_run_path = tmp_path / ".etl_last_run"
        monkeypatch.setattr(actualizar_datos, "LOCK_FILE", lock_path)
        monkeypatch.setattr(actualizar_datos, "LAST_RUN_FILE", last_run_path)

        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow_cndc():
            calls.append("cndc")
            started.set()
            release.wait(timeout=5)

        with (
            mock.patch.object(scrap_cndc, "descargar_incremental", side_effect=slow_cndc),
            mock.patch.object(procesar_datos, "main_procesamiento", side_effect=lambda: calls.append("proc")),
            mock.patch.object(scrap_clima, "main", side_effect=lambda: calls.append("clima")),
        ):
            results = []
            t1 = threading.Thread(target=lambda: results.append(actualizar_datos.main(cooldown_seconds=0)))
            t1.start()
            assert started.wait(timeout=5)

            # Second concurrent run must fail fast and not invoke any ETL step
            second_result = actualizar_datos.main(cooldown_seconds=0)
            assert second_result is False

            release.set()
            t1.join(timeout=5)

        assert results == [True]
        assert calls == ["cndc", "proc", "clima"]

    def test_cross_fd_lock_blocks_second_run(self, tmp_path, monkeypatch):
        lock_path = tmp_path / ".etl_refresh.lock"
        last_run_path = tmp_path / ".etl_last_run"
        monkeypatch.setattr(actualizar_datos, "LOCK_FILE", lock_path)
        monkeypatch.setattr(actualizar_datos, "LAST_RUN_FILE", last_run_path)

        with open(lock_path, "a+", encoding="utf-8") as external_lock:
            fcntl.flock(external_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with (
                    mock.patch.object(scrap_cndc, "descargar_incremental") as m_cndc,
                    mock.patch.object(procesar_datos, "main_procesamiento") as m_proc,
                    mock.patch.object(scrap_clima, "main") as m_clima,
                ):
                    assert actualizar_datos.main(cooldown_seconds=0) is False
                    m_cndc.assert_not_called()
                    m_proc.assert_not_called()
                    m_clima.assert_not_called()
            finally:
                fcntl.flock(external_lock.fileno(), fcntl.LOCK_UN)

    def test_lock_released_on_exception_and_no_cooldown_recorded(self, tmp_path, monkeypatch):
        lock_path = tmp_path / ".etl_refresh.lock"
        last_run_path = tmp_path / ".etl_last_run"
        monkeypatch.setattr(actualizar_datos, "LOCK_FILE", lock_path)
        monkeypatch.setattr(actualizar_datos, "LAST_RUN_FILE", last_run_path)

        with (
            mock.patch.object(scrap_cndc, "descargar_incremental", side_effect=RuntimeError("boom")),
            mock.patch.object(procesar_datos, "main_procesamiento"),
            mock.patch.object(scrap_clima, "main"),
        ):
            with pytest.raises(RuntimeError, match="boom"):
                actualizar_datos.main(cooldown_seconds=300)

        assert not last_run_path.exists()

        # Lock must be released so a subsequent run succeeds immediately
        with (
            mock.patch.object(scrap_cndc, "descargar_incremental") as m_cndc,
            mock.patch.object(procesar_datos, "main_procesamiento") as m_proc,
            mock.patch.object(scrap_clima, "main") as m_clima,
        ):
            assert actualizar_datos.main(cooldown_seconds=300) is True
            m_cndc.assert_called_once()
            m_proc.assert_called_once()
            m_clima.assert_called_once()

    def test_cooldown_blocks_immediate_rerun_and_allows_after_expiry(self, tmp_path, monkeypatch):
        lock_path = tmp_path / ".etl_refresh.lock"
        last_run_path = tmp_path / ".etl_last_run"
        monkeypatch.setattr(actualizar_datos, "LOCK_FILE", lock_path)
        monkeypatch.setattr(actualizar_datos, "LAST_RUN_FILE", last_run_path)

        with (
            mock.patch.object(scrap_cndc, "descargar_incremental") as m_cndc,
            mock.patch.object(procesar_datos, "main_procesamiento") as m_proc,
            mock.patch.object(scrap_clima, "main") as m_clima,
        ):
            assert actualizar_datos.main(cooldown_seconds=60) is True
            assert m_cndc.call_count == 1
            assert m_proc.call_count == 1
            assert m_clima.call_count == 1

            # Immediate second call within cooldown must skip
            assert actualizar_datos.main(cooldown_seconds=60) is False
            assert m_cndc.call_count == 1

            # Simulate elapsed cooldown
            last_run_path.write_text(f"{time.time() - 120:.6f}\n", encoding="utf-8")
            assert actualizar_datos.main(cooldown_seconds=60) is True
            assert m_cndc.call_count == 2


class TestTimeoutAndAtomicWrites:
    def test_scrap_clima_passes_explicit_http_timeout(self):
        fake_resp = mock.MagicMock()
        fake_resp.json.return_value = {
            "hourly": {
                "time": ["2025-01-01T00:00", "2025-01-01T01:00"],
                "temperature_2m": [20.0, 21.0],
            }
        }
        with mock.patch.object(scrap_clima.requests, "get", return_value=fake_resp) as m_get:
            df = scrap_clima.descargar_clima(-17.78, -63.18, date(2025, 1, 1), date(2025, 1, 1))

        assert df is not None and len(df) == 2
        _, kwargs = m_get.call_args
        assert "timeout" in kwargs and kwargs["timeout"] > 0

    def test_atomic_csv_and_parquet_writes_replace_cleanly(self, tmp_path):
        df1 = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
        df2 = pd.DataFrame({"a": [3, 4], "b": ["z", "w"]})

        csv_path = tmp_path / "out.csv"
        parquet_path = tmp_path / "out.parquet"

        atomic_io.write_csv_atomic(df1, csv_path, index=False, encoding="utf-8-sig")
        atomic_io.write_parquet_atomic(df1, parquet_path, index=False)

        assert pd.read_csv(csv_path)["a"].tolist() == [1, 2]
        assert pd.read_parquet(parquet_path)["a"].tolist() == [1, 2]

        # Overwrite atomically
        atomic_io.write_csv_atomic(df2, csv_path, index=False, encoding="utf-8-sig")
        atomic_io.write_parquet_atomic(df2, parquet_path, index=False)

        assert pd.read_csv(csv_path)["a"].tolist() == [3, 4]
        assert pd.read_parquet(parquet_path)["a"].tolist() == [3, 4]
        assert list(tmp_path.glob("*.tmp")) == []

    def test_atomic_write_preserves_existing_file_on_failure(self, tmp_path):
        target = tmp_path / "existing.csv"
        target.write_text("original\n", encoding="utf-8")

        def failing_writer(tmp_file: Path):
            tmp_file.write_text("partial-corrupt", encoding="utf-8")
            raise IOError("simulated disk error")

        with pytest.raises(IOError, match="simulated disk error"):
            atomic_io._atomic_write(target, failing_writer)

        assert target.read_text(encoding="utf-8") == "original\n"
        assert list(tmp_path.glob("*.tmp")) == []
