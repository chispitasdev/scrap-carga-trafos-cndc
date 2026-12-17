from datetime import datetime, timedelta
import hmac
import io
import os
import pandas as pd
import streamlit as st
import actualizar_datos
from src.etl import job_manager, loader
from src.logic import metrics
from src.ui import a11y, cards, charts

PRESETS_RANGO_FECHAS = [
    "Últimos 7 días",
    "Últimos 30 días",
    "Últimos 90 días",
    "Todo el historial",
    "Personalizado",
]
PRESET_RANGO_DEFECTO = "Últimos 30 días"


def calcular_ventana_fechas(min_ts, max_ts, preset):
    """
    Calcula (fecha_inicio, fecha_fin) a partir de los timestamps mínimo/máximo
    disponibles y el preset seleccionado, acotando siempre al rango disponible.
    """
    min_date = pd.Timestamp(min_ts).date()
    max_date = pd.Timestamp(max_ts).date()

    dias_por_preset = {
        "Últimos 7 días": 6,
        "Últimos 30 días": 29,
        "Últimos 90 días": 89,
    }

    if preset == "Todo el historial":
        return min_date, max_date

    dias = dias_por_preset.get(preset, 29)
    fecha_inicio = max(min_date, max_date - timedelta(days=dias))
    return fecha_inicio, max_date


def generar_csv_bytes(df):
    """
    Serializa un DataFrame a CSV en memoria con codificación UTF-8 con BOM (utf-8-sig),
    preservando todas las columnas originales.
    """
    buffer = io.BytesIO()
    df.to_csv(buffer, index=False, encoding="utf-8-sig")
    return buffer.getvalue()


def renderizar_selector_rango_fechas(min_ts, max_ts, key_prefix):
    """
    Renderiza el selector de ventana de fechas con accesos rápidos (por defecto 30 días)
    y opción personalizada. Retorna (fecha_inicio, fecha_fin, preset).
    """
    min_date = pd.Timestamp(min_ts).date()
    max_date = pd.Timestamp(max_ts).date()

    preset = st.radio(
        "Rango de fechas:",
        PRESETS_RANGO_FECHAS,
        index=PRESETS_RANGO_FECHAS.index(PRESET_RANGO_DEFECTO),
        horizontal=True,
        key=f"{key_prefix}_preset_rango",
    )

    if preset == "Personalizado":
        default_start, default_end = calcular_ventana_fechas(
            min_ts, max_ts, PRESET_RANGO_DEFECTO
        )
        rango_seleccionado = st.date_input(
            "Selecciona fecha de inicio y fin:",
            value=(default_start, default_end),
            min_value=min_date,
            max_value=max_date,
            key=f"{key_prefix}_rango_personalizado",
        )
        if isinstance(rango_seleccionado, (tuple, list)):
            if len(rango_seleccionado) == 2:
                fecha_inicio, fecha_fin = rango_seleccionado
            elif len(rango_seleccionado) == 1:
                fecha_inicio = fecha_fin = rango_seleccionado[0]
            else:
                fecha_inicio, fecha_fin = default_start, default_end
        else:
            fecha_inicio = fecha_fin = rango_seleccionado

        if fecha_inicio > fecha_fin:
            fecha_inicio, fecha_fin = fecha_fin, fecha_inicio
    else:
        fecha_inicio, fecha_fin = calcular_ventana_fechas(min_ts, max_ts, preset)

    st.caption(f"Ventana activa: {fecha_inicio} a {fecha_fin}")
    return fecha_inicio, fecha_fin, preset

ADMIN_TOKEN_ENV_VAR = "CNDC_ADMIN_TOKEN"


def _get_configured_admin_token() -> str | None:
    """Return configured admin token from env var or st.secrets, or None."""
    env_token = os.environ.get(ADMIN_TOKEN_ENV_VAR)
    if env_token and env_token.strip():
        return env_token.strip()

    try:
        secret_token = st.secrets.get(ADMIN_TOKEN_ENV_VAR)
    except Exception:
        secret_token = None

    if isinstance(secret_token, str) and secret_token.strip():
        return secret_token.strip()
    return None


