"""Shared Streamlit accessibility helpers and bundled Spanish Plotly localization."""

from __future__ import annotations

import json
import streamlit.components.v1 as components

SPANISH_PLOTLY_DICTIONARY: dict[str, str] = {
    "Autoscale": "Escala automática",
    "Box Select": "Selección rectangular",
    "Click to enter Colorscale title": "Haz clic para ingresar el título de la escala de color",
    "Click to enter Component A title": "Haz clic para ingresar el título del componente A",
    "Click to enter Component B title": "Haz clic para ingresar el título del componente B",
    "Click to enter Component C title": "Haz clic para ingresar el título del componente C",
    "Click to enter Plot title": "Haz clic para ingresar el título del gráfico",
    "Click to enter X axis title": "Haz clic para ingresar el título del eje X",
    "Click to enter Y axis title": "Haz clic para ingresar el título del eje Y",
    "Close fullscreen": "Salir de pantalla completa",
    "Compare data on hover": "Comparar datos al pasar el cursor",
    "Double-click on legend to isolate one trace": "Haz doble clic en la leyenda para aislar una serie",
    "Double-click to zoom back out": "Haz doble clic para alejar",
    "Download plot": "Descargar gráfico",
    "Download plot as a png": "Descargar gráfico como PNG",
    "Download plot as a PNG": "Descargar gráfico como PNG",
    "Draw circle": "Dibujar círculo",
    "Draw closed freeform": "Dibujar forma libre cerrada",
    "Draw line": "Dibujar línea",
    "Draw open freeform": "Dibujar forma libre abierta",
    "Draw rectangle": "Dibujar rectángulo",
    "Edit in Chart Studio": "Editar en Chart Studio",
    "Erase active shape": "Borrar forma activa",
    "Exit fullscreen": "Salir de pantalla completa",
    "Exit Fullscreen": "Salir de pantalla completa",
    "Full screen": "Pantalla completa",
    "Fullscreen": "Pantalla completa",
    "Hover closest": "Mostrar dato más cercano",
    "Lasso Select": "Selección lazo",
    "Orbital rotation": "Rotación orbital",
    "Orbit rotation": "Rotación orbital",
    "Pan": "Desplazar",
    "Produced with Plotly": "Generado con Plotly",
    "Reset": "Restablecer",
    "Reset axes": "Restablecer ejes",
    "Reset camera to default": "Restablecer cámara predeterminada",
    "Reset camera to last save": "Restablecer cámara guardada",
    "Reset Geo": "Restablecer mapa",
    "Reset view": "Restablecer vista",
    "Reset views": "Restablecer vistas",
    "Share chart...": "Compartir gráfico...",
    "Show closest data on hover": "Mostrar dato más cercano al pasar el cursor",
    "Snapshot succeeded": "Captura realizada con éxito",
    "Sorry, there was a problem downloading your snapshot!": "Lo sentimos, hubo un problema al descargar la captura.",
    "Taking snapshot - this may take a few seconds": "Generando captura, esto puede tardar unos segundos",
    "Toggle show closest data on hover": "Alternar dato más cercano al pasar el cursor",
    "Toggle Spike Lines": "Alternar líneas guía",
    "Turntable rotation": "Rotación giratoria",
    "View fullscreen": "Ver en pantalla completa",
    "Zoom": "Ampliar",
    "Zoom in": "Acercar",
    "Zoom in geo": "Acercar mapa",
    "Zoom out": "Alejar",
    "Zoom out geo": "Alejar mapa",
}

SPANISH_PLOTLY_LOCALE: dict[str, object] = {
    "moduleType": "locale",
    "name": "es",
    "dictionary": SPANISH_PLOTLY_DICTIONARY,
    "format": {
        "days": [
            "domingo",
            "lunes",
            "martes",
            "miércoles",
            "jueves",
            "viernes",
            "sábado",
        ],
        "shortDays": ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"],
        "months": [
            "enero",
            "febrero",
            "marzo",
            "abril",
            "mayo",
            "junio",
            "julio",
            "agosto",
            "septiembre",
            "octubre",
            "noviembre",
            "diciembre",
        ],
        "shortMonths": [
            "ene",
            "feb",
            "mar",
            "abr",
            "may",
            "jun",
            "jul",
            "ago",
            "sep",
            "oct",
            "nov",
            "dic",
        ],
        "date": "%d/%m/%Y",
    },
}

