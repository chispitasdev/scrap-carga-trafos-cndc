from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st

try:
    import pyarrow.parquet as pq
except ImportError:  # pragma: no cover - fallback when pyarrow is unavailable
    pq = None

from src.config import PROJECT_ROOT, RUTA_DATOS, RUTA_TRANSFORMADORES
from src.etl.paths import resolver_ruta_subestacion, sanitizar_nombre

RUTA_CLIMA = PROJECT_ROOT / "data" / "SE_Clima_3min_parquet"
RUTA_COORDENADAS = PROJECT_ROOT / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"
_OVERVIEW_COLUMNS = ["Timestamp", "MW", "Max_Diario_MW"]


def _resolver_archivo_subestacion(nombre):
    """
    Resuelve de forma segura la ruta del archivo Parquet de carga de una subestación.

    Intenta primero el nombre sanitizado y, si no existe, aplica un fallback seguro
    al nombre original únicamente si permanece como hijo directo dentro de RUTA_DATOS.
    """
    try:
        archivo = resolver_ruta_subestacion(RUTA_DATOS, nombre, "_3min.parquet")
    except ValueError:
        return None

    if archivo.exists():
        return archivo

    base_resolved = Path(RUTA_DATOS).resolve()
    raw_candidate = (base_resolved / f"{str(nombre)}_3min.parquet").resolve()
    if (
        raw_candidate.is_relative_to(base_resolved)
        and raw_candidate.parent == base_resolved
        and raw_candidate.exists()
    ):
        return raw_candidate

    return None


def _leer_resumen_subestacion_fallback(archivo):
    """Lee las 3 columnas mínimas con pandas cuando no hay estadísticas Parquet válidas."""
    df_carga = pd.read_parquet(archivo, columns=_OVERVIEW_COLUMNS)
    if df_carga.empty:
        return None

    ultimo_mw = df_carga.iloc[-1]["MW"]
    max_pico = df_carga["Max_Diario_MW"].max()
    ultimo_ts = pd.Timestamp(df_carga["Timestamp"].max())
    return ultimo_mw, max_pico, ultimo_ts


def _leer_resumen_subestacion(archivo):
    """
    Obtiene (ultimo_mw, max_pico, ultimo_ts) leyendo metadatos de Parquet y solo
    la columna MW del último row group no vacío, con fallback a pd.read_parquet
    de 3 columnas si las estadísticas de PyArrow faltan o son inválidas.
    """
    if pq is None:
        return _leer_resumen_subestacion_fallback(archivo)

    try:
        pf = pq.ParquetFile(archivo)
        metadata = pf.metadata
        if metadata is None or metadata.num_rows == 0 or metadata.num_row_groups == 0:
            return None

        col_names = list(metadata.schema.names)
        if not all(col in col_names for col in _OVERVIEW_COLUMNS):
            return _leer_resumen_subestacion_fallback(archivo)

        max_pico_idx = col_names.index("Max_Diario_MW")
        ts_idx = col_names.index("Timestamp")

        max_pico = None
        ultimo_ts = None
        last_non_empty_rg = None
        stats_valid = True

        for rg_idx in range(metadata.num_row_groups):
            rg = metadata.row_group(rg_idx)
            if rg.num_rows == 0:
                continue

            last_non_empty_rg = rg_idx

            pico_stats = rg.column(max_pico_idx).statistics
            ts_stats = rg.column(ts_idx).statistics

            if (
                pico_stats is None
                or not pico_stats.has_min_max
                or pico_stats.max is None
                or (pico_stats.has_null_count and pico_stats.null_count == rg.num_rows)
                or pd.isna(pico_stats.max)
            ):
                stats_valid = False
                break

            if (
                ts_stats is None
                or not ts_stats.has_min_max
                or ts_stats.max is None
                or (ts_stats.has_null_count and ts_stats.null_count == rg.num_rows)
                or not isinstance(ts_stats.max, (datetime, pd.Timestamp))
            ):
                stats_valid = False
                break

            rg_max_pico = pico_stats.max
            rg_max_ts = pd.Timestamp(ts_stats.max)

            if max_pico is None or rg_max_pico > max_pico:
                max_pico = rg_max_pico
            if ultimo_ts is None or rg_max_ts > ultimo_ts:
                ultimo_ts = rg_max_ts

        if last_non_empty_rg is None:
            return None

        if not stats_valid or max_pico is None or ultimo_ts is None:
            return _leer_resumen_subestacion_fallback(archivo)

        mw_table = pf.read_row_group(last_non_empty_rg, columns=["MW"])
        mw_col = mw_table.column("MW")
        if len(mw_col) == 0:
            return None

        ultimo_mw = mw_col[-1].as_py()
        if ultimo_mw is None:
            return _leer_resumen_subestacion_fallback(archivo)

        return np.float64(ultimo_mw), np.float64(max_pico), ultimo_ts
    except Exception:
        return _leer_resumen_subestacion_fallback(archivo)


