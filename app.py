from datetime import datetime
import streamlit as st
import pandas as pd
from src.etl import job_manager, loader
from src.logic import metrics
from src.ui import cards, charts

# --- 1. CONFIGURACIÓN BÁSICA DE PÁGINA ---
st.set_page_config(
    page_title="CNDC - Monitoreo de Demanda Eléctrica",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)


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


def _renderizar_panel_actualizacion_sidebar() -> None:
    status = job_manager.get_job_status()
    _sincronizar_caches_tras_actualizacion(status)
    is_running = bool(status.get("is_running"))

    if st.sidebar.button(
        "🔄 Actualizar Datos CNDC",
        help="Descarga e integra los datos más recientes del CNDC y clima en segundo plano",
        use_container_width=True,
        disabled=is_running,
    ):
        started, status = job_manager.start_background_update()
        if started:
            st.rerun()
        else:
            st.sidebar.warning("Ya existe una actualización en curso.")

    if status.get("is_running"):
        if hasattr(st, "fragment"):

            @st.fragment(run_every="2s")
            def _monitor_progreso_activo():
                live_status = job_manager.get_job_status()
                if not live_status.get("is_running"):
                    _sincronizar_caches_tras_actualizacion(live_status)
                    st.rerun()
                _renderizar_progreso_etapas(live_status)

            with st.sidebar:
                _monitor_progreso_activo()
        else:
            with st.sidebar:
                _renderizar_progreso_etapas(status)
                if st.button("🔎 Comprobar estado", use_container_width=True):
                    st.rerun()
    elif status.get("state") == "completed":
        st.sidebar.success("✅ Última actualización completada")
    elif status.get("state") == "failed":
        error_msg = status.get("error") or "Error desconocido durante la actualización."
        st.sidebar.error(f"❌ Error en actualización: {error_msg}")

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

    # Panel no bloqueante para actualización en segundo plano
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
                if fig_mapa:
                    st.plotly_chart(fig_mapa, use_container_width=True)

            with col_top:
                fig_top = charts.crear_grafico_top_subestaciones(df_resumen, top_n=10)
                if fig_top:
                    st.plotly_chart(fig_top, use_container_width=True)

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

            # Pestañas de Análisis
            tab_grafico, tab_datos, tab_detalles = st.tabs(
                [
                    "📈 Curva de Carga y Clima",
                    "📊 Registro de Datos",
                    "ℹ️ Información Técnica",
                ]
            )

            with tab_grafico:
                fig_doble = charts.crear_grafico_doble_eje(
                    df_carga, df_clima, seleccion, capacidad_mva
                )
                st.plotly_chart(fig_doble, use_container_width=True)

            with tab_datos:
                st.subheader("Explorador de Registros (Resolución 3 minutos)")
                col_search, col_export = st.columns([3, 1])
                with col_export:
                    csv_data = df_carga.to_csv(index=False, encoding="utf-8-sig")
                    st.download_button(
                        label="📥 Descargar CSV",
                        data=csv_data,
                        file_name=f"{seleccion}_carga_3min.csv",
                        mime="text/csv",
                        use_container_width=True,
                    )

                st.dataframe(
                    df_carga,
                    column_config={
                        "Timestamp": st.column_config.DatetimeColumn(
                            "Fecha/Hora", format="DD MMM YYYY, HH:mm"
                        ),
                        "MW": st.column_config.NumberColumn(
                            "Potencia (MW)", format="%.2f MW"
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
            for sub in subs_seleccionadas:
                dict_subs[sub] = loader.cargar_datos_subestacion(sub)

            fig_comp = charts.crear_grafico_comparativo(dict_subs)
            if fig_comp:
                st.plotly_chart(fig_comp, use_container_width=True)
        else:
            st.info(
                "Por favor selecciona al menos una subestación para generar la comparativa."
            )


# --- 3. PUNTO DE ENTRADA ---
if __name__ == "__main__":
    main()
