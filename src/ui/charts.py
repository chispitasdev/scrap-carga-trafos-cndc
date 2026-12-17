import html
import math
from datetime import date, datetime

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as gg
from plotly.subplots import make_subplots
import streamlit as st

from src.ui.a11y import ensure_spanish_plotly_locale
from src.ui.theme import (
    COLOR_CAPACIDAD,
    COLOR_DEMANDA,
    COLOR_TEMPERATURA,
    GRID_COLOR,
    PLOT_BG_RGBA,
    QUALITATIVE_PALETTE,
    SEQUENTIAL_BAR_SCALE,
    TEXT_LEGEND,
    TEXT_PRIMARY,
    TEXT_WHITE,
)

DEFAULT_MAX_POINTS = 4000

DEFAULT_PLOTLY_CONFIG: dict[str, object] = {
    "locale": "es",
    "displaylogo": False,
}


def render_plotly_chart(
    fig,
    *,
    use_container_width: bool = True,
    config: dict | None = None,
    **kwargs,
):
    """Render a Plotly figure in Streamlit with bundled Spanish locale configuration."""
    if fig is None:
        return None

    ensure_spanish_plotly_locale()
    merged_config = {**DEFAULT_PLOTLY_CONFIG, **(config or {})}
    return st.plotly_chart(
        fig,
        use_container_width=use_container_width,
        config=merged_config,
        **kwargs,
    )


def _formatear_fecha_hora(valor):
    """Formatea un timestamp o fecha a cadena legible en español/ISO corto."""
    if valor is None or pd.isna(valor):
        return "N/D"
    if isinstance(valor, (pd.Timestamp, datetime)):
        return valor.strftime("%Y-%m-%d %H:%M")
    if isinstance(valor, date):
        return valor.strftime("%Y-%m-%d")
    return str(valor)


def _formatear_celda_markdown(valor, nombre_columna=""):
    """Formatea un valor individual para una celda de tabla Markdown."""
    if valor is None or pd.isna(valor):
        return "N/D"
    if isinstance(valor, (pd.Timestamp, datetime)):
        return valor.strftime("%Y-%m-%d %H:%M")
    if isinstance(valor, date):
        return valor.strftime("%Y-%m-%d")
    if isinstance(valor, bool):
        return "Sí" if valor else "No"
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, float):
        col_lower = str(nombre_columna).lower()
        if "latitud" in col_lower or "longitud" in col_lower:
            return f"{valor:.4f}"
        if "temperatura" in col_lower or "°c" in col_lower:
            return f"{valor:.1f}"
        return f"{valor:.2f}"
    texto = str(valor).replace("|", "\\|").replace("\n", " ").strip()
    return texto if texto else "N/D"


def _formatear_dataframe_tabla(df):
    """Prepara una copia del DataFrame con valores formateados en español para tabla semántica."""
    if df is None or df.empty:
        return pd.DataFrame()

    df_fmt = pd.DataFrame(index=df.index)
    for col in df.columns:
        df_fmt[col] = [
            _formatear_celda_markdown(val, col).replace("\\|", "|") for val in df[col]
        ]
    return df_fmt


def _render_semantic_table(df):
    """
    Renderiza una tabla HTML semántica accesible (<table>/<thead>/<tbody>) sin desbordamiento horizontal.
    Usa st.table(..., hide_index=True) cuando está disponible y cae a tabla Markdown en versiones antiguas.
    """
    if df is None or df.empty:
        st.info("No hay registros disponibles para los filtros seleccionados.")
        return

    df_fmt = _formatear_dataframe_tabla(df)
    try:
        st.table(df_fmt, hide_index=True)
    except TypeError:
        st.markdown(dataframe_to_markdown_table(df))


def dataframe_to_markdown_table(df, max_rows=None):
    """
    Convierte un DataFrame a una tabla Markdown semántica sin dependencias externas.
    Streamlit renderiza estas tablas como elementos HTML <table>/<thead>/<tbody> accesibles.
    """
    if df is None or df.empty:
        return "_No hay datos disponibles._"

    df_vista = df.head(max_rows) if max_rows is not None else df
    columnas = [str(c) for c in df_vista.columns]
    encabezado = "| " + " | ".join(c.replace("|", "\\|") for c in columnas) + " |"
    separador = "| " + " | ".join("---" for _ in columnas) + " |"

    filas = []
    for _, fila in df_vista.iterrows():
        celdas = [
            _formatear_celda_markdown(fila[col], col) for col in df_vista.columns
        ]
        filas.append("| " + " | ".join(celdas) + " |")

    return "\n".join([encabezado, separador] + filas)