def _verify_admin_token(submitted_token: str | None, configured_token: str | None) -> bool:
    """Verify submitted admin token in constant time."""
    if not submitted_token or not configured_token:
        return False
    return hmac.compare_digest(
        submitted_token.encode("utf-8"),
        configured_token.encode("utf-8"),
    )

# --- 1. CONFIGURACIÓN BÁSICA DE PÁGINA ---
st.set_page_config(
    page_title="CNDC - Monitoreo de Demanda Eléctrica",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)
a11y.configure_spanish_page_language()


@st.cache_resource
def _estado_refresco_cache():
    """Rastrea el último run_id aplicado para invalidar cachés dinámicas una sola vez por corrida."""
    return {"last_applied_run_id": None}


def _sincronizar_caches_tras_actualizacion(status: dict) -> bool:
    """Invalida únicamente las cachés dinámicas cuando finaliza una nueva corrida exitosa."""
    if status.get("state") != "completed":
        return False

    run_id = status.get("run_id") or status.get("finished_at")
    if not run_id:
        return False

    tracker = _estado_refresco_cache()
    if tracker["last_applied_run_id"] != run_id:
        loader.limpiar_caches_dinamicos()
        tracker["last_applied_run_id"] = run_id
        return True
    return False


def _formatear_timestamp(ts_iso: str | None) -> str:
    if not ts_iso:
        return "Nunca"
    try:
        dt = datetime.fromisoformat(ts_iso)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(ts_iso)


def _renderizar_progreso_etapas(status: dict) -> None:
    etapa_actual = status.get("current_stage_label") or "Actualización en curso..."
    st.info(f"⏳ **En ejecución:** {etapa_actual}")

    iconos = {
        "pending": "⚪",
        "running": "🔵",
        "completed": "✅",
        "failed": "❌",
    }
    stages = status.get("stages") or {}
    lineas = []
    for key, default_label in job_manager.PIPELINE_STAGES:
        info = stages.get(key) or {}
        estado_etapa = info.get("status", "pending")
        label = info.get("label") or default_label
        lineas.append(f"{iconos.get(estado_etapa, '⚪')} {label}")

    if lineas:
        st.caption("  \n".join(lineas))


REFRESH_STATUS_SESSION_KEY = "cndc_refresh_status"
REFRESH_DISMISSED_KEY = "cndc_refresh_dismissed_key"
REFRESH_SYNCED_KEY = "cndc_refresh_synced_key"


def _formatear_hora_aviso(ts_iso: str | None = None) -> str:
    if ts_iso:
        try:
            dt = datetime.fromisoformat(ts_iso)
            return dt.astimezone().strftime("%H:%M:%S")
        except ValueError:
            pass
    return datetime.now().strftime("%H:%M:%S")


def _clave_estado_aviso(status: dict) -> tuple[str, str | None] | None:
    if status.get("is_running"):
        return None
    state = status.get("state")
    if state not in ("completed", "failed"):
        return None
    identifier = (
        status.get("run_id")
        or status.get("finished_at")
        or status.get("updated_at")
        or status.get("last_completed_at")
        or status.get("error")
    )
    return (state, identifier)


def _guardar_aviso_actualizacion(
    level: str,
    message: str,
    run_key: tuple[str, str | None] | None = None,
    ts_iso: str | None = None,
) -> None:
    hora = _formatear_hora_aviso(ts_iso)
    payload: dict[str, object] = {
        "level": level,
        "message": f"{message} ({hora})",
    }
    if run_key is not None:
        payload["run_key"] = run_key
    st.session_state[REFRESH_STATUS_SESSION_KEY] = payload


