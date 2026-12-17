import streamlit as st
from src.ui.a11y import configure_spanish_page_language

configure_spanish_page_language()

st.title("Página de Ejemplo")
st.write("¡Hola! Esta es una página extra.")

st.info(
    """
    Al poner este archivo en la carpeta `pages/`, Streamlit automáticamente 
    crea un menú de navegación en la barra lateral.
    
    Es ideal para separar:
    - Inicio (Resumen)
    - Análisis Detallado
    - Configuración
    """,
    icon=":material/info:",
)

st.metric(label="Temperatura Simulada", value="24 °C", delta="1.2 °C")