def filtrar_dataframe_por_fechas(df, fecha_inicio, fecha_fin, col_timestamp="Timestamp"):
    """Filtra un DataFrame por rango inclusivo de fechas usando la columna de marca temporal."""
    if df is None or df.empty or col_timestamp not in df.columns:
        return df

    df_copia = df.copy()
    timestamps = pd.to_datetime(df_copia[col_timestamp], errors="coerce")
    fechas = timestamps.dt.date

    inicio = fecha_inicio.date() if isinstance(fecha_inicio, datetime) else fecha_inicio
    fin = fecha_fin.date() if isinstance(fecha_fin, datetime) else fecha_fin

    mascara = (fechas >= inicio) & (fechas <= fin)
    return df_copia.loc[mascara].copy()


def combinar_carga_clima_capacidad(df_carga, df_clima=None, capacidad_mva=None):
    """
    Combina datos de carga eléctrica (MW), temperatura ambiental (°C) alineada por Timestamp
    y capacidad nominal instalada (MVA) en un solo DataFrame tabular.
    """
    if df_carga is None or df_carga.empty:
        return pd.DataFrame(
            columns=["Timestamp", "MW", "Temperatura_C", "Capacidad_Nominal_MVA"]
        )

    df_base = df_carga.copy()
    df_base["Timestamp"] = pd.to_datetime(df_base["Timestamp"], errors="coerce")
    df_base = df_base.sort_values("Timestamp").reset_index(drop=True)

    if (
        df_clima is not None
        and not df_clima.empty
        and "Timestamp" in df_clima.columns
        and "Temperatura_C" in df_clima.columns
    ):
        clima_limpio = df_clima[["Timestamp", "Temperatura_C"]].copy()
        clima_limpio["Timestamp"] = pd.to_datetime(
            clima_limpio["Timestamp"], errors="coerce"
        )
        clima_limpio = (
            clima_limpio.dropna(subset=["Timestamp"])
            .drop_duplicates(subset=["Timestamp"], keep="last")
            .sort_values("Timestamp")
        )
        df_combinado = pd.merge(df_base, clima_limpio, on="Timestamp", how="left")
    else:
        df_combinado = df_base
        df_combinado["Temperatura_C"] = pd.NA

    if capacidad_mva is not None and capacidad_mva > 0:
        df_combinado["Capacidad_Nominal_MVA"] = float(capacidad_mva)
    else:
        df_combinado["Capacidad_Nominal_MVA"] = pd.NA

    columnas_principales = [
        "Timestamp",
        "MW",
        "Temperatura_C",
        "Capacidad_Nominal_MVA",
    ]
    columnas_extra = [
        c for c in df_combinado.columns if c not in columnas_principales
    ]
    return df_combinado[columnas_principales + columnas_extra]


def construir_tabla_comparativa_resumen(dict_subestaciones):
    """
    Genera una tabla resumen comparativa con métricas clave por cada subestación seleccionada.
    """
    filas = []
    for nombre, df in (dict_subestaciones or {}).items():
        if df is None or df.empty or "MW" not in df.columns:
            continue
        serie_mw = pd.to_numeric(df["MW"], errors="coerce").dropna()
        if serie_mw.empty:
            continue
        idx_max = serie_mw.idxmax()
        ts_pico = (
            _formatear_fecha_hora(df.loc[idx_max, "Timestamp"])
            if "Timestamp" in df.columns
            else "N/D"
        )
        filas.append(
            {
                "Subestación": nombre,
                "Registros": int(len(serie_mw)),
                "Mínimo (MW)": round(float(serie_mw.min()), 2),
                "Promedio (MW)": round(float(serie_mw.mean()), 2),
                "Máximo (MW)": round(float(serie_mw.max()), 2),
                "Fecha/Hora Pico": ts_pico,
                "Última Carga (MW)": round(float(serie_mw.iloc[-1]), 2),
            }
        )

    if not filas:
        return pd.DataFrame(
            columns=[
                "Subestación",
                "Registros",
                "Mínimo (MW)",
                "Promedio (MW)",
                "Máximo (MW)",
                "Fecha/Hora Pico",
                "Última Carga (MW)",
            ]
        )

    return (
        pd.DataFrame(filas)
        .sort_values("Máximo (MW)", ascending=False)
        .reset_index(drop=True)
    )


def construir_tabla_comparativa_alineada(dict_subestaciones):
    """
    Alinea temporalmente por Timestamp las curvas de demanda (MW) de múltiples subestaciones.
    """
    df_alineado = None
    for nombre, df in (dict_subestaciones or {}).items():
        if df is None or df.empty or "Timestamp" not in df.columns or "MW" not in df.columns:
            continue
        df_sub = df[["Timestamp", "MW"]].copy()
        df_sub["Timestamp"] = pd.to_datetime(df_sub["Timestamp"], errors="coerce")
        df_sub = (
            df_sub.dropna(subset=["Timestamp"])
            .drop_duplicates(subset=["Timestamp"], keep="last")
            .rename(columns={"MW": f"{nombre} (MW)"})
        )
        if df_alineado is None:
            df_alineado = df_sub
        else:
            df_alineado = pd.merge(df_alineado, df_sub, on="Timestamp", how="outer")

    if df_alineado is None or df_alineado.empty:
        return pd.DataFrame(columns=["Timestamp"])

    return df_alineado.sort_values("Timestamp").reset_index(drop=True)