def _sincronizar_estado_aviso_actualizacion(status: dict) -> None:
    if status.get("is_running"):
        current = st.session_state.get(REFRESH_STATUS_SESSION_KEY)
        if isinstance(current, dict) and current.get("run_key") is not None:
            st.session_state.pop(REFRESH_STATUS_SESSION_KEY, None)
        return

    run_key = _clave_estado_aviso(status)
    if run_key is None:
        return
    if st.session_state.get(REFRESH_DISMISSED_KEY) == run_key:
        return
    if st.session_state.get(REFRESH_SYNCED_KEY) == run_key:
        return

    if status.get("state") == "completed":
        _guardar_aviso_actualizacion(
            "success",
            "¡Datos actualizados con éxito!",
            run_key=run_key,
            ts_iso=status.get("finished_at") or status.get("last_completed_at"),
        )
    elif status.get("state") == "failed":
        error_msg = status.get("error") or "Error desconocido durante la actualización."
        _guardar_aviso_actualizacion(
            "error",
            f"Error en actualización: {error_msg}",
            run_key=run_key,
            ts_iso=status.get("finished_at") or status.get("updated_at"),
        )
    st.session_state[REFRESH_SYNCED_KEY] = run_key


def _cerrar_aviso_actualizacion() -> None:
    current = st.session_state.pop(REFRESH_STATUS_SESSION_KEY, None)
    if isinstance(current, dict) and current.get("run_key") is not None:
        st.session_state[REFRESH_DISMISSED_KEY] = current["run_key"]


def _renderizar_aviso_actualizacion_persistente() -> None:
    aviso = st.session_state.get(REFRESH_STATUS_SESSION_KEY)
    if not isinstance(aviso, dict):
        return
    message = aviso.get("message")
    if not message:
        return

    level = aviso.get("level")
    if level == "success":
        st.sidebar.success(message)
    elif level == "error":
        st.sidebar.error(message)
    elif level == "warning":
        st.sidebar.warning(message)
    else:
        st.sidebar.info(message)

    st.sidebar.button(
        "Cerrar aviso",
        key="btn_cerrar_aviso_cndc",
        on_click=_cerrar_aviso_actualizacion,
        use_container_width=True,
    )


def _renderizar_panel_actualizacion_sidebar() -> None:
    status = job_manager.get_job_status()
    _sincronizar_caches_tras_actualizacion(status)
    is_running = bool(status.get("is_running"))

    configured_admin_token = _get_configured_admin_token()
    if configured_admin_token is not None:
        submitted_admin_token = st.sidebar.text_input(
            "Token de administrador",
            type="password",
            key="cndc_admin_token",
            help="Ingresa el token de administrador para habilitar la actualización de datos.",
        )
        if st.sidebar.button(
            "🔄 Actualizar Datos CNDC",
            help="Descarga e integra los datos más recientes del CNDC y clima en segundo plano",
            use_container_width=True,
            disabled=is_running,
        ):
            st.session_state.pop(REFRESH_STATUS_SESSION_KEY, None)
            if not _verify_admin_token(submitted_admin_token, configured_admin_token):
                _guardar_aviso_actualizacion(
                    "error",
                    "Credenciales inválidas o no autorizadas.",
                )
            elif actualizar_datos.get_cooldown_remaining() > 0:
                _guardar_aviso_actualizacion(
                    "warning",
                    "Ya hay una actualización en curso o se realizó una recientemente. Intenta más tarde.",
                )
            else:
                try:
                    started, status = job_manager.start_background_update()
                except Exception as exc:
                    _guardar_aviso_actualizacion(
                        "error",
                        f"Error en actualización: {exc}",
                    )
                    st.rerun()
                else:
                    if started:
                        st.session_state.pop(REFRESH_DISMISSED_KEY, None)
                        st.session_state.pop(REFRESH_SYNCED_KEY, None)
                        _sincronizar_caches_tras_actualizacion(status)
                        _sincronizar_estado_aviso_actualizacion(status)
                        st.rerun()
                    elif status.get("state") == "failed":
                        st.session_state.pop(REFRESH_DISMISSED_KEY, None)
                        st.session_state.pop(REFRESH_SYNCED_KEY, None)
                        _sincronizar_estado_aviso_actualizacion(status)
                        st.rerun()
                    else:
                        _guardar_aviso_actualizacion(
                            "warning",
                            "Ya hay una actualización en curso o se realizó una recientemente. Intenta más tarde.",
                        )

    _sincronizar_estado_aviso_actualizacion(status)

    if status.get("is_running"):
        if hasattr(st, "fragment"):

            @st.fragment(run_every="2s")
            def _monitor_progreso_activo():
                live_status = job_manager.get_job_status()
                if not live_status.get("is_running"):
                    _sincronizar_caches_tras_actualizacion(live_status)
                    _sincronizar_estado_aviso_actualizacion(live_status)
                    st.rerun()
                _renderizar_progreso_etapas(live_status)

            with st.sidebar:
                _monitor_progreso_activo()
        else:
            with st.sidebar:
                _renderizar_progreso_etapas(status)
                if st.button("🔎 Comprobar estado", use_container_width=True):
                    st.rerun()

    _renderizar_aviso_actualizacion_persistente()

    last_completed = status.get("last_completed_at")
    if last_completed:
        st.sidebar.caption(
            f"🕒 Última actualización exitosa: {_formatear_timestamp(last_completed)}"
        )


