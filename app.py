from datetime import datetime
import streamlit as st
import pandas as pd
from src.etl import job_manager, loader
from src.logic import metrics
from src.ui import a11y, cards, charts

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

            # Preparar rango temporal disponible para controles de teclado
            timestamps_carga = pd.to_datetime(df_carga["Timestamp"], errors="coerce").dropna()
            min_fecha_v2 = timestamps_carga.min().date()
            max_fecha_v2 = timestamps_carga.max().date()
            tiene_clima = df_clima is not None and not df_clima.empty
            tiene_capacidad = capacidad_mva is not None and capacidad_mva > 0

            # Pestañas de Análisis
            tab_grafico, tab_datos, tab_detalles = st.tabs(
                [
                    "📈 Curva de Carga y Clima",
                    "📊 Registro de Datos",
                    "ℹ️ Información Técnica",
                ]
            )

            with tab_grafico:
                st.markdown("**Controles de teclado (rango de fechas y series visibles):**")
                col_f1, col_f2 = st.columns(2)
                with col_f1:
                    fecha_inicio_v2 = st.date_input(
                        "Fecha de inicio",
                        value=min_fecha_v2,
                        min_value=min_fecha_v2,
                        max_value=max_fecha_v2,
                        key=f"v2_fecha_inicio_{seleccion}",
                    )
                with col_f2:
                    fecha_fin_v2 = st.date_input(
                        "Fecha de fin",
                        value=max_fecha_v2,
                        min_value=min_fecha_v2,
                        max_value=max_fecha_v2,
                        key=f"v2_fecha_fin_{seleccion}",
                    )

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

                if fecha_inicio_v2 > fecha_fin_v2:
                    st.warning(
                        "La fecha de inicio no puede ser posterior a la fecha de fin. "
                        "Ajusta el rango de fechas para visualizar la curva."
                    )
                    df_carga_filtrada = df_carga.iloc[0:0].copy()
                    df_clima_filtrada = df_clima.iloc[0:0].copy() if tiene_clima else None
                else:
                    df_carga_filtrada = charts.filtrar_dataframe_por_fechas(
                        df_carga, fecha_inicio_v2, fecha_fin_v2
                    )
                    df_clima_filtrada = (
                        charts.filtrar_dataframe_por_fechas(
                            df_clima, fecha_inicio_v2, fecha_fin_v2
                        )
                        if tiene_clima
                        else None
                    )

                df_combinado_v2 = charts.combinar_carga_clima_capacidad(
                    df_carga_filtrada, df_clima_filtrada, capacidad_mva
                )

                if fecha_inicio_v2 <= fecha_fin_v2:
                    if not (mostrar_demanda or mostrar_temperatura or mostrar_capacidad):
                        st.warning(
                            "Activa al menos una serie (Demanda, Temperatura o Capacidad Nominal) "
                            "para visualizar el gráfico."
                        )
                    else:
                        fig_doble = charts.crear_grafico_doble_eje(
                            df_carga_filtrada,
                            df_clima_filtrada,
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
                            csv_filename=f"{seleccion}_carga_clima_capacidad.csv",
                            key_prefix=f"vista2_doble_{seleccion}",
                            long_description=desc_doble,
                            expander_label="📋 Tabla accesible de carga, temperatura y capacidad nominal",
                        )

            with tab_datos:
                st.subheader("Explorador de Registros (Resolución 3 minutos)")
                st.caption(
                    f"Mostrando registros combinados de carga (MW), temperatura (°C) y capacidad nominal (MVA) "
                    f"del {fecha_inicio_v2} al {fecha_fin_v2}."
                )
                col_search, col_export = st.columns([3, 1])
                with col_export:
                    csv_data = df_combinado_v2.to_csv(index=False, encoding="utf-8-sig")
                    st.download_button(
                        label="📥 Descargar CSV",
                        data=csv_data,
                        file_name=f"{seleccion}_carga_clima_3min.csv",
                        mime="text/csv",
                        use_container_width=True,
                        key=f"vista2_tab_datos_csv_{seleccion}",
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
                min_fecha_v3 = min(fechas_disponibles)
                max_fecha_v3 = max(fechas_disponibles)

                st.markdown("**Controles de teclado (rango de fechas y visibilidad de series):**")
                col_c1, col_c2 = st.columns(2)
                with col_c1:
                    fecha_inicio_v3 = st.date_input(
                        "Fecha de inicio (comparativa)",
                        value=min_fecha_v3,
                        min_value=min_fecha_v3,
                        max_value=max_fecha_v3,
                        key="v3_fecha_inicio",
                    )
                with col_c2:
                    fecha_fin_v3 = st.date_input(
                        "Fecha de fin (comparativa)",
                        value=max_fecha_v3,
                        min_value=min_fecha_v3,
                        max_value=max_fecha_v3,
                        key="v3_fecha_fin",
                    )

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

                if fecha_inicio_v3 > fecha_fin_v3:
                    st.warning(
                        "La fecha de inicio no puede ser posterior a la fecha de fin. "
                        "Ajusta el rango de fechas para generar la comparativa."
                    )
                elif not subs_visibles:
                    st.warning(
                        "Activa al menos una subestación en las casillas de visibilidad "
                        "para visualizar la comparativa."
                    )
                else:
                    dict_subs_filtrado = {}
                    for sub in subs_visibles:
                        df_filt = charts.filtrar_dataframe_por_fechas(
                            dict_subs[sub], fecha_inicio_v3, fecha_fin_v3
                        )
                        if df_filt is not None and not df_filt.empty:
                            dict_subs_filtrado[sub] = df_filt

                    if not dict_subs_filtrado:
                        st.warning(
                            "No hay datos disponibles en el rango de fechas seleccionado."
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
                        if fig_comp:
                            charts.render_accessible_chart(
                                fig=fig_comp,
                                title="Comparativa Multisubestaciones",
                                summary=resumen_comp,
                                data_df=tabla_alineada_comp,
                                csv_filename="comparativa_multisubestaciones.csv",
                                key_prefix="vista3_comparativa",
                                long_description=desc_comp,
                                summary_table_df=tabla_resumen_comp,
                                summary_table_title="Resumen comparativo por subestación",
                                expander_label="📋 Resumen comparativo y tabla temporal alineada",
                            )
        else:
            st.info(
                "Por favor selecciona al menos una subestación para generar la comparativa."
            )


# --- 3. PUNTO DE ENTRADA ---
if __name__ == "__main__":
    main()