def preparar_datos_accesibles_mapa(df_resumen):
    """
    Construye el resumen conciso, la descripción larga y la tabla tabular accesible
    para el mapa geográfico de subestaciones del SIN.
    """
    if df_resumen is None or df_resumen.empty:
        return (
            "No hay subestaciones con coordenadas disponibles para mostrar en el mapa.",
            "No se encontraron registros georreferenciados en el resumen del sistema.",
            pd.DataFrame(
                columns=[
                    "Subestación",
                    "Latitud",
                    "Longitud",
                    "Última Carga (MW)",
                    "Pico Histórico (MW)",
                ]
            ),
        )

    df_mapa = df_resumen.dropna(subset=["Latitud", "Longitud"]).copy()
    if df_mapa.empty:
        return (
            "No hay subestaciones con coordenadas geográficas válidas para mostrar en el mapa.",
            "Ninguna subestación del resumen cuenta con valores de Latitud y Longitud.",
            pd.DataFrame(
                columns=[
                    "Subestación",
                    "Latitud",
                    "Longitud",
                    "Última Carga (MW)",
                    "Pico Histórico (MW)",
                ]
            ),
        )

    df_mapa = df_mapa.sort_values("Pico_Historico_MW", ascending=False).reset_index(
        drop=True
    )
    total_mapeadas = len(df_mapa)
    total_sistema = len(df_resumen)
    min_ultimo = float(df_mapa["Ultimo_MW"].min())
    max_ultimo = float(df_mapa["Ultimo_MW"].max())
    sub_pico = df_mapa.iloc[0]["Subestacion"]
    pico_max = float(df_mapa.iloc[0]["Pico_Historico_MW"])
    pico_min = float(df_mapa["Pico_Historico_MW"].min())
    sub_min_pico = df_mapa.iloc[-1]["Subestacion"]
    lat_min, lat_max = float(df_mapa["Latitud"].min()), float(df_mapa["Latitud"].max())
    lon_min, lon_max = float(df_mapa["Longitud"].min()), float(df_mapa["Longitud"].max())

    resumen = (
        f"Se muestran {total_mapeadas} subestaciones georreferenciadas "
        f"(de {total_sistema} en total). "
        f"La última carga registrada varía entre {min_ultimo:.2f} MW y {max_ultimo:.2f} MW. "
        f"El mayor pico histórico corresponde a {sub_pico} con {pico_max:.2f} MW, "
        f"y el menor pico histórico corresponde a {sub_min_pico} con {pico_min:.2f} MW."
    )

    descripcion_larga = (
        f"Mapa de dispersión geográfica del Sistema Interconectado Nacional (SIN) de Bolivia "
        f"que cubre latitudes entre {lat_min:.4f} y {lat_max:.4f} y longitudes entre "
        f"{lon_min:.4f} y {lon_max:.4f}. El tamaño de cada marcador representa el pico histórico (MW) "
        f"y el color representa la última carga registrada (MW). "
        f"La tabla inferior presenta los valores exactos y coordenadas de las {total_mapeadas} subestaciones."
    )

    cols_origen = ["Subestacion", "Latitud", "Longitud", "Ultimo_MW", "Pico_Historico_MW"]
    renombres = {
        "Subestacion": "Subestación",
        "Latitud": "Latitud",
        "Longitud": "Longitud",
        "Ultimo_MW": "Última Carga (MW)",
        "Pico_Historico_MW": "Pico Histórico (MW)",
    }

    tabla = df_mapa[cols_origen].rename(columns=renombres)
    return resumen, descripcion_larga, tabla


