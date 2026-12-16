import argparse
import zipfile
import pandas as pd
from pathlib import Path
import warnings
import re

from datetime import datetime, timedelta
from src.etl.paths import resolver_ruta_subestacion

# --- CONFIGURACIÓN ---
# Definir raíz del proyecto (2 niveles arriba: src/etl -> src -> root)
PROJECT_ROOT = Path(__file__).resolve().parents[2]

RUTA_DATOS_RAW = PROJECT_ROOT / "data" / "cndc"
RUTA_SALIDA = PROJECT_ROOT / "data" / "SE_Carga_3min"
RUTA_SALIDA_PARQUET = PROJECT_ROOT / "data" / "SE_Carga_3min_parquet"
ARCHIVO_SUBESTACIONES = (
    PROJECT_ROOT / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"
)
KEYWORD_HEADER = "RETIROS (MWh)"

warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")


def cargar_subestaciones_objetivo():
    """Carga la lista de subestaciones a procesar desde un CSV."""
    if not ARCHIVO_SUBESTACIONES.exists():
        print(
            f"[WARN] No se encontró {ARCHIVO_SUBESTACIONES}. Se procesarán TODAS (No recomendado)."
        )
        return None

    try:
        df = pd.read_csv(ARCHIVO_SUBESTACIONES)
        # Asumimos que la columna se llama 'Subestacion' o es la primera
        col = "Subestacion" if "Subestacion" in df.columns else df.columns[0]
        lista = df[col].astype(str).str.strip().unique().tolist()
        print(f"[TARGET] Objetivo: {len(lista)} subestaciones cargadas.")
        return lista
    except Exception as e:
        print(f"[X] Error al leer subestaciones: {e}")
        return None


def obtener_fechas_ya_procesadas():
    """
    Retorna un conjunto (set) de fechas que ya han sido procesadas
    y consolidadas en los Parquets de salida (o CSVs legados si aún no hay Parquets).
    """
    if RUTA_SALIDA_PARQUET.exists():
        parquets = sorted(RUTA_SALIDA_PARQUET.glob("*.parquet"))
        if parquets:
            try:
                # Leemos el primer Parquet para extraer el set de fechas existentes.
                # Restar 1 segundo asigna el cierre 00:00 al día anterior para no saltar el día siguiente.
                df_sample = pd.read_parquet(parquets[0], columns=["Timestamp"])
                ts = pd.to_datetime(df_sample["Timestamp"]) - pd.Timedelta(seconds=1)
                return set(ts.dt.date.unique())
            except Exception:
                return set()

    if RUTA_SALIDA.exists():
        csvs = sorted(RUTA_SALIDA.glob("*.csv"))
        if csvs:
            try:
                df_sample = pd.read_csv(csvs[0], usecols=["Timestamp"])
                ts = pd.to_datetime(df_sample["Timestamp"]) - pd.Timedelta(seconds=1)
                return set(ts.dt.date.unique())
            except Exception:
                return set()

    return set()


def obtener_ultima_fecha_procesada():
    """
    Busca en los Parquets de salida la fecha más reciente procesada.
    Si no existen Parquets, recurre a los CSVs legados.
    Retorna datetime o None.
    """
    fechas_maximas = []

    if RUTA_SALIDA_PARQUET.exists():
        parquets = sorted(RUTA_SALIDA_PARQUET.glob("*.parquet"))
        for pq in parquets[:5]:
            try:
                df = pd.read_parquet(pq, columns=["Timestamp"])
                if "Timestamp" in df.columns and not df.empty:
                    ts = pd.to_datetime(df["Timestamp"]).max()
                    if pd.notna(ts):
                        fechas_maximas.append(ts)
            except Exception:
                continue

    if not fechas_maximas and RUTA_SALIDA.exists():
        csvs = sorted(RUTA_SALIDA.glob("*.csv"))
        for csv in csvs[:5]:
            try:
                df = pd.read_csv(csv, usecols=["Timestamp"])
                if "Timestamp" in df.columns and not df.empty:
                    ts = pd.to_datetime(df["Timestamp"]).max()
                    if pd.notna(ts):
                        fechas_maximas.append(ts)
            except Exception:
                continue

    if fechas_maximas:
        ultima = max(fechas_maximas)
        return ultima.replace(hour=0, minute=0, second=0, microsecond=0)

    return None


