import pandas as pd
import requests
import time
from pathlib import Path
from datetime import datetime, timedelta
from src.etl.atomic_io import write_csv_atomic, write_parquet_atomic
from src.etl.paths import resolver_ruta_subestacion, sanitizar_nombre

# --- CONFIGURACIÓN ---
# Definir raíz del proyecto (2 niveles arriba: src/etl -> src -> root)
PROJECT_ROOT = Path(__file__).resolve().parents[2]

RUTA_COORDENADAS = (
    PROJECT_ROOT / "data" / "SUBESTACIONES" / "subestacion_con_coordenadas.csv"
)
RUTA_CARGA_PARQUET = PROJECT_ROOT / "data" / "SE_Carga_3min_parquet"
RUTA_CLIMA_PARQUET = PROJECT_ROOT / "data" / "SE_Clima_3min_parquet"
RUTA_CLIMA_CSV = PROJECT_ROOT / "data" / "SE_Clima_3min"

# Crear directorio de salida si no existe
RUTA_CLIMA_PARQUET.mkdir(parents=True, exist_ok=True)
RUTA_CLIMA_CSV.mkdir(parents=True, exist_ok=True)

API_URL = "https://archive-api.open-meteo.com/v1/archive"
REQUEST_TIMEOUT = 15


def obtener_rango_fechas(nombre_sub):
    """
    Busca el archivo de carga de la subestación para determinar fecha inicio y fin.
    Si no existe, usa un default razonable (ej. últimos 2 años).
    """
    try:
        archivo_carga = resolver_ruta_subestacion(
            RUTA_CARGA_PARQUET, nombre_sub, "_3min.parquet"
        )
    except ValueError as e:
        print(f"[WARN] Nombre de subestación inválido '{nombre_sub}': {e}")
        hoy = datetime.now().date()
        return hoy - timedelta(days=365), hoy

    if archivo_carga.exists():
        try:
            # Leemos solo la columna Timestamp para ser rápidos
            df = pd.read_parquet(archivo_carga, columns=["Timestamp"])

            min_date = df["Timestamp"].min().date()
            max_ts = df["Timestamp"].max()

            # --- CORRECCIÓN: Si es 00:00 exacto, es el cierre del día anterior ---
            if max_ts.hour == 0 and max_ts.minute == 0:
                max_ts -= timedelta(seconds=1)

            max_date = max_ts.date()
            return min_date, max_date
        except Exception as e:
            print(f"[WARN] Error leyendo rango de {nombre_sub}: {e}")

    # Default si no hay datos de carga: Últimos 365 días
    hoy = datetime.now().date()
    return hoy - timedelta(days=365), hoy