def preparar_datos_accesibles_top(df_resumen, top_n=10):
    """
    Construye el resumen conciso, la descripción larga y la tabla clasificada
    para el gráfico de Top N subestaciones con mayor pico histórico.
    """
    if df_resumen is None or df_resumen.empty:
        return (
            "No hay datos disponibles para generar el ranking de subestaciones.",
            "El resumen del sistema está vacío.",
            pd.DataFrame(
                columns=[
                    "Posición",
                    "Subestación",
                    "Pico Histórico (MW)",
                    "Última Carga (MW)",
                ]
            ),
        )

    df_top = (
        df_resumen.sort_values("Pico_Historico_MW", ascending=False)
        .head(top_n)
        .reset_index(drop=True)
    )
    cantidad = len(df_top)
    lider = df_top.iloc[0]
    ultimo = df_top.iloc[-1]

    resumen = (
        f"Ranking de las {cantidad} subestaciones con mayor pico histórico "
        f"(de {len(df_resumen)} analizadas). "
        f"El primer lugar lo ocupa {lider['Subestacion']} con {float(lider['Pico_Historico_MW']):.2f} MW, "
        f"y el puesto {cantidad} corresponde a {ultimo['Subestacion']} con "
        f"{float(ultimo['Pico_Historico_MW']):.2f} MW."
    )

    descripcion_larga = (
        f"Gráfico de barras horizontales ordenado por pico máximo histórico de demanda en megavatios (MW) "
        f"para las {cantidad} principales subestaciones del SIN. "
        f"La tabla clasificada inferior lista cada posición con su pico histórico y última carga registrada."
    )

    tabla = pd.DataFrame(
        {
            "Posición": range(1, cantidad + 1),
            "Subestación": df_top["Subestacion"],
            "Pico Histórico (MW)": df_top["Pico_Historico_MW"],
            "Última Carga (MW)": df_top["Ultimo_MW"],
        }
    )
    return resumen, descripcion_larga, tabla


def preparar_datos_accesibles_doble_eje(
    df_combinado,
    nombre_subestacion,
    capacidad_mva=None,
    mostrar_demanda=True,
    mostrar_temperatura=True,
    mostrar_capacidad=True,
):
    """
    Construye el resumen conciso, la descripción larga y la tabla accesible
    para la curva de carga y clima de una subestación.
    """
    if df_combinado is None or df_combinado.empty:
        return (
            f"No hay registros disponibles para la subestación {nombre_subestacion} en el rango seleccionado.",
            "Ajusta el rango de fechas para visualizar mediciones de carga eléctrica y temperatura.",
            pd.DataFrame(
                columns=[
                    "Fecha/Hora",
                    "Demanda (MW)",
                    "Temperatura (°C)",
                    "Capacidad Nominal (MVA)",
                ]
            ),
        )

    total_registros = len(df_combinado)
    ts_inicio = _formatear_fecha_hora(df_combinado["Timestamp"].min())
    ts_fin = _formatear_fecha_hora(df_combinado["Timestamp"].max())

    partes_resumen = [
        f"Subestación {nombre_subestacion}: {total_registros} registros entre {ts_inicio} y {ts_fin}."
    ]

    serie_mw = pd.to_numeric(df_combinado["MW"], errors="coerce").dropna()
    if not serie_mw.empty:
        min_mw = float(serie_mw.min())
        max_mw = float(serie_mw.max())
        idx_max = serie_mw.idxmax()
        ts_pico = _formatear_fecha_hora(df_combinado.loc[idx_max, "Timestamp"])
        partes_resumen.append(
            f"Demanda eléctrica entre {min_mw:.2f} MW y {max_mw:.2f} MW (pico el {ts_pico})."
        )
    else:
        max_mw = None

    serie_temp = (
        pd.to_numeric(df_combinado["Temperatura_C"], errors="coerce").dropna()
        if "Temperatura_C" in df_combinado.columns
        else pd.Series(dtype=float)
    )
    if not serie_temp.empty:
        partes_resumen.append(
            f"Temperatura ambiental entre {float(serie_temp.min()):.1f} °C y {float(serie_temp.max()):.1f} °C."
        )
    else:
        partes_resumen.append("Sin registros de temperatura ambiental en este periodo.")

    if capacidad_mva is not None and capacidad_mva > 0:
        if max_mw is not None:
            pct_pico = (max_mw / float(capacidad_mva)) * 100.0
            estado_cap = (
                "supera la capacidad nominal"
                if max_mw > float(capacidad_mva)
                else "dentro de la capacidad nominal"
            )
            partes_resumen.append(
                f"Capacidad nominal: {float(capacidad_mva):.2f} MVA "
                f"(pico al {pct_pico:.1f}%, {estado_cap})."
            )
        else:
            partes_resumen.append(
                f"Capacidad nominal instalada: {float(capacidad_mva):.2f} MVA."
            )
    else:
        partes_resumen.append("Sin metadatos de capacidad nominal (MVA).")

    series_activas = []
    if mostrar_demanda:
        series_activas.append("Demanda Eléctrica (MW)")
    if mostrar_temperatura and not serie_temp.empty:
        series_activas.append("Temperatura (°C)")
    if mostrar_capacidad and capacidad_mva is not None and capacidad_mva > 0:
        series_activas.append("Capacidad Nominal (MVA)")

    series_texto = ", ".join(series_activas) if series_activas else "Ninguna serie seleccionada"
    descripcion_larga = (
        f"Gráfico de doble eje temporal para la subestación {nombre_subestacion} con {total_registros} "
        f"mediciones de 3 minutos ({ts_inicio} a {ts_fin}). Series visibles en el gráfico: {series_texto}. "
        f"La tabla inferior muestra la potencia activa (MW), la temperatura ambiental (°C) alineada por "
        f"marca temporal y la capacidad nominal instalada (MVA)."
    )

    tabla = pd.DataFrame(
        {
            "Fecha/Hora": df_combinado["Timestamp"],
            "Demanda (MW)": df_combinado["MW"],
            "Temperatura (°C)": df_combinado["Temperatura_C"],
            "Capacidad Nominal (MVA)": df_combinado["Capacidad_Nominal_MVA"],
        }
    )

    return " ".join(partes_resumen), descripcion_larga, tabla