STREAMLIT_CHROME_TRANSLATIONS: dict[str, str] = {
    "Skip to main content": "Saltar al contenido principal",
}


def _build_a11y_bootstrap_html(lang: str = "es") -> str:
    """Build the inline HTML/JS bootstrapper that runs inside a zero-height iframe."""
    lang_json = json.dumps(lang)
    locale_json = json.dumps(SPANISH_PLOTLY_LOCALE, ensure_ascii=False)
    dict_json = json.dumps(SPANISH_PLOTLY_DICTIONARY, ensure_ascii=False)
    chrome_json = json.dumps(STREAMLIT_CHROME_TRANSLATIONS, ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head><meta charset="utf-8"></head>
<body style="margin:0;padding:0;overflow:hidden;">
<script>
(function () {{
  const TARGET_LANG = {lang_json};
  const PLOTLY_LOCALE = {locale_json};
  const MODEBAR_DICT = {dict_json};
  const CHROME_TRANSLATIONS = {chrome_json};

  const MODEBAR_LOOKUP = Object.create(null);
  for (const [en, es] of Object.entries(MODEBAR_DICT)) {{
    MODEBAR_LOOKUP[en.trim().toLowerCase()] = es;
  }}

  function hideOwnFrame() {{
    try {{
      const frame = window.frameElement;
      if (!frame) return;
      frame.setAttribute("aria-hidden", "true");
      frame.setAttribute("tabindex", "-1");
      frame.style.display = "none";
      frame.style.width = "0";
      frame.style.height = "0";
      frame.style.border = "0";
      frame.style.margin = "0";
      frame.style.padding = "0";
      frame.style.position = "absolute";

      const container = frame.closest(
        '[data-testid="stElementContainer"], .element-container, [data-testid="stCustomComponentV1"]'
      );
      if (container) {{
        container.setAttribute("aria-hidden", "true");
        container.style.display = "none";
        container.style.height = "0";
        container.style.margin = "0";
        container.style.padding = "0";
      }}
    }} catch (_) {{
      // Ignore cross-origin or restricted DOM errors.
    }}
  }}

  function translateLabel(text) {{
    if (!text) return null;
    const key = String(text).trim().toLowerCase();
    return MODEBAR_LOOKUP[key] || null;
  }}

  function registerPlotlyLocale(parentWin) {{
    try {{
      if (parentWin.Plotly && typeof parentWin.Plotly.register === "function") {{
        parentWin.Plotly.register(PLOTLY_LOCALE);
      }}
    }} catch (_) {{
      // Plotly may be bundled internally without exposing window.Plotly.
    }}
  }}

  function localizePlotlyModebars(root) {{
    if (!root || !root.querySelectorAll) return;
    const buttons = root.querySelectorAll(".modebar-btn");
    for (const btn of buttons) {{
      const rawTitle = btn.getAttribute("data-title");
      const rawAria = btn.getAttribute("aria-label");
      const translated = translateLabel(rawTitle) || translateLabel(rawAria);

      if (translated) {{
        if (btn.getAttribute("data-title") !== translated) {{
          btn.setAttribute("data-title", translated);
        }}
        if (btn.getAttribute("aria-label") !== translated) {{
          btn.setAttribute("aria-label", translated);
        }}
      }} else if (rawTitle && !rawAria) {{
        btn.setAttribute("aria-label", rawTitle);
      }}
    }}
  }}

  function handleResidualStreamlitChrome(parentDoc) {{
    if (!parentDoc || !parentDoc.querySelectorAll) return;

    // 1. Localize "Skip to main content" link when present, or ensure its language is accurate.
    const links = parentDoc.querySelectorAll("a");
    for (const link of links) {{
      const text = (link.textContent || "").trim();
      const translated = CHROME_TRANSLATIONS[text];
      if (translated) {{
        link.textContent = translated;
        link.setAttribute("aria-label", translated);
        link.removeAttribute("lang");
      }}
    }}

    // 2. Mark residual untranslated Streamlit framework chrome with lang="en" (WCAG 3.1.2 / H58).
    const chromeSelectors = [
      '[data-testid="stToolbar"]',
      '[data-testid="stMainMenu"]',
      '[data-testid="stAppDeployButton"]',
      '[data-testid="stStatusWidget"]',
      '[data-testid="stElementToolbar"]'
    ];
    for (const sel of chromeSelectors) {{
      const nodes = parentDoc.querySelectorAll(sel);
      for (const node of nodes) {{
        if (!node.getAttribute("lang")) {{
          node.setAttribute("lang", "en");
        }}
      }}
    }}

    // Mark individual untranslated Streamlit control buttons/links (e.g., sidebar toggle, heading anchors) if still English.
    const controlSelectors = [
      '[data-testid="stSidebarCollapseButton"] button',
      '[data-testid="collapsedControl"] button',
      '[data-testid="stExpandSidebarButton"]',
      '[data-testid="stExpandSidebarButton"] button',
      'button[aria-label="Collapse sidebar"]',
      'button[aria-label="Expand sidebar"]',
      'a[aria-label="Link to heading"]'
    ];
    const controlElements = parentDoc.querySelectorAll(controlSelectors.join(", "));
    for (const el of controlElements) {{
      const label = (el.getAttribute("aria-label") || el.getAttribute("title") || "").trim();
      if (label && /^[A-Za-z0-9\\s.,:;!?()/-]+$/.test(label) && !el.getAttribute("lang")) {{
        el.setAttribute("lang", "en");
      }}
    }}
  }}

  function applyA11y(parentWin, parentDoc) {{
    if (parentDoc.documentElement.lang !== TARGET_LANG) {{
      parentDoc.documentElement.lang = TARGET_LANG;
    }}
    registerPlotlyLocale(parentWin);
    localizePlotlyModebars(parentDoc);
    handleResidualStreamlitChrome(parentDoc);
  }}

  hideOwnFrame();

  try {{
    const parentWin = window.parent;
    const parentDoc = parentWin && parentWin.document;
    if (!parentDoc || !parentDoc.documentElement) return;

    applyA11y(parentWin, parentDoc);

    if (!parentWin.__cndcA11yObserver && typeof MutationObserver === "function") {{
      let scheduled = false;
      const runPass = function () {{
        scheduled = false;
        applyA11y(parentWin, parentDoc);
      }};
      const observer = new MutationObserver(function () {{
        if (!scheduled) {{
          scheduled = true;
          (parentWin.requestAnimationFrame || setTimeout)(runPass, 0);
        }}
      }});
      if (parentDoc.body) {{
        observer.observe(parentDoc.body, {{
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: ["data-title", "aria-label"]
        }});
      }}
      parentWin.__cndcA11yObserver = observer;
    }}
  }} catch (_) {{
    // Fail silently under strict cross-origin framing or CSP restrictions.
  }}
}})();
</script>
</body>
</html>"""


def configure_spanish_page_language(lang: str = "es") -> None:
    """Set the parent HTML document language to Spanish and enable Spanish chart/chrome a11y.

    Uses a zero-height `streamlit.components.v1.html` bootstrapper that hides its iframe
    container from visual layout, keyboard focus, and screen reader navigation.
    """
    components.html(_build_a11y_bootstrap_html(lang=lang), height=0)


def ensure_spanish_plotly_locale() -> None:
    """Ensure bundled Spanish Plotly locale and modebar localization are active."""
    configure_spanish_page_language(lang="es")