# --- 2. INTERFAZ PRINCIPAL (UI) ---
def main():
    # --- BARRA LATERAL (SIDEBAR) ---
    st.sidebar.title("⚡ CNDC Bolivia")
    st.sidebar.caption("Sistema de Monitoreo de Carga Eléctrica y Clima")

    # Navegación Principal
    modo_vista = st.sidebar.radio(
        "Selecciona una vista:",
        [
            "🌐 Panorama General (SIN)",
            "⚡ Análisis por Subestación",
            "📈 Comparativa Multisubestación",
        ],
        index=0,
    )

    st.sidebar.divider()

    # Panel no bloqueante para actualización en segundo plano (protegido por token admin)
    _renderizar_panel_actualizacion_sidebar()

    # Obtener lista de subestaciones disponibles
    lista_subs = loader.obtener_subestaciones()

    if not lista_subs:
        st.error(
            "No se encontraron archivos de datos en la carpeta data/SE_Carga_3min_parquet."
        )
        return

    # ==========================================
    # VISTA 1: PANORAMA GENERAL DEL SIN
    # ==========================================
    if modo_vista == "🌐 Panorama General (SIN)":
        st.title("🌐 Monitoreo Global del Sistema Interconectado Nacional (SIN)")
        st.markdown(
            "Visión consolidada de demanda eléctrica y ubicación de las 61 subestaciones de Bolivia."
        )

        df_resumen = loader.cargar_resumen_sistema()

        if df_resumen is not None and not df_resumen.empty:
            # Fila de Métricas Globales Nativas
            col1, col2, col3, col4 = st.columns(4)

            total_subs = len(df_resumen)
            demanda_total = df_resumen["Ultimo_MW"].sum()
            max_demanda_historica = df_resumen["Pico_Historico_MW"].sum()
            id_top = df_resumen["Pico_Historico_MW"].idxmax()
            sub_mayor_demanda = df_resumen.loc[id_top]["Subestacion"]
            max_valor_top = df_resumen.loc[id_top]["Pico_Historico_MW"]

            cards.mostrar_tarjeta_metrica(
                col1,
                "Total Subestaciones",
                total_subs,
                "SE",
                "Monitoreadas activamente",
            )
            cards.mostrar_tarjeta_metrica(
                col2,
                "Demanda Última Registrada",
                demanda_total,
                "MW",
                "Suma del SIN",
            )
            cards.mostrar_tarjeta_metrica(
                col3,
                "Pico Histórico Consolidado",
                max_demanda_historica,
                "MW",
                "Capacidad pico acumulada",
            )
            cards.mostrar_tarjeta_metrica(
                col4,
                "Subestación Mayor Pico",
                sub_mayor_demanda,
                "",
                f"Pico: {max_valor_top:.2f} MW",
            )

            st.divider()

            # Mapa + Gráfico Top 10
            col_mapa, col_top = st.columns([1.2, 1])

            with col_mapa:
                fig_mapa = charts.crear_mapa_subestaciones(df_resumen)
                resumen_mapa, desc_mapa, tabla_mapa = (
                    charts.preparar_datos_accesibles_mapa(df_resumen)
                )
                if fig_mapa:
                    charts.render_accessible_chart(
                        fig=fig_mapa,
                        title="Mapa Geográfico de Subestaciones del SIN",
                        summary=resumen_mapa,
                        data_df=tabla_mapa,
                        csv_filename="sin_mapa_subestaciones.csv",
                        key_prefix="vista1_mapa",
                        long_description=desc_mapa,
                        expander_label="📋 Datos accesibles del mapa (coordenadas y demanda)",
                        compact_table=True,
                    )

            with col_top:
                fig_top = charts.crear_grafico_top_subestaciones(df_resumen, top_n=10)
                resumen_top, desc_top, tabla_top = (
                    charts.preparar_datos_accesibles_top(df_resumen, top_n=10)
                )
                if fig_top:
                    charts.render_accessible_chart(
                        fig=fig_top,
                        title="Top 10 Subestaciones con Mayor Demanda Histórica",
                        summary=resumen_top,
                        data_df=tabla_top,
                        csv_filename="sin_top10_subestaciones.csv",
                        key_prefix="vista1_top10",
                        long_description=desc_top,
                        expander_label="📋 Tabla clasificada accesible — Top 10 Subestaciones",
                        compact_table=True,
                    )

            # Tabla Consolidada
            with st.expander(
                "📋 Tabla Consolidada de Subestaciones", expanded=False
            ):
                st.dataframe(
                    df_resumen.sort_values("Pico_Historico_MW", ascending=False),
                    column_config={
                        "Subestacion": "Subestación",
                        "Ultimo_MW": st.column_config.NumberColumn(
                            "Última Carga (MW)", format="%.2f MW"
                        ),
                        "Pico_Historico_MW": st.column_config.NumberColumn(
                            "Pico Histórico (MW)", format="%.2f MW"
                        ),
                        "Ultimo_Registro": st.column_config.DatetimeColumn(
                            "Último Registro", format="DD MMM YYYY, HH:mm"
                        ),
                        "Latitud": st.column_config.NumberColumn(
                            "Latitud", format="%.4f"
                        ),
                        "Longitud": st.column_config.NumberColumn(
                            "Longitud", format="%.4f"
                        ),
                    },
                    use_container_width=True,
                    height=350,
                )

    # ==========================================
    # VISTA 2: ANÁLISIS DETALLADO POR SUBESTACIÓN
    # ==========================================
    elif modo_vista == "⚡ Análisis por Subestación":
        seleccion = st.sidebar.selectbox("Selecciona una Subestación:", lista_subs)

        st.title(f"⚡ Análisis Detallado — Subestación {seleccion}")

        df_carga = loader.cargar_datos_subestacion(seleccion)
        df_clima = loader.cargar_datos_clima(seleccion)
        df_meta = loader.cargar_metadatos_trafos()

        if df_carga is not None and not df_carga.empty:
            # Métricas Nativas Nivel Subestación
            col1, col2, col3, col4 = st.columns(4)

            max_mw, fecha_pico, hora_pico, dias_desde = (
                metrics.calcular_pico_historico(df_carga)
            )
            ultimo_max, fecha_ultimo, hora_ultimo = (
                metrics.calcular_ultimo_pico_diario(df_carga)
            )
            capacidad_mva, pct_carga = metrics.calcular_estado_carga(
                df_meta, seleccion, ultimo_max
            )

            temp_actual = "N/A"
            if df_clima is not None and not df_clima.empty:
                temp_actual = f"{df_clima.iloc[-1]['Temperatura_C']:.1f} °C"

            cards.mostrar_tarjeta_metrica(
                col1,
                "Pico Histórico",
                max_mw,
                "MW",
                f"{fecha_pico} {hora_pico}",
                delta=f"Hace {dias_desde} días",
            )
            cards.mostrar_tarjeta_metrica(
                col2,
                "Último Pico Diario",
                ultimo_max,
                "MW",
                f"{fecha_ultimo} {hora_ultimo}",
            )
            cards.mostrar_tarjeta_metrica(
                col3,
                "Capacidad Instalada",
                capacidad_mva if capacidad_mva > 0 else "N/A",
                "MVA",
                f"Carga: {pct_carga:.1f}%"
                if capacidad_mva > 0
                else "Sin metadatos MVA",
            )
            cards.mostrar_tarjeta_metrica(
                col4, "Temperatura Local", temp_actual, "", "Open-Meteo SIN"
            )

            st.divider()

            # Selector de Ventana de Fechas (por defecto últimos 30 días)
            min_ts = df_carga["Timestamp"].min()
            max_ts = df_carga["Timestamp"].max()
            fecha_inicio, fecha_fin, _ = renderizar_selector_rango_fechas(
                min_ts, max_ts, key_prefix="vista2"
            )

            tiene_clima = df_clima is not None and not df_clima.empty
            tiene_capacidad = capacidad_mva is not None and capacidad_mva > 0

            df_carga_ventana = charts.filtrar_por_rango_fechas(
                df_carga, fecha_inicio, fecha_fin
            )
            df_clima_ventana = (
                charts.filtrar_por_rango_fechas(df_clima, fecha_inicio, fecha_fin)
                if tiene_clima
                else None
            )
            df_combinado_v2 = charts.combinar_carga_clima_capacidad(
                df_carga_ventana, df_clima_ventana, capacidad_mva
            )

            # Pestañas de Análisis
            tab_grafico, tab_datos, tab_detalles = st.tabs(
                [
                    "📈 Curva de Carga y Clima",
                    "📊 Registro de Datos",
                    "ℹ️ Información Técnica",
                ]
            )

            with tab_grafico:
                st.markdown("**Controles de teclado (series visibles):**")
                col_s1, col_s2, col_s3 = st.columns(3)
                with col_s1:
                    mostrar_demanda = st.checkbox(
                        "Mostrar Demanda Eléctrica (MW)",
                        value=True,
                        key=f"v2_chk_demanda_{seleccion}",
                    )
                with col_s2:
                    mostrar_temperatura = st.checkbox(
                        "Mostrar Temperatura (°C)",
                        value=tiene_clima,
                        disabled=not tiene_clima,
                        key=f"v2_chk_temp_{seleccion}",
                    )
                with col_s3:
                    mostrar_capacidad = st.checkbox(
                        "Mostrar Capacidad Nominal (MVA)",
                        value=tiene_capacidad,
                        disabled=not tiene_capacidad,
                        key=f"v2_chk_cap_{seleccion}",
                    )

                if df_carga_ventana is None or df_carga_ventana.empty:
                    st.info(
                        "No hay registros disponibles para el rango de fechas seleccionado."
                    )
                elif not (mostrar_demanda or mostrar_temperatura or mostrar_capacidad):
                    st.warning(
                        "Activa al menos una serie (Demanda, Temperatura o Capacidad Nominal) "
                        "para visualizar el gráfico."
                    )
                else:
                    fig_doble = charts.crear_grafico_doble_eje(
                        df_carga_ventana,
                        df_clima_ventana,
                        seleccion,
                        capacidad_mva,
                        mostrar_demanda=mostrar_demanda,
                        mostrar_temperatura=mostrar_temperatura,
                        mostrar_capacidad=mostrar_capacidad,
                    )
                    resumen_doble, desc_doble, tabla_doble = (
                        charts.preparar_datos_accesibles_doble_eje(
                            df_combinado_v2,
                            seleccion,
                            capacidad_mva=capacidad_mva,
                            mostrar_demanda=mostrar_demanda,
                            mostrar_temperatura=mostrar_temperatura,
                            mostrar_capacidad=mostrar_capacidad,
                        )
                    )
                    charts.render_accessible_chart(
                        fig=fig_doble,
                        title=f"Curva de Carga y Clima — {seleccion}",
                        summary=resumen_doble,
                        data_df=tabla_doble,
                        csv_filename=f"{seleccion}_carga_clima_capacidad_{fecha_inicio}_{fecha_fin}.csv",
                        key_prefix=f"vista2_doble_{seleccion}",
                        long_description=desc_doble,
                        expander_label="📋 Tabla accesible de carga, temperatura y capacidad nominal",
                        lazy_csv=True,
                    )

            with tab_datos:
                st.subheader("Explorador de Registros (Resolución 3 minutos)")
                col_info, col_export = st.columns([3, 1])
                with col_info:
                    st.caption(
                        f"Mostrando {len(df_carga_ventana):,} registros combinados de carga (MW), "
                        f"temperatura (°C) y capacidad nominal (MVA) en la ventana activa "
                        f"({fecha_inicio} a {fecha_fin}) de {len(df_carga):,} totales."
                    )

                with col_export:
                    export_key = (seleccion, str(fecha_inicio), str(fecha_fin))
                    if st.session_state.get("vista2_csv_key") != export_key:
                        st.session_state.pop("vista2_csv_bytes", None)
                        st.session_state.pop("vista2_csv_key", None)

                    if df_carga_ventana is not None and not df_carga_ventana.empty:
                        if st.button(
                            "📦 Preparar CSV (ventana activa)",
                            key="btn_preparar_csv_vista2",
                            use_container_width=True,
                        ):
                            st.session_state["vista2_csv_bytes"] = generar_csv_bytes(
                                df_carga_ventana
                            )
                            st.session_state["vista2_csv_key"] = export_key

                        if (
                            st.session_state.get("vista2_csv_key") == export_key
                            and "vista2_csv_bytes" in st.session_state
                        ):
                            st.download_button(
                                label="📥 Descargar CSV (ventana activa)",
                                data=st.session_state["vista2_csv_bytes"],
                                file_name=f"{seleccion}_carga_3min_{fecha_inicio}_{fecha_fin}.csv",
                                mime="text/csv",
                                use_container_width=True,
                            )

                st.dataframe(
                    df_combinado_v2,
                    column_config={
                        "Timestamp": st.column_config.DatetimeColumn(
                            "Fecha/Hora", format="DD MMM YYYY, HH:mm"
                        ),
                        "MW": st.column_config.NumberColumn(
                            "Potencia (MW)", format="%.2f MW"
                        ),
                        "Temperatura_C": st.column_config.NumberColumn(
                            "Temperatura (°C)", format="%.1f °C"
                        ),
                        "Capacidad_Nominal_MVA": st.column_config.NumberColumn(
                            "Capacidad Nominal (MVA)", format="%.2f MVA"
                        ),
                        "Max_Diario_MW": st.column_config.NumberColumn(
                            "Máx Diario (MW)", format="%.2f MW"
                        ),
                        "Hora_Pico_Reg": "Hora Pico Registrada",
                    },
                    use_container_width=True,
                    height=450,
                )

            with tab_detalles:
                st.subheader("Ficha Técnica de la Subestación")
                col_d1, col_d2 = st.columns(2)
                with col_d1:
                    st.json(
                        {
                            "Subestación": seleccion,
                            "Registros Totales Carga": len(df_carga),
                            "Fecha Inicio": str(df_carga["Timestamp"].min()),
                            "Fecha Cierre": str(df_carga["Timestamp"].max()),
                            "Resolución Temporal": "3 minutos",
                        }
                    )
                with col_d2:
                    if df_clima is not None and not df_clima.empty:
                        st.json(
                            {
                                "Registros Clima Totales": len(df_clima),
                                "Temp Mínima Historica": f"{df_clima['Temperatura_C'].min():.1f} °C",
                                "Temp Máxima Historica": f"{df_clima['Temperatura_C'].max():.1f} °C",
                                "Temp Promedio": f"{df_clima['Temperatura_C'].mean():.1f} °C",
                            }
                        )

    # ==========================================
    # VISTA 3: COMPARATIVA MULTISUBESTACIÓN
    # ==========================================
    elif modo_vista == "📈 Comparativa Multisubestación":
        st.title("📈 Comparativa Multisubestaciones")
        st.markdown(
            "Selecciona varias subestaciones para comparar sus curvas de demanda superpuestas en el mismo gráfico."
        )

        subs_seleccionadas = st.multiselect(
            "Selecciona subestaciones a comparar:",
            lista_subs,
            default=lista_subs[:3] if len(lista_subs) >= 3 else lista_subs,
        )

        if subs_seleccionadas:
            dict_subs = {}
            fechas_disponibles = []
            for sub in subs_seleccionadas:
                df_sub = loader.cargar_datos_subestacion(sub)
                if df_sub is not None and not df_sub.empty:
                    dict_subs[sub] = df_sub
                    ts_sub = pd.to_datetime(df_sub["Timestamp"], errors="coerce").dropna()
                    if not ts_sub.empty:
                        fechas_disponibles.append(ts_sub.min().date())
                        fechas_disponibles.append(ts_sub.max().date())

            if not dict_subs or not fechas_disponibles:
                st.warning(
                    "No se encontraron registros válidos para las subestaciones seleccionadas."
                )
            else:
                min_ts = min(df["Timestamp"].min() for df in dict_subs.values())
                max_ts = max(df["Timestamp"].max() for df in dict_subs.values())
                fecha_inicio, fecha_fin, _ = renderizar_selector_rango_fechas(
                    min_ts, max_ts, key_prefix="vista3"
                )

                st.markdown("**Controles de teclado (visibilidad de series):**")
                num_cols_chk = min(len(dict_subs), 4)
                cols_chk = st.columns(num_cols_chk)
                subs_visibles = []
                for idx, sub in enumerate(dict_subs.keys()):
                    with cols_chk[idx % num_cols_chk]:
                        if st.checkbox(
                            f"Mostrar {sub}",
                            value=True,
                            key=f"v3_chk_serie_{sub}",
                        ):
                            subs_visibles.append(sub)

                if not subs_visibles:
                    st.warning(
                        "Activa al menos una subestación en las casillas de visibilidad "
                        "para visualizar la comparativa."
                    )
                else:
                    dict_subs_filtrado = {}
                    for sub in subs_visibles:
                        df_filt = charts.filtrar_por_rango_fechas(
                            dict_subs[sub], fecha_inicio, fecha_fin
                        )
                        if df_filt is not None and not df_filt.empty:
                            dict_subs_filtrado[sub] = df_filt

                    if not dict_subs_filtrado:
                        st.info(
                            "No hay registros disponibles para el rango de fechas seleccionado."
                        )
                    else:
                        fig_comp = charts.crear_grafico_comparativo(dict_subs_filtrado)
                        (
                            resumen_comp,
                            desc_comp,
                            tabla_resumen_comp,
                            tabla_alineada_comp,
                        ) = charts.preparar_datos_accesibles_comparativo(
                            dict_subs_filtrado
                        )
                        if fig_comp and len(fig_comp.data) > 0:
                            charts.render_accessible_chart(
                                fig=fig_comp,
                                title="Comparativa Multisubestaciones",
                                summary=resumen_comp,
                                data_df=tabla_alineada_comp,
                                csv_filename=f"comparativa_multisubestaciones_{fecha_inicio}_{fecha_fin}.csv",
                                key_prefix="vista3_comparativa",
                                long_description=desc_comp,
                                summary_table_df=tabla_resumen_comp,
                                summary_table_title="Resumen comparativo por subestación",
                                expander_label="📋 Resumen comparativo y tabla temporal alineada",
                                lazy_csv=True,
                            )
                        else:
                            st.info(
                                "No hay registros disponibles para el rango de fechas seleccionado."
                            )
        else:
            st.info(
                "Por favor selecciona al menos una subestación para generar la comparativa."
            )


# --- 3. PUNTO DE ENTRADA ---
if __name__ == "__main__":
    main()