def preparar_datos_accesibles_comparativo(dict_subestaciones):
    """
    Construye el resumen conciso, la descripción larga, la tabla resumen comparativa
    y la tabla temporal alineada para la Vista 3 multisubestación.
    """
    df_resumen_comp = construir_tabla_comparativa_resumen(dict_subestaciones)
    df_alineado = construir_tabla_comparativa_alineada(dict_subestaciones)

    if df_resumen_comp.empty or df_alineado.empty:
        return (
            "No hay registros disponibles para las subestaciones y filtros seleccionados.",
            "Selecciona al menos una subestación con datos en el rango de fechas activo.",
            df_resumen_comp,
            df_alineado,
        )

    cantidad_subs = len(df_resumen_comp)
    total_marcas = len(df_alineado)
    ts_inicio = _formatear_fecha_hora(df_alineado["Timestamp"].min())
    ts_fin = _formatear_fecha_hora(df_alineado["Timestamp"].max())

    lider = df_resumen_comp.iloc[0]
    min_global = float(df_resumen_comp["Mínimo (MW)"].min())
    max_global = float(lider["Máximo (MW)"])

    resumen = (
        f"Comparativa de {cantidad_subs} subestaciones con {total_marcas} marcas temporales alineadas "
        f"entre {ts_inicio} y {ts_fin}. "
        f"La demanda oscila entre un mínimo global de {min_global:.2f} MW y un pico máximo de "
        f"{max_global:.2f} MW registrado en {lider['Subestación']} el {lider['Fecha/Hora Pico']}."
    )

    descripcion_larga = (
        f"Curvas de potencia activa (MW) superpuestas para {cantidad_subs} subestaciones del SIN "
        f"en el periodo {ts_inicio} a {ts_fin}. Se incluye primero una tabla resumen comparativa "
        f"(mínimo, promedio, máximo, fecha/hora pico y última carga) seguida de los registros "
        f"alineados temporalmente por marca de tiempo."
    )

    df_alineado_presentacion = df_alineado.rename(columns={"Timestamp": "Fecha/Hora"})
    return resumen, descripcion_larga, df_resumen_comp, df_alineado_presentacion