def procesar_excel_a_tidy(f_handle, fecha_carpeta, subestaciones_target):
    """Procesa un Excel individual y filtra por subestaciones."""
    try:
        df_raw = pd.read_excel(f_handle, header=None, engine="openpyxl")
    except Exception:
        return None

    # Buscar header
    fila_header = None
    for idx, row in df_raw.head(50).iterrows():
        if row.astype(str).str.contains(KEYWORD_HEADER, regex=False).any():
            fila_header = idx
            break

    if fila_header is None:
        return None

    # Limpieza básica
    df_data = df_raw.iloc[fila_header + 1 :].copy()
    df_data.columns = df_raw.iloc[fila_header]

    # Renombrar columnas
    cols_map = {}
    for c in df_data.columns:
        c_str = str(c).strip()
        if c_str == KEYWORD_HEADER:
            cols_map[c] = "Subestacion"
        elif "MAXIMA" in c_str.upper():
            cols_map[c] = "Max_Diario_MW"
        elif c_str.upper() == "HORA":
            cols_map[c] = "Hora_Pico_Reg"

    df_data.rename(columns=cols_map, inplace=True)

    if "Subestacion" not in df_data.columns:
        return None

    # Filtrar Subestaciones
    df_data["Subestacion"] = df_data["Subestacion"].astype(str).str.strip()

    if subestaciones_target:
        # Filtro estricto
        df_data = df_data[df_data["Subestacion"].isin(subestaciones_target)].copy()

    if df_data.empty:
        return None

    # Inyectar Fecha Base
    df_data["Fecha"] = fecha_carpeta

    # Melt
    id_vars = ["Fecha", "Subestacion", "Max_Diario_MW", "Hora_Pico_Reg"]
    value_vars = [
        c
        for c in df_data.columns
        if c not in id_vars and re.match(r"^\d{2}:\d{2}$", str(c).strip())
    ]

    df_melted = df_data.melt(
        id_vars=id_vars, value_vars=value_vars, var_name="Hora_Str", value_name="MW"
    )

    return df_melted


def corregir_fechas_y_tipos(df):
    """Maneja la lógica de 24:00 -> 00:00 del día siguiente."""
    df["MW"] = pd.to_numeric(df["MW"], errors="coerce").fillna(0)

    # Detectar 24:00
    es_24 = df["Hora_Str"].astype(str).str.contains("24:00")
    df.loc[es_24, "Hora_Str"] = "00:00"

    # Crear Timestamp
    df["Timestamp"] = pd.to_datetime(
        df["Fecha"].astype(str) + " " + df["Hora_Str"].astype(str), errors="coerce"
    )

    # Sumar día a las que eran 24:00
    df.loc[es_24, "Timestamp"] += timedelta(days=1)

    # Columnas auxiliares
    df["Fecha_Real"] = df["Timestamp"].dt.date
    df["Hora_Real"] = df["Timestamp"].dt.time

    cols = [
        "Timestamp",
        "Subestacion",
        "MW",
        "Max_Diario_MW",
        "Hora_Pico_Reg",
        "Fecha_Real",
        "Hora_Real",
    ]
    return df[cols].sort_values("Timestamp")


def _propagar_metadatos_diarios(df, cols_meta):
    """
    Propaga metadatos estáticos por Fecha_Real usando el último valor válido del día
    en una sola pasada vectorizada de groupby.
    """
    cols_a_usar = [c for c in cols_meta if c in df.columns]
    if not cols_a_usar or df.empty:
        return df

    daily_meta = df.groupby("Fecha_Real", sort=False)[cols_a_usar].last()
    mapped = daily_meta.reindex(df["Fecha_Real"])
    for col in cols_a_usar:
        df[col] = mapped[col].to_numpy()
    return df


