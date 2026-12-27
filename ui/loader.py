"""Animated SVG Stacked Pages loader component."""
from typing import Any

_LAYERS = (
    ("27,34 87,34 77,78 17,78", "#FF9800", "0.92", "0.69", "0.2s"),
    ("21,21 81,21 71,65 11,65", "#B5135A", "0.90", "0.68", "0.1s"),
    ("15,8 75,8 65,52 5,52", "#E91E8C", "0.95", "0.71", "0s"),
)
_SPLINE = 'keyTimes="0; 0.3; 0.6; 1" dur="1.2s" repeatCount="indefinite" calcMode="spline" keySplines="0.5,-0.1,0.5,1.1; 0.5,-0.1,0.5,1.1; 0,0,1,1"'


def loader_html(message: str = "Processing…") -> str:
    """Return HTML string for the animated Stacked Pages SVG loader."""
    groups = "".join(
        f'<g><animateTransform attributeName="transform" type="translate" values="0,0; 0,-8; 0,0; 0,0" '
        f'begin="{delay}" {_SPLINE} />'
        f'<polygon points="{pts}" fill="{color}" fill-opacity="{hi}">'
        f'<animate attributeName="fill-opacity" values="{hi}; {lo}; {hi}; {hi}" '
        f'begin="{delay}" {_SPLINE} /></polygon></g>'
        for pts, color, hi, lo, delay in _LAYERS
    )
    return (
        '<div class="crf-loader-wrap"><style>'
        '.crf-loader-wrap{display:flex;flex-direction:column;align-items:center;justify-content:center;padding:32px 0 24px}'
        '.crf-loader-svg{overflow:visible}'
        '.crf-loader-label{margin-top:16px;font-size:12px;font-weight:400;color:var(--taste-ink-soft);'
        'letter-spacing:0.5px;text-transform:uppercase}</style>'
        f'<svg class="crf-loader-svg" width="90" height="90" viewBox="0 0 90 90" xmlns="http://www.w3.org/2000/svg">{groups}</svg>'
        f'<div class="crf-loader-label">{message}</div></div>'
    )


def show_loader(placeholder: Any, message: str = "Processing…") -> None:
    placeholder.html(loader_html(message))


def clear_loader(placeholder: Any) -> None:
    placeholder.empty()
