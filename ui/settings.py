"""Sidebar settings drawer for theme, data folder, and app info."""
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import streamlit as st

from src.preferences import Preferences, load_preferences, save_preferences
from ui.theme import THEMES, current_theme

_OPEN_KEY, _PICK_KEY, _SAVE_FAILED_KEY = "ui_settings_open", "ui_theme_pick", "ui_prefs_save_failed"


def load_saved_theme() -> None:
    if "ui_theme" not in st.session_state:
        st.session_state["ui_theme"] = load_preferences().theme


def render_settings_button() -> None:
    st.button("Settings", key="ui_settings_gear", help="Settings", on_click=_set_open, args=(True,))


def render_settings_drawer(sessions_dir: Path) -> None:
    with st.container(key="settings_head", horizontal=True, vertical_alignment="center"):
        st.button("Back to navigation", key="ui_settings_back", help="Back to navigation", on_click=_set_open, args=(False,))
        st.markdown('<p class="ui-drawer-title" role="heading" aria-level="2">Settings</p>', unsafe_allow_html=True)
    st.session_state.setdefault(_PICK_KEY, current_theme())
    st.segmented_control("Theme", THEMES, key=_PICK_KEY, format_func=str.capitalize, on_change=_on_theme_pick)
    theme = current_theme()
    caption = (
        theme.capitalize() if theme != "system"
        else 'System · follows this device, now <span class="ui-os-light">light</span><span class="ui-os-dark">dark</span>'
    )
    _note(caption)
    if st.session_state.get(_SAVE_FAILED_KEY):
        _note("Could not save this choice; it applies until you close the app.")
    st.divider()
    st.markdown('<p class="pe-sidebar-label">DATA FOLDER</p>', unsafe_allow_html=True)
    st.markdown(f'<code class="ui-path">{breakable_path(sessions_dir.resolve())}</code>', unsafe_allow_html=True)
    _note("Workspaces and their PDFs are saved here. They stay on this computer.")
    st.divider()
    st.markdown('<p class="pe-sidebar-label">ABOUT</p>', unsafe_allow_html=True)
    _note(f"CRF-Migrate {app_version()} · Streamlit {st.__version__}")


def breakable_path(path: Path) -> str:
    """Escape path punctuation as numeric HTML entities and add <wbr> after separators."""
    return "".join(
        (ch if ch.isalnum() or ch in " .-" else f"&#{ord(ch)};") + ("<wbr>" if ch in "\\/" else "")
        for ch in str(path)
    )


@lru_cache(maxsize=1)
def app_version() -> str:
    try:
        return version("crf-migrate")
    except PackageNotFoundError:
        return "unknown"


def _set_open(is_open: bool) -> None:
    st.session_state[_OPEN_KEY] = is_open


def is_settings_open() -> bool:
    return bool(st.session_state.get(_OPEN_KEY))


def _note(inner_html: str) -> None:
    st.markdown(f'<p class="ui-drawer-note">{inner_html}</p>', unsafe_allow_html=True)


def _on_theme_pick() -> None:
    picked = st.session_state[_PICK_KEY]
    if picked is None:
        st.session_state[_PICK_KEY] = current_theme()
        return
    st.session_state["ui_theme"] = picked
    try:
        save_preferences(Preferences(theme=picked))
        st.session_state[_SAVE_FAILED_KEY] = False
    except OSError:
        st.session_state[_SAVE_FAILED_KEY] = True