def render_accessible_chart(
    fig,
    title,
    summary,
    data_df,
    csv_filename,
    key_prefix,
    long_description=None,
    summary_table_df=None,
    summary_table_title=None,
    expander_label=None,
    compact_table=False,
    page_size=50,
    use_container_width=True,
    lazy_csv=False,
    config=None,
):
    """
    Wrapper compartido y accesible para gráficos Plotly en Streamlit.
    Cumple con WCAG 2.2 SC 1.1.1 (G94, G95, G92) y apoya SC 2.1.1 (G202):
    - Resumen conciso en español antes del gráfico.
    - Gráfico interactivo Plotly con localización en español.
    - Expander operable por teclado con descripción larga y tabla HTML semántica (Markdown).
    - Botón de descarga CSV completo accesible por teclado.
    """
    st.markdown(f"**Resumen accesible — {title}:** {summary}")

    if fig is not None:
        render_plotly_chart(
            fig,
            use_container_width=use_container_width,
            config=config,
            key=f"{key_prefix}_plotly",
        )

    etiqueta_expander = (
        expander_label
        or f"📊 Ver tabla de datos accesibles y descripción detallada — {title}"
    )
    with st.expander(etiqueta_expander, expanded=False):
        if long_description:
            st.markdown(long_description)

        if summary_table_df is not None and not summary_table_df.empty:
            if summary_table_title:
                st.markdown(f"**{summary_table_title}**")
            _render_semantic_table(summary_table_df)

        if data_df is None or data_df.empty:
            st.info("No hay registros disponibles para los filtros seleccionados.")
        else:
            total_filas = len(data_df)
            if compact_table or total_filas <= page_size:
                if summary_table_df is not None and not summary_table_df.empty:
                    st.markdown("**Registros detallados:**")
                _render_semantic_table(data_df)
            else:
                total_paginas = math.ceil(total_filas / page_size)
                if summary_table_df is not None and not summary_table_df.empty:
                    st.markdown("**Registros detallados (paginados):**")
                pagina = st.number_input(
                    f"Página de la tabla ({title})",
                    min_value=1,
                    max_value=total_paginas,
                    value=1,
                    step=1,
                    key=f"{key_prefix}_page",
                    help="Usa las teclas de flecha o escribe un número para navegar la tabla con el teclado.",
                )
                inicio = (int(pagina) - 1) * page_size
                fin = min(inicio + page_size, total_filas)
                st.caption(
                    f"Mostrando registros {inicio + 1} a {fin} de {total_filas} "
                    f"(página {int(pagina)} de {total_paginas}). Descarga el CSV para consultar todos los datos."
                )
                _render_semantic_table(data_df.iloc[inicio:fin])

    if data_df is not None and not data_df.empty:
        if lazy_csv:
            csv_state_key = f"{key_prefix}_lazy_csv_bytes"
            csv_sig_key = f"{key_prefix}_lazy_csv_sig"
            first_val = str(data_df.iloc[0, 0]) if len(data_df.columns) > 0 else ""
            last_val = str(data_df.iloc[-1, 0]) if len(data_df.columns) > 0 else ""
            current_sig = (
                csv_filename,
                len(data_df),
                tuple(data_df.columns),
                first_val,
                last_val,
            )

            if st.session_state.get(csv_sig_key) != current_sig:
                st.session_state.pop(csv_state_key, None)
                st.session_state.pop(csv_sig_key, None)

            if st.button(
                f"📦 Preparar datos CSV — {title}",
                key=f"{key_prefix}_prepare_csv",
            ):
                st.session_state[csv_state_key] = data_df.to_csv(
                    index=False, encoding="utf-8-sig"
                )
                st.session_state[csv_sig_key] = current_sig

            if (
                st.session_state.get(csv_sig_key) == current_sig
                and csv_state_key in st.session_state
            ):
                st.download_button(
                    label=f"📥 Descargar datos CSV — {title}",
                    data=st.session_state[csv_state_key],
                    file_name=csv_filename,
                    mime="text/csv",
                    key=f"{key_prefix}_csv",
                )
        else:
            csv_data = data_df.to_csv(index=False, encoding="utf-8-sig")
            st.download_button(
                label=f"📥 Descargar datos CSV — {title}",
                data=csv_data,
                file_name=csv_filename,
                mime="text/csv",
                key=f"{key_prefix}_csv",
            )


def filtrar_por_rango_fechas(df, fecha_inicio=None, fecha_fin=None, col_fecha="Timestamp"):
    """
    Filtra un DataFrame por un rango de fechas inclusivo [fecha_inicio, fecha_fin].
    Si df es None/vacío o no se especifican límites, retorna df sin cambios.
    """
    if df is None or df.empty or col_fecha not in df.columns:
        return df

    if fecha_inicio is None and fecha_fin is None:
        return df

    ts = pd.to_datetime(df[col_fecha])
    tz = ts.dt.tz
    mask = pd.Series(True, index=df.index)

    if fecha_inicio is not None:
        start_ts = pd.Timestamp(fecha_inicio)
        if tz is not None and start_ts.tzinfo is None:
            start_ts = start_ts.tz_localize(tz)
        mask &= ts >= start_ts

    if fecha_fin is not None:
        end_exclusive = pd.Timestamp(fecha_fin) + pd.Timedelta(days=1)
        if tz is not None and end_exclusive.tzinfo is None:
            end_exclusive = end_exclusive.tz_localize(tz)
        mask &= ts < end_exclusive

    return df.loc[mask]


