from collections.abc import Iterable, Mapping

import pandas as pd
import streamlit as st


def mostrar_tarjeta_metrica(
    container, titulo, valor, unidad="", subtitulo="", delta=None, help_text=None
):
    """
    Renderiza una tarjeta de métrica elegante utilizando ÚNICAMENTE componentes nativos de Streamlit.
    """
    with container:
        with st.container(border=True):
            if isinstance(valor, (int, float)):
                valor_fmt = f"{valor:.2f} {unidad}".strip()
            else:
                valor_fmt = f"{valor} {unidad}".strip()

            st.metric(
                label=titulo,
                value=valor_fmt,
                delta=delta,
                help=help_text or subtitulo,
            )
            if subtitulo:
                st.caption(subtitulo)


def mostrar_tabla_clave_valor(
    container,
    titulo: str | None,
    datos: Mapping[str, object] | Iterable[tuple[str, object]],
    encabezado_clave: str = "Parámetro",
    encabezado_valor: str = "Valor",
) -> None:
    """
    Renderiza metadatos técnicos clave-valor como una tabla HTML semántica nativa
    (<table>/<thead>/<th>/<tbody>) usando st.table(..., hide_index=True).
    """
    if isinstance(datos, Mapping):
        pares = list(datos.items())
    else:
        pares = list(datos or [])

    with container:
        if titulo:
            st.markdown(f"**{titulo}**")

        if not pares:
            st.info("Sin datos disponibles.")
            return

        df = pd.DataFrame(
            [
                {
                    encabezado_clave: str(clave),
                    encabezado_valor: "N/D" if valor is None else str(valor),
                }
                for clave, valor in pares
            ],
            columns=[encabezado_clave, encabezado_valor],
        )

        try:
            st.table(df, hide_index=True)
        except TypeError:
            st.table(df)
