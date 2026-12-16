"""
Centralized WCAG 2.2-verified dark-theme tokens and Plotly chart palettes.

Every normal text pairing satisfies WCAG 2.2 SC 1.4.3 (>= 4.5:1), and every
UI accent, chart series line, and bar fill satisfies WCAG 2.2 SC 1.4.11
(>= 3.0:1) against adjacent dark surfaces.
"""

# --- Dark-theme surface backgrounds ---
BG_PRIMARY = "#0F1116"      # Streamlit backgroundColor
BG_SECONDARY = "#161B22"    # Streamlit secondaryBackgroundColor (sidebar)
PLOT_BG_HEX = "#0E1117"     # Effective dark plot background for contrast checks
PLOT_BG_RGBA = "rgba(14,17,23,0.7)"
GRID_COLOR = "#222733"

# --- Primary interactive accent ---
# 5.67:1 with #FFFFFF, 4.80:1 with #E6EDF3, 3.33:1 on #0F1116, 3.05:1 on #161B22
PRIMARY_COLOR = "#0B6E99"

# --- Text tokens ---
TEXT_PRIMARY = "#E6EDF3"    # 15.99:1 on #0E1117, 15.98:1 on #0F1116
TEXT_WHITE = "#FFFFFF"      # 18.88:1 on #0E1117, 5.67:1 on #0B6E99
TEXT_LEGEND = "#CCCCCC"     # 12.01:1 on #0E1117

# --- Six-color qualitative chart palette (all > 6.5:1 on #0E1117) ---
# Series 4 uses #C084FC (7.15:1) instead of #5F27CD (2.39:1).
QUALITATIVE_PALETTE = (
    "#00D2D3",  # 10.04:1
    "#FF9F43",  # 9.26:1
    "#54A0FF",  # 7.06:1
    "#C084FC",  # 7.15:1
    "#FF6B6B",  # 6.81:1
    "#10AC84",  # 6.53:1
)

# --- Dark-safe sequential bar scale (4.60:1 to 12.89:1 on #0E1117) ---
SEQUENTIAL_BAR_SCALE = (
    "#2E86AB",  # 4.60:1
    "#1E9E9E",  # 5.80:1
    "#2BB673",  # 7.24:1
    "#8ED081",  # 10.34:1
    "#F4D35E",  # 12.89:1
)

# --- Semantic chart series aliases ---
COLOR_DEMANDA = QUALITATIVE_PALETTE[0]
COLOR_TEMPERATURA = QUALITATIVE_PALETTE[1]
COLOR_CAPACIDAD = QUALITATIVE_PALETTE[4]