def _reparar_costura_metadatos(df_combined, fechas_afectadas, cols_meta):
    """
    Repara Fecha_Real y metadatos estáticos únicamente en las fechas recién ingeridas
    y las fechas adyacentes de frontera 00:00.
    """
    if df_combined.empty or not fechas_afectadas:
        return df_combined

    cols_a_usar = [c for c in cols_meta if c in df_combined.columns]
    min_fecha = min(fechas_afectadas)
    max_fecha = max(fechas_afectadas)

    if len(fechas_afectadas) == (max_fecha - min_fecha).days + 1:
        start_ts = pd.Timestamp(min_fecha)
        end_ts = pd.Timestamp(max_fecha) + pd.Timedelta(days=1)
        mask = (df_combined["Timestamp"] >= start_ts) & (
            df_combined["Timestamp"] < end_ts
        )
    else:
        affected_ts = pd.to_datetime(list(fechas_afectadas))
        mask = df_combined["Timestamp"].dt.normalize().isin(affected_ts)

    if not mask.any():
        return df_combined

    seam_idx = df_combined.index[mask]
    seam_df = df_combined.loc[seam_idx].copy()
    seam_df["Fecha_Real"] = seam_df["Timestamp"].dt.date
    _propagar_metadatos_diarios(seam_df, cols_a_usar)

    df_combined.loc[seam_idx, "Fecha_Real"] = seam_df["Fecha_Real"].to_numpy()
    for col in cols_a_usar:
        df_combined.loc[seam_idx, col] = seam_df[col].to_numpy()

    return df_combined


def resamplear_dataframe(df):
    """
    Toma un DataFrame de una subestación, crea grilla de 3 min e interpola (PCHIP).
    """
    if df.empty:
        return df

    # Asegurar índice
    df = df.set_index("Timestamp").sort_index()

    # Resampleo a 3 min
    try:
        df_resampled = df.resample("3min").asfreq()
    except ValueError:
        # Si hay duplicados en el índice, no se puede resamplear directo.
        # Nos quedamos con el último valor.
        df = df[~df.index.duplicated(keep="last")]
        df_resampled = df.resample("3min").asfreq()

    # Interpolación PCHIP
    # Requiere scipy
    try:
        df_resampled["MW"] = df_resampled["MW"].interpolate(
            method="pchip", limit_direction="both"
        )
    except ImportError:
        print("[X] Error: Falta 'scipy'. Instala con: pip install scipy")
        return df.reset_index()  # Devolvemos sin cambios si falla
    except Exception as e:
        print(f"[WARN] Error interpolando: {e}")
        # Fallback a lineal si falla pchip
        df_resampled["MW"] = df_resampled["MW"].interpolate(method="linear")

    # Relleno de metadatos (Corrección robusta para 00:00)
    # 1. Recalcular Fecha_Real para todas las filas
    df_resampled["Fecha_Real"] = df_resampled.index.date

    # 2. Propagar metadatos usando el último valor válido del día en una sola pasada
    cols_estaticas = ["Subestacion", "Max_Diario_MW", "Hora_Pico_Reg"]
    _propagar_metadatos_diarios(df_resampled, cols_estaticas)

    # Limpieza
    df_resampled.dropna(subset=["Subestacion"], inplace=True)
    df_resampled["Hora_Real"] = df_resampled.index.time

    return df_resampled.reset_index()


