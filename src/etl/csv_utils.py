from pathlib import Path
import pandas as pd

from src.etl.atomic_io import write_csv_atomic

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitizar_celda_csv(val):
    """
    Neutraliza prefijos de fórmulas de hojas de cálculo en valores de texto.

    Si el valor es una cadena cuyo primer carácter (crudo o tras eliminar
    espacios/saltos iniciales) pertenece a `FORMULA_PREFIXES`, antepone una
    comilla simple (`'`). Los valores numéricos, nulos y fechas/horas se
    devuelven sin cambios.
    """
    if not isinstance(val, str) or not val:
        return val

    if val.startswith(FORMULA_PREFIXES) or val.lstrip().startswith(FORMULA_PREFIXES):
        return f"'{val}"

    return val


def sanitizar_dataframe_csv(df: pd.DataFrame) -> pd.DataFrame:
    """
    Devuelve una copia del DataFrame con las columnas de texto/objeto/categoría
    sanitizadas contra inyección de fórmulas CSV, sin mutar el DataFrame original
    ni alterar columnas numéricas o de fecha/hora.
    """
    df_safe = df.copy()

    if any(isinstance(c, str) for c in df_safe.columns):
        df_safe.columns = [
            sanitizar_celda_csv(c) if isinstance(c, str) else c
            for c in df_safe.columns
        ]

    for col in df_safe.columns:
        series = df_safe[col]
        if isinstance(series.dtype, pd.CategoricalDtype):
            df_safe[col] = series.astype(object).map(
                sanitizar_celda_csv, na_action="ignore"
            )
        elif pd.api.types.is_string_dtype(series) or pd.api.types.is_object_dtype(
            series
        ):
            df_safe[col] = series.map(sanitizar_celda_csv, na_action="ignore")

    return df_safe


def exportar_df_a_csv(
    df: pd.DataFrame,
    path=None,
    *,
    atomic: bool = False,
    encoding: str = "utf-8-sig",
    index: bool = False,
    **kwargs,
):
    """
    Sanitiza un DataFrame contra inyección de fórmulas y lo serializa a CSV
    con codificación `utf-8-sig` (UTF-8 con BOM).

    - Si `path` es None, retorna el contenido CSV como cadena (`str`).
    - Si `path` es una ruta (`str` o `Path`) y `atomic=True`, escribe de forma
      atómica usando `write_csv_atomic`.
    - En cualquier otro caso (ruta directa o buffer en memoria como `io.BytesIO`),
      escribe directamente sobre `path`.
    """
    df_safe = sanitizar_dataframe_csv(df)

    if path is None:
        return df_safe.to_csv(index=index, encoding=encoding, **kwargs)

    if atomic and isinstance(path, (str, Path)):
        write_csv_atomic(df_safe, path, index=index, encoding=encoding, **kwargs)
        return None

    return df_safe.to_csv(path, index=index, encoding=encoding, **kwargs)