@st.cache_data
def obtener_subestaciones():
    """Busca los archivos parquet en la carpeta de datos de carga."""
    if not RUTA_DATOS.exists():
        return []
    archivos = list(RUTA_DATOS.glob("*_3min.parquet"))
    nombres = [f.name.replace("_3min.parquet", "") for f in archivos]
    return sorted(nombres)


@st.cache_data
def cargar_datos_subestacion(nombre):
    """Carga los datos de carga eléctrica de una subestación específica."""
    archivo = _resolver_archivo_subestacion(nombre)
    if archivo is not None:
        return pd.read_parquet(archivo)
    return None


@st.cache_data
def cargar_datos_clima(nombre):
    """Carga los datos meteorológicos de una subestación específica."""
    if not RUTA_CLIMA.exists():
        return None

    try:
        archivo = resolver_ruta_subestacion(RUTA_CLIMA, nombre, "_clima.parquet")
    except ValueError:
        return None

    if archivo.exists():
        return pd.read_parquet(archivo)
    return None


@st.cache_data
def cargar_coordenadas_subestaciones():
    """Carga la ubicación geográfica (Latitud/Longitud) de las subestaciones."""
    if RUTA_COORDENADAS.exists():
        try:
            return pd.read_csv(RUTA_COORDENADAS)
        except Exception:
            return None
    return None


@st.cache_data
def cargar_metadatos_trafos():
    """Carga los metadatos de los transformadores si están disponibles."""
    ruta_meta = RUTA_TRANSFORMADORES / "metadatos_ATRs.csv"
    if ruta_meta.exists():
        try:
            return pd.read_csv(ruta_meta)
        except Exception:
            return None
    return None


@st.cache_data
def cargar_resumen_sistema():
    """
    Genera un resumen consolidado de las 61 subestaciones:
    Última carga registrada (MW), Pico histórico (MW), Latitud, Longitud.
    """
    df_coords = cargar_coordenadas_subestaciones()
    subs = obtener_subestaciones()

    coords_por_sub = {}
    if (
        df_coords is not None
        and not df_coords.empty
        and {"Subestacion", "Latitud", "Longitud"}.issubset(df_coords.columns)
    ):
        for sub_coord, lat_val, lon_val in zip(
            df_coords["Subestacion"],
            df_coords["Latitud"],
            df_coords["Longitud"],
        ):
            if sub_coord not in coords_por_sub:
                coords_por_sub[sub_coord] = (lat_val, lon_val)

    resumen = []

    for sub in subs:
        archivo = _resolver_archivo_subestacion(sub)
        if archivo is None:
            continue

        datos_resumen = _leer_resumen_subestacion(archivo)
        if datos_resumen is not None:
            ultimo_mw, max_pico, ultimo_ts = datos_resumen
            lat, lon = coords_por_sub.get(sub, (None, None))

            resumen.append(
                {
                    "Subestacion": sub,
                    "Ultimo_MW": round(ultimo_mw, 2),
                    "Pico_Historico_MW": round(max_pico, 2),
                    "Ultimo_Registro": ultimo_ts,
                    "Latitud": lat,
                    "Longitud": lon,
                }
            )

    if resumen:
        return pd.DataFrame(resumen)
    return None


def limpiar_caches_dinamicos():
    """
    Invalida únicamente las cachés de datos dinámicos (carga, clima, lista y resumen),
    manteniendo calientes las cachés estáticas de coordenadas y metadatos de transformadores.
    """
    obtener_subestaciones.clear()
    cargar_datos_subestacion.clear()
    cargar_datos_clima.clear()
    cargar_resumen_sistema.clear()

