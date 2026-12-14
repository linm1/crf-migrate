"""Reusable animated loader component for CRF-Migrate."""
from typing import Any

# (delay, points, fill, base_opacity, mid_opacity) — bottom, middle, top layers
_LOADER_LAYERS = (
    ("0.2s", "27,34 87,34 77,78 17,78", "#FF9800", "0.92", "0.69"),
    ("0.1s", "21,21 81,21 71,65 11,65", "#B5135A", "0.90", "0.68"),
    ("0s",   "15,8 75,8 65,52 5,52",   "#E91E8C", "0.95", "0.71"),
)

_SPLINE_ARGS = (
    'keyTimes="0; 0.3; 0.6; 1" dur="1.2s" repeatCount="indefinite" '
    'calcMode="spline" keySplines="0.5,-0.1,0.5,1.1; 0.5,-0.1,0.5,1.1; 0,0,1,1"'
)


def _render_layer(delay: str, points: str, fill: str, op: str, mid_op: str) -> str:
    return (
        f'<g><animateTransform attributeName="transform" type="translate" '
        f'values="0,0; 0,-8; 0,0; 0,0" begin="{delay}" {_SPLINE_ARGS}/>'
        f'<polygon points="{points}" fill="{fill}" fill-opacity="{op}">'
        f'<animate attributeName="fill-opacity" values="{op}; {mid_op}; {op}; {op}" '
        f'begin="{delay}" {_SPLINE_ARGS}/></polygon></g>'
    )


def loader_html(message: str = "Processing…") -> str:
    """Return the full HTML string for the animated Stacked Pages loader."""
    layers = "".join(_render_layer(*layer) for layer in _LOADER_LAYERS)
    return (
        '<div class="crf-loader-wrap">'
        "<style>"
        ".crf-loader-wrap{display:flex;flex-direction:column;align-items:center;"
        "justify-content:center;padding:32px 0 24px}"
        ".crf-loader-svg{overflow:visible}"
        ".crf-loader-label{margin-top:16px;font-size:12px;font-weight:400;"
        "color:var(--taste-ink-soft);letter-spacing:0.5px;text-transform:uppercase}"
        "</style>"
        '<svg class="crf-loader-svg" width="90" height="90" viewBox="0 0 90 90" '
        f'xmlns="http://www.w3.org/2000/svg">{layers}</svg>'
        f'<div class="crf-loader-label">{message}</div>'
        "</div>"
    )


def show_loader(placeholder: Any, message: str = "Processing…") -> None:
    """Render the animated Stacked Pages loader into a Streamlit empty placeholder."""
    placeholder.html(loader_html(message))


def clear_loader(placeholder: Any) -> None:
    """Clear the animated loader from the given Streamlit placeholder."""
    placeholder.empty()
