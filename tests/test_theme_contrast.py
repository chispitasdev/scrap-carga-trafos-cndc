"""WCAG 2.2 contrast regression tests for Streamlit theme and Plotly chart palettes."""

from pathlib import Path
import sys
import tomllib

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.ui import charts, theme  # noqa: E402

STREAMLIT_CONFIG_PATH = REPO_ROOT / ".streamlit" / "config.toml"

# WCAG 2.2 Level AA minimum contrast ratios
WCAG_TEXT_AA = 4.5          # SC 1.4.3 Contrast (Minimum) — normal text (G18)
WCAG_NON_TEXT_AA = 3.0      # SC 1.4.11 Non-text Contrast — UI & graphics (G207/G209)


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Convert a #RRGGBB hex string to an (R, G, B) integer tuple."""
    cleaned = hex_color.strip().lstrip("#")
    assert len(cleaned) == 6, f"Expected 6-digit hex color, got {hex_color!r}"
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.2 relative luminance for an sRGB #RRGGBB color."""
    r, g, b = (channel / 255.0 for channel in hex_to_rgb(hex_color))

    def linearize(channel: float) -> float:
        if channel <= 0.04045:
            return channel / 12.92
        return ((channel + 0.055) / 1.055) ** 2.4

    return 0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b)


def contrast_ratio(color_a: str, color_b: str) -> float:
    """Compute WCAG 2.2 contrast ratio between two #RRGGBB colors."""
    lum_a = relative_luminance(color_a)
    lum_b = relative_luminance(color_b)
    lighter = max(lum_a, lum_b)
    darker = min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


def interpolate_scale(scale: tuple[str, ...] | list[str], steps: int) -> list[str]:
    """Sample `steps` evenly spaced hex colors along a piecewise-linear RGB scale."""
    if steps <= 1:
        return [scale[0]]
    rgb_stops = [hex_to_rgb(c) for c in scale]
    segments = len(rgb_stops) - 1
    sampled = []
    for i in range(steps):
        t = i / (steps - 1)
        pos = t * segments
        idx = min(int(pos), segments - 1)
        frac = pos - idx
        c0 = rgb_stops[idx]
        c1 = rgb_stops[idx + 1]
        r = round(c0[0] + (c1[0] - c0[0]) * frac)
        g = round(c0[1] + (c1[1] - c0[1]) * frac)
        b = round(c0[2] + (c1[2] - c0[2]) * frac)
        sampled.append(f"#{r:02X}{g:02X}{b:02X}")
    return sampled


@pytest.fixture(scope="module")
def streamlit_theme() -> dict:
    with STREAMLIT_CONFIG_PATH.open("rb") as fp:
        config = tomllib.load(fp)
    return config["theme"]


def test_streamlit_config_matches_theme_tokens(streamlit_theme: dict) -> None:
    """Ensure .streamlit/config.toml stays synchronized with src/ui/theme.py."""
    assert streamlit_theme["primaryColor"].upper() == theme.PRIMARY_COLOR.upper()
    assert streamlit_theme["backgroundColor"].upper() == theme.BG_PRIMARY.upper()
    assert (
        streamlit_theme["secondaryBackgroundColor"].upper()
        == theme.BG_SECONDARY.upper()
    )
    assert streamlit_theme["textColor"].upper() == theme.TEXT_PRIMARY.upper()


def test_primary_color_wcag_text_and_surface_contrast(streamlit_theme: dict) -> None:
    """SC 1.4.3 (>= 4.5:1) with chip/button text and SC 1.4.11 (>= 3.0:1) on dark surfaces."""
    primary = streamlit_theme["primaryColor"]
    bg_primary = streamlit_theme["backgroundColor"]
    bg_secondary = streamlit_theme["secondaryBackgroundColor"]
    text_primary = streamlit_theme["textColor"]

    assert primary.upper() == "#0B6E99"

    # Normal text contrast on primary controls and multiselect chips
    assert contrast_ratio(theme.TEXT_WHITE, primary) >= WCAG_TEXT_AA
    assert contrast_ratio(text_primary, primary) >= WCAG_TEXT_AA

    # Non-text UI component contrast against primary and sidebar backgrounds
    assert contrast_ratio(primary, bg_primary) >= WCAG_NON_TEXT_AA
    assert contrast_ratio(primary, bg_secondary) >= WCAG_NON_TEXT_AA