def descargar_clima(lat, lon, start_date, end_date, session=None):
    """Descarga temperatura horaria de Open-Meteo."""
    params = {
        "latitude": lat,
        "longitude": lon,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "hourly": "temperature_2m",
        "timezone": "America/La_Paz",  # Ajustar según zona horaria de Bolivia
    }

    http_client = session if session is not None else requests

    try:
        response = http_client.get(API_URL, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        data = response.json()

        # Crear DataFrame
        df = pd.DataFrame(
            {
                "Timestamp": pd.to_datetime(data["hourly"]["time"]),
                "Temperatura_C": data["hourly"]["temperature_2m"],
            }
        )
        return df
    except Exception as e:
        print(f"[ERROR] Error API Open-Meteo: {e}")
        return None


def procesar_clima_subestacion(nombre, lat, lon, session=None):
    """Procesa y actualiza el clima de una subestación.

    Retorna True si se realizó una llamada a la API externa (éxito o error),
    o False si se omitió localmente sin realizar solicitudes HTTP.
    """
    print(f"[CLIMA] Procesando clima para: {nombre}...", end=" ")

    try:
        archivo_existente = resolver_ruta_subestacion(
            RUTA_CLIMA_PARQUET, nombre, "_clima.parquet"
        )
        archivo_salida_parquet = archivo_existente
        archivo_salida_csv = resolver_ruta_subestacion(
            RUTA_CLIMA_CSV, nombre, "_clima.csv"
        )
    except ValueError as e:
        print(f"[WARN] Subestación inválida '{nombre}': {e}")
        return False

    # 1. ¿Hasta cuándo necesitamos datos? (Meta: Fin de los datos de carga eléctrica)
    start_carga, end_carga = obtener_rango_fechas(nombre)

    # 2. ¿Desde cuándo descargamos? (Lógica Incremental con lectura diferida)
    tiene_historico = False
    fecha_inicio_descarga = start_carga  # Por defecto: descargamos todo

    if archivo_existente.exists():
        try:
            df_ts = pd.read_parquet(archivo_existente, columns=["Timestamp"])
            if not df_ts.empty:
                # Buscamos la última fecha y hora registrada
                ultimo_ts = df_ts["Timestamp"].max()

                if pd.notna(ultimo_ts):
                    # --- LÓGICA DE LAS 23:00 ---
                    # Si el último dato es de las 23:00 (o más), tenemos el día completo.
                    # Empezamos a descargar desde el DÍA SIGUIENTE.
                    if ultimo_ts.hour >= 23:
                        fecha_inicio_descarga = ultimo_ts.date() + timedelta(days=1)
                    else:
                        # Si el día está incompleto (ej: 15:00), lo descargamos de nuevo.
                        fecha_inicio_descarga = ultimo_ts.date()

                    # Si nuestra fecha de inicio ya superó la fecha fin de carga, no hacemos nada.
                    if fecha_inicio_descarga > end_carga:
                        print("[OK] Ya está actualizado.")
                        return False

                    tiene_historico = True
                    print(
                        f"[Incremental: {fecha_inicio_descarga} -> {end_carga}]",
                        end=" ",
                    )
        except Exception:
            print("[Error leyendo histórico, re-descargando todo]", end=" ")
            tiene_historico = False
            fecha_inicio_descarga = start_carga

    # 3. Descargar solo lo que falta (DELTA)
    df_horario = descargar_clima(
        lat, lon, fecha_inicio_descarga, end_carga, session=session
    )

    if df_horario is None or df_horario.empty:
        print("[WARN] No hay datos nuevos.")
        return True

    # 4. Resamplear lo NUEVO a 3 min
    df_horario = df_horario.set_index("Timestamp")

    # Creamos índice de 3 min solo para el pedazo nuevo
    full_idx = pd.date_range(
        start=df_horario.index.min(), end=df_horario.index.max(), freq="3min"
    )
    df_3min_nuevo = df_horario.reindex(full_idx)
    try:
        df_3min_nuevo["Temperatura_C"] = df_3min_nuevo["Temperatura_C"].interpolate(
            method="pchip"
        )
    except Exception:
        df_3min_nuevo["Temperatura_C"] = df_3min_nuevo["Temperatura_C"].interpolate(
            method="linear"
        )
    df_3min_nuevo = df_3min_nuevo.reset_index().rename(columns={"index": "Timestamp"})
    df_3min_nuevo["Subestacion"] = nombre

    # 5. UNIÓN (MERGE): Leer histórico completo solo cuando hay datos nuevos que unir
    df_historico = None
    if tiene_historico:
        try:
            df_historico = pd.read_parquet(archivo_existente)
        except Exception:
            print("[Error leyendo histórico completo, sobrescribiendo]", end=" ")
            df_historico = None

    if df_historico is not None and not df_historico.empty:
        df_final = pd.concat([df_historico, df_3min_nuevo], ignore_index=True)
        # Eliminamos duplicados por si se solapó alguna hora
        df_final = df_final.drop_duplicates(subset=["Timestamp"], keep="last")
        df_final = df_final.sort_values("Timestamp")
    else:
        df_final = df_3min_nuevo

    # 6. Guardar
    write_parquet_atomic(df_final, archivo_salida_parquet, index=False)

    # Opcional: Guardar CSV también
    write_csv_atomic(df_final, archivo_salida_csv, index=False, encoding="utf-8-sig")

    print(f"Guardado (+{len(df_3min_nuevo)} registros nuevos)")
    return True


def main():
    if not RUTA_COORDENADAS.exists():
        print(f"[ERROR] No se encontró el archivo de coordenadas: {RUTA_COORDENADAS}")
        return

    try:
        df_coords = pd.read_csv(RUTA_COORDENADAS)
    except Exception as e:
        print(f"[ERROR] Error leyendo CSV coordenadas: {e}")
        return

    # Validar columnas
    required_cols = ["Subestacion", "Latitud", "Longitud"]
    if not all(col in df_coords.columns for col in required_cols):
        print(f"[ERROR] El CSV debe tener las columnas: {required_cols}")
        return

    print(f"[START] Iniciando descarga de clima para {len(df_coords)} subestaciones...")

    with requests.Session() as session:
        for _, row in df_coords.iterrows():
            sub = row["Subestacion"]
            lat = row["Latitud"]
            lon = row["Longitud"]

            if procesar_clima_subestacion(sub, lat, lon, session=session):
                # Respetar límites de API (Open-Meteo pide no saturar)
                time.sleep(1.5)

    print("\n[DONE] Proceso de clima finalizado.")


if __name__ == "__main__":
    main()
