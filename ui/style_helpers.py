"""Small CSS helpers for Streamlit UI widgets."""
from __future__ import annotations

from collections.abc import Sequence


def build_centered_icon_button_css(
    *, key_prefixes: Sequence[str], scope_selector: str = "", size_px: int, font_size_px: int, gap_px: int = 0
) -> str:
    """Return CSS that centers icon-only Streamlit button labels."""
    if not key_prefixes:
        raise ValueError("key_prefixes must not be empty")
    scope = f"{scope_selector} " if scope_selector else ""
    btns = ",\n".join(f'{scope}[class*="st-key-{k}"] button' for k in key_prefixes)
    ps = ",\n".join(f'{scope}[class*="st-key-{k}"] button p' for k in key_prefixes)
    gap = (
        "\n" + "\n".join(f'{scope}[class*="st-key-{k}"] button {{ margin-left: {gap_px}px !important; }}' for k in key_prefixes[1:])
        if gap_px and len(key_prefixes) > 1
        else ""
    )
    return (
        f"{btns} {{\n    padding: 0 !important;\n    min-width: {size_px}px !important;\n"
        f"    width: {size_px}px !important;\n    height: {size_px}px !important;\n"
        f"    min-height: {size_px}px !important;\n    text-transform: none !important;\n"
        f"    letter-spacing: 0 !important;\n    font-size: {font_size_px}px !important;\n"
        "    display: flex !important;\n    align-items: center !important;\n"
        "    justify-content: center !important;\n    line-height: 1 !important;\n}\n"
        f"{ps} {{\n    line-height: 1 !important;\n    margin: 0 !important;\n    padding: 0 !important;\n}}{gap}"
    )