def test_text_tokens_wcag_contrast_against_dark_surfaces(
    streamlit_theme: dict,
) -> None:
    """All light text tokens satisfy SC 1.4.3 (>= 4.5:1) against dark backgrounds."""
    surfaces = [
        streamlit_theme["backgroundColor"],
        streamlit_theme["secondaryBackgroundColor"],
        theme.PLOT_BG_HEX,
    ]
    text_tokens = [
        streamlit_theme["textColor"],
        theme.TEXT_WHITE,
        theme.TEXT_LEGEND,
    ]
    for text_color in text_tokens:
        for surface in surfaces:
            ratio = contrast_ratio(text_color, surface)
            assert ratio >= WCAG_TEXT_AA, (
                f"Text {text_color} on {surface} has contrast {ratio:.2f}:1 (< {WCAG_TEXT_AA}:1)"
            )


def test_qualitative_palette_wcag_contrast() -> None:
    """All 6 qualitative comparison series satisfy SC 1.4.11 and exceed 6.5:1 on #0E1117."""
    assert len(theme.QUALITATIVE_PALETTE) == 6
    assert theme.QUALITATIVE_PALETTE[3].upper() == "#C084FC"

    for idx, color in enumerate(theme.QUALITATIVE_PALETTE, start=1):
        ratio_plot = contrast_ratio(color, theme.PLOT_BG_HEX)
        ratio_bg = contrast_ratio(color, theme.BG_PRIMARY)
        assert ratio_plot >= WCAG_NON_TEXT_AA, (
            f"Series {idx} ({color}) on {theme.PLOT_BG_HEX} failed SC 1.4.11: {ratio_plot:.2f}:1"
        )
        assert ratio_plot > 6.5, (
            f"Series {idx} ({color}) on {theme.PLOT_BG_HEX} below 6.5:1: {ratio_plot:.2f}:1"
        )
        assert ratio_bg >= WCAG_NON_TEXT_AA


def test_sequential_bar_scale_wcag_contrast() -> None:
    """All sequential bar scale stops and 10 interpolated Top-10 bars satisfy SC 1.4.11 (>= 4.60:1)."""
    assert list(theme.SEQUENTIAL_BAR_SCALE) == [
        "#2E86AB",
        "#1E9E9E",
        "#2BB673",
        "#8ED081",
        "#F4D35E",
    ]

    for color in theme.SEQUENTIAL_BAR_SCALE:
        ratio = contrast_ratio(color, theme.PLOT_BG_HEX)
        assert ratio >= WCAG_NON_TEXT_AA
        assert ratio >= 4.59, f"Stop {color} on {theme.PLOT_BG_HEX} is {ratio:.2f}:1"

    for bar_idx, color in enumerate(
        interpolate_scale(theme.SEQUENTIAL_BAR_SCALE, 10), start=1
    ):
        ratio = contrast_ratio(color, theme.PLOT_BG_HEX)
        assert ratio >= WCAG_NON_TEXT_AA, (
            f"Interpolated bar {bar_idx} ({color}) failed SC 1.4.11: {ratio:.2f}:1"
        )
        assert ratio >= 4.59, (
            f"Interpolated bar {bar_idx} ({color}) on {theme.PLOT_BG_HEX} is {ratio:.2f}:1"
        )


def test_crear_grafico_comparativo_uses_theme_palette() -> None:
    """crear_grafico_comparativo uses QUALITATIVE_PALETTE with #C084FC for series 4."""
    timestamps = pd.date_range("2026-01-01", periods=5, freq="h")
    datos = {
        f"SE_{i}": pd.DataFrame({"Timestamp": timestamps, "MW": [10 + i] * 5})
        for i in range(1, 7)
    }

    fig = charts.crear_grafico_comparativo(datos)
    assert fig is not None
    assert len(fig.data) == 6

    actual_colors = [trace.line.color.upper() for trace in fig.data]
    expected_colors = [c.upper() for c in theme.QUALITATIVE_PALETTE]
    assert actual_colors == expected_colors
    assert actual_colors[3] == "#C084FC"


def test_crear_grafico_top_subestaciones_scale_and_outside_labels() -> None:
    """crear_grafico_top_subestaciones uses dark-safe scale and unclipped outside labels."""
    df_resumen = pd.DataFrame(
        {
            "Subestacion": [f"Subestacion_{i}" for i in range(1, 11)],
            "Pico_Historico_MW": [float(i * 15.5) for i in range(1, 11)],
        }
    )

    fig = charts.crear_grafico_top_subestaciones(df_resumen, top_n=10)
    assert fig is not None

    scale_colors = [color.upper() for _, color in fig.layout.coloraxis.colorscale]
    assert scale_colors == [c.upper() for c in theme.SEQUENTIAL_BAR_SCALE]

    trace = fig.data[0]
    assert trace.textposition == "outside"
    assert trace.cliponaxis is False
    assert trace.textfont.color.upper() == theme.TEXT_PRIMARY.upper()

    max_val = df_resumen["Pico_Historico_MW"].max()
    x_range = fig.layout.xaxis.range
    assert x_range is not None
    assert x_range[0] == 0
    assert x_range[1] > max_val