def downsample_min_max(df, x_col, y_col, max_points=DEFAULT_MAX_POINTS):
    """
    Reduce el número de puntos de una serie temporal preservando los valores
    mínimo y máximo de cada bucket cronológico.

    - Si len(df) <= max_points, retorna df sin modificar (resolución exacta).
    - Garantiza que el mínimo y máximo global de y_col permanezcan en el resultado
      y que len(resultado) <= max_points.
    """
    if df is None or df.empty or max_points is None:
        return df

    cap = max(2, int(max_points))
    if len(df) <= cap:
        return df

    if df[x_col].isna().any() or df[y_col].isna().any():
        work_df = df.dropna(subset=[x_col, y_col])
    else:
        work_df = df
    if len(work_df) <= cap:
        return work_df

    if not work_df[x_col].is_monotonic_increasing:
        work_df = work_df.sort_values(x_col, kind="mergesort")

    n = len(work_df)
    num_buckets = max(1, cap // 2)
    bucket_ids = (np.arange(n, dtype=np.int64) * num_buckets) // n

    valores = pd.Series(work_df[y_col].to_numpy())
    grouped = valores.groupby(bucket_ids, sort=False)
    idx_min = grouped.idxmin().to_numpy(dtype=np.int64)
    idx_max = grouped.idxmax().to_numpy(dtype=np.int64)

    selected_positions = np.unique(np.concatenate([idx_min, idx_max]))
    return work_df.iloc[selected_positions]


def crear_grafico_doble_eje(
    df_carga,
    df_clima,
    nombre_subestacion,
    capacidad_mva=None,
    mostrar_demanda=True,
    mostrar_temperatura=True,
    mostrar_capacidad=True,
    max_points=DEFAULT_MAX_POINTS,
):
    """
    Crea un gráfico interactivo con doble eje Y usando trazos WebGL (Scattergl):
    - Eje Principal (Izquierdo): Potencia Activa (MW)
    - Eje Secundario (Derecho): Temperatura Ambiental (°C)
    """
    fig = make_subplots(specs=[[{"secondary_y": True}]])

    # 1. Trazo de Carga Eléctrica (MW)
    if mostrar_demanda and df_carga is not None and not df_carga.empty:
        df_carga_plot = downsample_min_max(
            df_carga, "Timestamp", "MW", max_points=max_points
        )
        fig.add_trace(
            gg.Scattergl(
                x=df_carga_plot["Timestamp"],
                y=df_carga_plot["MW"],
                name="Demanda Eléctrica (MW)",
                mode="lines",
                line=dict(color=COLOR_DEMANDA, width=1.5),
                hovertemplate="%{x|%d %b %Y %H:%m}<br><b>%{y:.2f} MW</b>",
            ),
            secondary_y=False,
        )

    # Línea de Capacidad Nominal si está disponible y habilitada
    if mostrar_capacidad and capacidad_mva and capacidad_mva > 0:
        fig.add_hline(
            y=capacidad_mva,
            line_dash="dash",
            line_color=COLOR_CAPACIDAD,
            annotation_text=f"Capacidad Nominal: {capacidad_mva} MVA",
            annotation_position="top right",
        )

    # 2. Trazo de Temperatura (°C)
    if mostrar_temperatura and df_clima is not None and not df_clima.empty:
        df_clima_plot = downsample_min_max(
            df_clima, "Timestamp", "Temperatura_C", max_points=max_points
        )
        fig.add_trace(
            gg.Scattergl(
                x=df_clima_plot["Timestamp"],
                y=df_clima_plot["Temperatura_C"],
                name="Temperatura (°C)",
                mode="lines",
                line=dict(color=COLOR_TEMPERATURA, width=1.2, dash="dot"),
                opacity=0.8,
                hovertemplate="%{x|%d %b %Y %H:%m}<br><b>%{y:.1f} °C</b>",
            ),
            secondary_y=True,
        )

    # Configuración de Layout Oscuro y Elegante
    fig.update_layout(
        title=dict(
            text=f"⚡ Curva de Carga y Clima — Subestación {nombre_subestacion}",
            font=dict(size=18, color=TEXT_WHITE),
        ),
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor=PLOT_BG_RGBA,
        hovermode="x unified",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(color=TEXT_LEGEND),
        ),
        margin=dict(l=40, r=40, t=60, b=40),
        xaxis=dict(
            showgrid=True,
            gridcolor=GRID_COLOR,
            type="date",
        ),
    )

    fig.update_yaxes(
        title_text="Potencia (MW)",
        title_font=dict(color=COLOR_DEMANDA),
        tickfont=dict(color=COLOR_DEMANDA),
        showgrid=True,
        gridcolor=GRID_COLOR,
        secondary_y=False,
    )

    fig.update_yaxes(
        title_text="Temperatura (°C)",
        title_font=dict(color=COLOR_TEMPERATURA),
        tickfont=dict(color=COLOR_TEMPERATURA),
        showgrid=False,
        secondary_y=True,
    )

    return fig


def crear_mapa_subestaciones(df_resumen):
    """
    Crea un mapa interactivo de dispersión con las subestaciones de Bolivia en Plotly.
    """
    if df_resumen is None or df_resumen.empty:
        return None

    df_mapa = df_resumen.dropna(subset=["Latitud", "Longitud"]).copy()
    if df_mapa.empty:
        return None

    fig = px.scatter_mapbox(
        df_mapa,
        lat="Latitud",
        lon="Longitud",
        size="Pico_Historico_MW",
        color="Ultimo_MW",
        hover_name="Subestacion",
        hover_data={
            "Latitud": False,
            "Longitud": False,
            "Pico_Historico_MW": ":.2f MW",
            "Ultimo_MW": ":.2f MW",
        },
        color_continuous_scale=px.colors.sequential.Tealgrn,
        size_max=22,
        zoom=5,
        center={"lat": -17.0, "lon": -65.0},
        mapbox_style="carto-darkmatter",
        title="<b>🗺️ Ubicación Geográfica de Subestaciones del SIN</b>",
    )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=10, r=10, t=40, b=10),
        coloraxis_colorbar=dict(title="Potencia (MW)"),
        height=500,
    )

    return fig