def main_procesamiento(export_csv: bool = False, verify_parquet: bool = False):
    RUTA_SALIDA_PARQUET.mkdir(parents=True, exist_ok=True)
    if export_csv:
        RUTA_SALIDA.mkdir(parents=True, exist_ok=True)
    print("[START] INICIANDO PROCESAMIENTO INTELIGENTE + RESAMPLEO (3min)...")

    # 1. Cargar Configuración
    target_subs = cargar_subestaciones_objetivo()
    fechas_existentes = obtener_fechas_ya_procesadas()

    if fechas_existentes:
        print(f"[DATE] Detectadas {len(fechas_existentes)} fechas ya presentes en el dataset procesado.")
    else:
        print("[INIT] Procesamiento inicial (desde cero).")

    nuevos_datos = []
    archivos_procesados = 0

    # 2. Escanear Archivos Raw
    # Ordenamos carpetas para procesar cronológicamente
    carpetas = sorted(
        [d for d in RUTA_DATOS_RAW.iterdir() if d.is_dir()], key=lambda x: x.name
    )

    for carpeta in carpetas:
        try:
            fecha_dt = datetime.strptime(carpeta.name, "%Y-%m-%d")
            fecha_carpeta = fecha_dt.date()
        except ValueError:
            continue  # Ignorar carpetas que no sean fecha

        # FILTRO INCREMENTAL EXACTO:
        # Si la fecha de la carpeta ya está en el dataset final, la saltamos.
        # Si falta (como los 34 días de Diciembre 2025), ¡LA PROCESAMOS!
        if fechas_existentes and fecha_carpeta in fechas_existentes:
            continue

        print(f"   [DIR] Procesando: {carpeta.name}...", end=" ")

        # 1. Archivos zip (formato clásico)
        zips = list(carpeta.glob("*.zip"))
        for zip_file in zips:
            try:
                with zipfile.ZipFile(zip_file, "r") as z:
                    excels = [f for f in z.namelist() if f.endswith((".xlsx", ".xls"))]
                    for excel in excels:
                        with z.open(excel) as f:
                            df_part = procesar_excel_a_tidy(
                                f, carpeta.name, target_subs
                            )
                            if df_part is not None:
                                nuevos_datos.append(df_part)
            except Exception as e:
                print(f"[X] Error zip {zip_file.name}: {e}")

        # 2. Archivos Excel directos (.xlsx, .xls) sin comprimir (nuevo formato WordPress)
        direct_excels = [
            f for f in carpeta.glob("*")
            if f.is_file() and f.suffix.lower() in [".xlsx", ".xls"]
        ]
        for excel_file in direct_excels:
            try:
                with open(excel_file, "rb") as f:
                    df_part = procesar_excel_a_tidy(
                        f, carpeta.name, target_subs
                    )
                    if df_part is not None:
                        nuevos_datos.append(df_part)
            except Exception as e:
                print(f"[X] Error excel {excel_file.name}: {e}")

        print("OK")
        archivos_procesados += 1

    if not nuevos_datos:
        print("[SLEEP] No hay datos nuevos para procesar.")
        return

    print(f"[PKG] Consolidando {len(nuevos_datos)} fragmentos...")
    df_total = pd.concat(nuevos_datos, ignore_index=True)
    df_final = corregir_fechas_y_tipos(df_total)

    # 3. Guardado Inteligente (Parquet primario) + Resampleo
    print("[SAVE] Actualizando Parquets (con resampleo)...")
    cols_meta = ["Subestacion", "Max_Diario_MW", "Hora_Pico_Reg"]

    for subestacion, df_new in df_final.groupby("Subestacion"):
        try:
            ruta_csv = resolver_ruta_subestacion(RUTA_SALIDA, subestacion, "_3min.csv")
            ruta_parquet = resolver_ruta_subestacion(
                RUTA_SALIDA_PARQUET, subestacion, "_3min.parquet"
            )
        except ValueError as e:
            print(f"[WARN] Subestación inválida '{subestacion}': {e}")
            continue

        # APLICAMOS RESAMPLEO AQUÍ
        df_new_resampled = resamplear_dataframe(df_new)
        if df_new_resampled.empty:
            continue

        # Serializar Hora_Real solo en las filas nuevas para mantener esquema string en Parquet
        if "Hora_Real" in df_new_resampled.columns:
            df_new_resampled["Hora_Real"] = df_new_resampled["Hora_Real"].astype(str)

        df_old = None
        if ruta_parquet.exists():
            df_old = pd.read_parquet(ruta_parquet)
            if not pd.api.types.is_datetime64_any_dtype(df_old["Timestamp"]):
                df_old["Timestamp"] = pd.to_datetime(df_old["Timestamp"])
            if "Fecha_Real" not in df_old.columns:
                df_old["Fecha_Real"] = df_old["Timestamp"].dt.date
            if "Hora_Real" in df_old.columns and not pd.api.types.is_string_dtype(
                df_old["Hora_Real"]
            ):
                df_old["Hora_Real"] = df_old["Hora_Real"].astype(str)
        elif ruta_csv.exists():
            # Fallback único desde CSV legado cuando aún no existe Parquet
            df_old = pd.read_csv(ruta_csv)
            df_old["Timestamp"] = pd.to_datetime(df_old["Timestamp"])
            df_old["Fecha_Real"] = df_old["Timestamp"].dt.date
            if "Hora_Real" in df_old.columns:
                df_old["Hora_Real"] = df_old["Hora_Real"].astype(str)

        if df_old is not None and not df_old.empty:
            fechas_nuevas = set(df_new_resampled["Timestamp"].dt.date.unique())
            fechas_afectadas = fechas_nuevas | {
                fecha + timedelta(days=1) for fecha in fechas_nuevas
            }

            # Concatenar
            df_combined = pd.concat([df_old, df_new_resampled], ignore_index=True)

            # Eliminar duplicados (Misma Subestacion y Mismo Timestamp)
            df_combined.drop_duplicates(subset=["Timestamp"], keep="last", inplace=True)
            # Ordenar
            df_combined.sort_values("Timestamp", inplace=True)

            # --- CORRECCIÓN FINAL (Solo costuras afectadas) ---
            # Aseguramos que las 00:00 (que venían del día anterior) tomen la metadata del día actual
            _reparar_costura_metadatos(df_combined, fechas_afectadas, cols_meta)
            # --------------------------------------------------
        else:
            df_combined = df_new_resampled

        # Guardar en Parquet (formato canónico)
        if "Hora_Real" in df_combined.columns and not pd.api.types.is_string_dtype(
            df_combined["Hora_Real"]
        ):
            df_combined["Hora_Real"] = df_combined["Hora_Real"].astype(str)
        df_combined.to_parquet(ruta_parquet, index=False)

        # Exportación CSV opcional bajo demanda
        if export_csv:
            df_combined.to_csv(ruta_csv, index=False, encoding="utf-8-sig")

    print(f"[DONE] ¡Listo! Se procesaron {archivos_procesados} días nuevos.")

    # 4. Verificación Final de Consistencia (opcional bajo demanda)
    if verify_parquet:
        verificar_consistencia_parquet()


