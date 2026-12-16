from datetime import timedelta
import io
import pandas as pd
import streamlit as st
from src.etl import loader
from src.logic import metrics
from src.ui import cards, charts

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

# --- 1. CONFIGURACIÓN BÁSICA DE PÁGINA ---
st.set_page_config(
    page_title="CNDC - Monitoreo de Demanda Eléctrica",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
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

    # Botón para Re-scraping / Actualizar datos
    if st.sidebar.button(
        "🔄 Actualizar Datos CNDC",
        help="Descarga e integra los datos más recientes del CNDC y clima",
        use_container_width=True,
    ):
        with st.spinner("Actualizando datos del CNDC y clima..."):
            try:
                import actualizar_datos

                actualizar_datos.main()
                st.cache_data.clear()
                st.sidebar.success("¡Datos actualizados con éxito!")
                st.rerun()
            except Exception as e:
                st.sidebar.error(f"Error al actualizar: {e}")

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

            # Selector de Ventana de Fechas (por defecto últimos 30 días)
            min_ts = df_carga["Timestamp"].min()
            max_ts = df_carga["Timestamp"].max()
            fecha_inicio, fecha_fin, _ = renderizar_selector_rango_fechas(
                min_ts, max_ts, key_prefix="vista2"
            )

            df_carga_ventana = charts.filtrar_por_rango_fechas(
                df_carga, fecha_inicio, fecha_fin
            )
            df_clima_ventana = charts.filtrar_por_rango_fechas(
                df_clima, fecha_inicio, fecha_fin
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
                if df_carga_ventana is not None and not df_carga_ventana.empty:
                    fig_doble = charts.crear_grafico_doble_eje(
                        df_carga_ventana, df_clima_ventana, seleccion, capacidad_mva
                    )
                    st.plotly_chart(fig_doble, use_container_width=True)
                else:
                    st.info(
                        "No hay registros disponibles para el rango de fechas seleccionado."
                    )

            with tab_datos:
                st.subheader("Explorador de Registros (Resolución 3 minutos)")
                col_info, col_export = st.columns([3, 1])
                with col_info:
                    st.caption(
                        f"Mostrando {len(df_carga_ventana):,} registros en la ventana activa "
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
                    df_carga_ventana,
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

            dfs_validos = [
                df for df in dict_subs.values() if df is not None and not df.empty
            ]
            if dfs_validos:
                min_ts = min(df["Timestamp"].min() for df in dfs_validos)
                max_ts = max(df["Timestamp"].max() for df in dfs_validos)
                fecha_inicio, fecha_fin, _ = renderizar_selector_rango_fechas(
                    min_ts, max_ts, key_prefix="vista3"
                )
                dict_subs_ventana = {
                    sub: charts.filtrar_por_rango_fechas(df, fecha_inicio, fecha_fin)
                    for sub, df in dict_subs.items()
                }
                fig_comp = charts.crear_grafico_comparativo(dict_subs_ventana)
                if fig_comp and len(fig_comp.data) > 0:
                    st.plotly_chart(fig_comp, use_container_width=True)
                else:
                    st.info(
                        "No hay registros disponibles para el rango de fechas seleccionado."
                    )
            else:
                st.info(
                    "No se encontraron datos cargados para las subestaciones seleccionadas."
                )
        else:
            st.info(
                "Por favor selecciona al menos una subestación para generar la comparativa."
            )


# --- 3. PUNTO DE ENTRADA ---
if __name__ == "__main__":
    main()
