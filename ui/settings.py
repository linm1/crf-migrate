"""Sidebar settings: a gear in the brand row swaps the sidebar for a settings drawer."""
import tomllib
from functools import lru_cache
from pathlib import Path

import streamlit as st

from src.preferences import Preferences, load_preferences, save_preferences
from ui.theme import THEMES, current_theme

_OPEN_KEY = "ui_settings_open"
_PICK_KEY = "ui_theme_pick"
_SAVE_FAILED_KEY = "ui_prefs_save_failed"
# The visible label is the icon; the word stays for screen readers (hidden by CSS in ui/theme.py).
_THEME_LABELS = {
    "light": ":material/light_mode: Light",
    "dark": ":material/dark_mode: Dark",
    "system": ":material/computer: System",
}
_PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def load_saved_theme() -> None:
    """Seed this browser session's theme from the preferences file, before the theme CSS is injected."""
    if "ui_theme" not in st.session_state:
        st.session_state["ui_theme"] = load_preferences().theme


def render_settings_button() -> None:
    """Gear button for the brand row; opens the drawer."""
    st.button("Settings", key="ui_settings_gear", icon=":material/settings:", help="Settings",
              on_click=_set_open, args=(True,))


def render_settings_drawer(sessions_dir: Path) -> None:
    """Settings view that replaces the sidebar navigation until Back is pressed."""
    with st.container(key="settings_head", horizontal=True, vertical_alignment="center"):
        st.button("Back to navigation", key="ui_settings_back", icon=":material/arrow_back:",
                  help="Back to navigation", on_click=_set_open, args=(False,))
        st.markdown('<p class="ui-drawer-title" role="heading" aria-level="2">Settings</p>',
                    unsafe_allow_html=True)
    _render_theme_picker()
    st.divider()
    st.markdown('<p class="pe-sidebar-label">DATA FOLDER</p>', unsafe_allow_html=True)
    st.markdown(f'<code class="ui-path">{breakable_path(sessions_dir.resolve())}</code>',
                unsafe_allow_html=True)
    _note("Workspaces and their PDFs are saved here. They stay on this computer.")
    st.divider()
    st.markdown('<p class="pe-sidebar-label">ABOUT</p>', unsafe_allow_html=True)
    _note(f"CRF-Migrate {app_version()} · Streamlit {st.__version__}")


def breakable_path(path: Path) -> str:
    """Path as HTML that wraps after separators rather than mid-name; <wbr> adds nothing to copied text.

    Punctuation goes out as numeric entities so Markdown cannot read a Windows `\\` as an escape
    or an `_` as emphasis, and HTML cannot read `<` or `&` as markup.
    """
    out = []
    for ch in str(path):
        out.append(ch if ch.isalnum() or ch in " .-" else f"&#{ord(ch)};")
        if ch in "\\/":
            out.append("<wbr>")
    return "".join(out)


@lru_cache(maxsize=1)
def app_version() -> str:
    try:
        return tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "unknown"


def _set_open(is_open: bool) -> None:
    st.session_state[_OPEN_KEY] = is_open


def is_settings_open() -> bool:
    return bool(st.session_state.get(_OPEN_KEY))


def _render_theme_picker() -> None:
    if _PICK_KEY not in st.session_state:
        st.session_state[_PICK_KEY] = current_theme()
    st.segmented_control("Theme", THEMES, key=_PICK_KEY, format_func=_THEME_LABELS.__getitem__,
                         on_change=_on_theme_pick)
    _note(_theme_caption(current_theme()))
    if st.session_state.get(_SAVE_FAILED_KEY):
        _note("Could not save this choice; it applies until you close the app.")


def _theme_caption(theme: str) -> str:
    if theme != "system":
        return theme.capitalize()
    # Python cannot see the OS theme; ui/theme.py shows the span that matches prefers-color-scheme.
    return ('System · follows this device, now '
            '<span class="ui-os-light">light</span><span class="ui-os-dark">dark</span>')


def _note(inner_html: str) -> None:
    """Small note aligned with the drawer's labels (st.caption sits 8px further left)."""
    st.markdown(f'<p class="ui-drawer-note">{inner_html}</p>', unsafe_allow_html=True)


def _on_theme_pick() -> None:
    picked = st.session_state[_PICK_KEY]
    if picked is None:  # clicking the selected option clears it; keep exactly one choice
        st.session_state[_PICK_KEY] = current_theme()
        return
    st.session_state["ui_theme"] = picked
    try:
        save_preferences(Preferences(theme=picked))
        st.session_state[_SAVE_FAILED_KEY] = False
    except OSError:
        st.session_state[_SAVE_FAILED_KEY] = True