def crear_grafico_top_subestaciones(df_resumen, top_n=10):
    """
    Crea un gráfico de barras horizontales con el Top N de subestaciones con mayor pico histórico.
    """
    if df_resumen is None or df_resumen.empty:
        return None

    df_top = df_resumen.sort_values("Pico_Historico_MW", ascending=True).tail(top_n)

    fig = px.bar(
        df_top,
        x="Pico_Historico_MW",
        y="Subestacion",
        orientation="h",
        text_auto=".2f",
        title=f"<b>🏆 Top {top_n} Subestaciones con Mayor Demanda Histórica (MW)</b>",
        color="Pico_Historico_MW",
        color_continuous_scale=list(SEQUENTIAL_BAR_SCALE),
    )

    fig.update_traces(
        textposition="outside",
        cliponaxis=False,
        textfont=dict(color=TEXT_PRIMARY),
    )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor=PLOT_BG_RGBA,
        xaxis_title="Pico Máximo (MW)",
        yaxis_title="",
        coloraxis_showscale=False,
        margin=dict(l=20, r=60, t=50, b=20),
        height=450,
    )

    max_val = df_top["Pico_Historico_MW"].max()
    if pd.notna(max_val) and max_val > 0:
        fig.update_xaxes(range=[0, float(max_val) * 1.18])

    return fig


COMPARATIVE_DASH_PATTERNS: tuple[str, ...] = (
    "solid",
    "dash",
    "dot",
    "dashdot",
    "longdash",
    "longdashdot",
)

COMPARATIVE_MARKER_SYMBOLS: tuple[str, ...] = (
    "circle",
    "square",
    "diamond",
    "triangle-up",
    "cross",
    "x",
    "star",
)

# 8-color high-contrast qualitative palette for dark plot backgrounds (all > 6.5:1 on #0E1117).
COMPARATIVE_PALETTE: tuple[str, ...] = (
    *QUALITATIVE_PALETTE,
    "#FECA57",  # 12.42:1
    "#FF9FF3",  # 10.35:1
)


def crear_grafico_comparativo(dict_subestaciones, max_points=DEFAULT_MAX_POINTS):
    """
    Toma un diccionario {nombre_sub: df_carga} y genera una curva comparativa superpuesta
    usando trazos WebGL (Scattergl) con downsampling preservando picos, patrones de línea,
    marcadores dispersos y etiquetas de texto accesibles (WCAG 2.2 SC 1.4.1 / G111 / G14).
    """
    if not dict_subestaciones:
        return None

    fig = gg.Figure()

    colores = COMPARATIVE_PALETTE
    trace_idx = 0

    for nombre, df in dict_subestaciones.items():
        if df is None or df.empty:
            continue

        df_plot = downsample_min_max(df, "Timestamp", "MW", max_points=max_points)
        if df_plot is None or df_plot.empty:
            continue

        color = colores[trace_idx % len(colores)]
        dash = COMPARATIVE_DASH_PATTERNS[trace_idx % len(COMPARATIVE_DASH_PATTERNS)]
        symbol = COMPARATIVE_MARKER_SYMBOLS[trace_idx % len(COMPARATIVE_MARKER_SYMBOLS)]

        n_points = len(df_plot)
        step = max(1, n_points // 25)
        marker_sizes = [6 if i % step == 0 else 0 for i in range(n_points)]
        nombre_seguro = html.escape(str(nombre)).replace("%", "%%")

        fig.add_trace(
            gg.Scattergl(
                x=df_plot["Timestamp"],
                y=df_plot["MW"],
                name=nombre,
                mode="lines+markers",
                line=dict(width=1.5, color=color, dash=dash),
                marker=dict(symbol=symbol, size=marker_sizes, color=color),
                hovertemplate=(
                    f"<b>{nombre_seguro}</b><br>"
                    "%{x|%d %b %Y %H:%M}<br>"
                    "<b>%{y:.2f} MW</b><extra></extra>"
                ),
            )
        )
        trace_idx += 1

    fig.update_layout(
        title="<b>📈 Comparativa Multisubestaciones en Tiempo Real</b>",
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor=PLOT_BG_RGBA,
        hovermode="x unified",
        margin=dict(l=20, r=20, t=50, b=20),
        xaxis=dict(showgrid=True, gridcolor=GRID_COLOR, type="date"),
        yaxis=dict(title="Potencia (MW)", showgrid=True, gridcolor=GRID_COLOR),
        height=450,
    )

    return fig