def verificar_consistencia_parquet():
    """
    Asegura que para cada CSV exista un Parquet actualizado.
    Si el CSV es más nuevo que el Parquet (o el Parquet no existe), lo regenera.
    """
    print("[SYNC] Verificando consistencia CSV -> Parquet...")
    RUTA_SALIDA_PARQUET.mkdir(parents=True, exist_ok=True)

    csvs = list(RUTA_SALIDA.glob("*_3min.csv"))
    count_fixed = 0

    for csv_path in csvs:
        parquet_path = RUTA_SALIDA_PARQUET / csv_path.name.replace(".csv", ".parquet")

        necesita_update = False
        if not parquet_path.exists():
            necesita_update = True
        else:
            # Si el CSV es más nuevo que el Parquet (con un margen de 1 min)
            if csv_path.stat().st_mtime > parquet_path.stat().st_mtime + 60:
                necesita_update = True

        if necesita_update:
            try:
                print(f"   [FIX] Regenerando Parquet para: {csv_path.name}")
                df = pd.read_csv(csv_path)
                # Asegurar tipos
                if "Timestamp" in df.columns:
                    df["Timestamp"] = pd.to_datetime(df["Timestamp"])
                # Fix PyArrow: Convert time objects to string
                if "Hora_Real" in df.columns:
                    df["Hora_Real"] = df["Hora_Real"].astype(str)
                df.to_parquet(parquet_path, index=False)
                count_fixed += 1
            except Exception as e:
                print(f"   [X] Error regenerando {csv_path.name}: {e}")

    if count_fixed > 0:
        print(f"[SYNC] Se repararon {count_fixed} archivos Parquet desactualizados.")
    else:
        print("[SYNC] Todo en orden. Parquet sincronizado.")


def _parse_args():
    parser = argparse.ArgumentParser(
        description="Procesa datos diarios del CNDC y actualiza los archivos Parquet de 3 minutos."
    )
    parser.add_argument(
        "--export-csv",
        action="store_true",
        help="Exporta también copias CSV en data/SE_Carga_3min.",
    )
    parser.add_argument(
        "--verify-parquet",
        action="store_true",
        help="Ejecuta verificar_consistencia_parquet al finalizar.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    main_procesamiento(
        export_csv=args.export_csv,
        verify_parquet=args.verify_parquet,
    )
