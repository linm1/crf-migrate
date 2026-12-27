"""CRF-Migrate Streamlit application entry point."""
from base64 import b64encode
from functools import lru_cache
import html
from pathlib import Path
import re

import streamlit as st
from pydantic import ValidationError

from src.profile_loader import list_profiles, load_profile
from src.rule_engine import RuleEngine
from src.session import Session
from ui.phase1_review import render_phase1
from ui.phase2_review import render_phase2
from ui.phase3_review import render_phase3
from ui.phase4_review import render_phase4
from ui.profile_editor import render_profile_editor
from ui.settings import is_settings_open, load_saved_theme, render_settings_button, render_settings_drawer
from ui.theme import inject_theme

PROFILES_DIR, SESSION_BASE = Path(__file__).parent / "profiles", Path(__file__).parent / "sessions"
CLEARABLE_STATE_KEYS = [
    "annotations", "fields", "matches", "qc_report", "source_pdf_path", "target_pdf_path",
    "output_pdf_path", "phases_complete", "current_page", "p1_page", "p2_page", "p3_page",
    "p3_filter_type", "p3_filter_status", "_p3_drawer_id", "_p3_drawer_selected",
    "sidebar_workspace", "arrows", "arrow_matches", "source_fields", "source_pdf_name", "target_pdf_name",
]
_SAFE_SESSION_NAME = re.compile(r"^session_[\w\-]+$")
_SESSION_ARTIFACTS = (
    ("annotations", "load_annotations", [], (FileNotFoundError,)),
    ("fields", "load_fields", [], (FileNotFoundError,)),
    ("matches", "load_matches", [], (FileNotFoundError,)),
    ("qc_report", "load_qc_report", None, (FileNotFoundError,)),
    ("arrows", "load_arrows", [], (FileNotFoundError, ValidationError)),
    ("arrow_matches", "load_arrow_matches", [], (FileNotFoundError, ValidationError)),
)

st.set_page_config(page_title="CRF-Migrate", page_icon="assets/icon.png", layout="wide", initial_sidebar_state="auto")
load_saved_theme()
inject_theme()


@lru_cache(maxsize=1)
def _icon_b64() -> str:
    return b64encode((Path(__file__).parent / "assets" / "icon.png").read_bytes()).decode("ascii")


def _load_session_into_state(sess: Session) -> None:
    st.session_state["session"], ws = sess, sess.workspace
    for key, method, default, exc_types in _SESSION_ARTIFACTS:
        try:
            st.session_state[key] = getattr(sess, method)()
        except exc_types:
            st.session_state[key] = default
    for key, fname in (("source_pdf_path", "source_acrf.pdf"), ("target_pdf_path", "target_crf.pdf"), ("output_pdf_path", "output_acrf.pdf")):
        p = ws / fname
        st.session_state[key] = p if p.exists() else None
    st.session_state["phases_complete"] = {1: (ws / "annotations.json").exists(), 2: (ws / "fields.json").exists(), 3: (ws / "matches.json").exists(), 4: (ws / "output_acrf.pdf").exists()}


def _switch_to_session(sess: Session, reset_page: bool = False) -> None:
    for k in CLEARABLE_STATE_KEYS:
        st.session_state.pop(k, None)
    _load_session_into_state(sess)
    st.session_state["current_page"] = "Profile Editor" if reset_page else st.session_state.get("current_page", "Profile Editor")


def _init_session_state() -> None:
    if "session" not in st.session_state:
        SESSION_BASE.mkdir(parents=True, exist_ok=True)
        _load_session_into_state(Session.latest(SESSION_BASE) or Session(SESSION_BASE))
    st.session_state.setdefault("current_page", "Profile Editor")
    if "profile" not in st.session_state and (profiles := list_profiles(PROFILES_DIR)):
        st.session_state["profile_name"] = profiles[0]
        try:
            prof = load_profile(PROFILES_DIR / f"{profiles[0]}.yaml", PROFILES_DIR)
            st.session_state["profile"], st.session_state["rule_engine"] = prof, RuleEngine(prof)
        except Exception:
            pass


def _render_sidebar() -> None:
    with st.sidebar:
        if is_settings_open():
            render_settings_drawer(SESSION_BASE)
            return
        with st.container(key="brand_row", horizontal=True, vertical_alignment="center"):
            st.markdown(f'<div class="ui-brand"><img src="data:image/png;base64,{_icon_b64()}" alt="" /><span>CRF-MIGRATE</span></div>', unsafe_allow_html=True)
            render_settings_button()
        st.divider()
        phases, current = st.session_state.get("phases_complete", {}), st.session_state.get("current_page", "Profile Editor")
        for name, enabled in (
            ("Profile Editor", True), ("Phase 1: Extract Annotations", True),
            ("Phase 2: Extract Fields", phases.get(1, False)),
            ("Phase 3: Match", phases.get(1, False) and phases.get(2, False)),
            ("Phase 4: Output", phases.get(3, False)),
        ):
            if st.button(name, key=f"nav_{name}", disabled=not enabled, use_container_width=True, type="primary" if name == current else "secondary"):
                st.session_state["current_page"] = name
                st.rerun()
        st.divider()
        if profiles := list_profiles(PROFILES_DIR):
            cur = st.session_state.get("profile_name", profiles[0])
            if cur not in profiles:
                cur = st.session_state["profile_name"] = profiles[0]
            st.markdown(f'<p class="pe-sidebar-label">ACTIVE PROFILE</p><p class="pe-sidebar-current">{html.escape(cur)}</p>', unsafe_allow_html=True)
            with st.popover("Change", use_container_width=True):
                for p in profiles:
                    if st.button(p, key=f"prof_pick_{p}", use_container_width=True, type="primary" if p == cur else "secondary"):
                        if p != cur:
                            try:
                                prof = load_profile(PROFILES_DIR / f"{p}.yaml", PROFILES_DIR)
                                st.session_state["profile"], st.session_state["profile_name"], st.session_state["rule_engine"] = prof, p, RuleEngine(prof)
                                st.session_state.pop("draft_profile_data", None)
                            except Exception as exc:
                                st.error(f"Failed to load profile: {exc}")
                        st.rerun()
        st.divider()
        st.markdown('<p class="pe-sidebar-label">WORKSPACE</p>', unsafe_allow_html=True)
        if not (all_sessions := Session.list_sessions(SESSION_BASE)):
            return
        cur_name = st.session_state["session"].workspace.name if st.session_state.get("session") else None
        st.markdown(f'<p class="pe-sidebar-current">{html.escape((cur_name or all_sessions[0]).removeprefix("session_"))}</p>', unsafe_allow_html=True)
        with st.popover("Change", use_container_width=True):
            if st.button("+ New Session", key="ws_new_session", use_container_width=True, type="primary"):
                SESSION_BASE.mkdir(parents=True, exist_ok=True)
                _switch_to_session(Session(SESSION_BASE), True)
                st.rerun()
            st.divider()
            for ws in all_sessions:
                _render_session_row(ws, all_sessions, cur_name)


def _render_session_row(ws: str, all_sessions: list[str], cur_name: str | None) -> None:
    rk, dk = f"ws_rename_{ws}", f"ws_delete_confirm_{ws}"
    if st.session_state.get(rk):
        suffix = st.text_input("New name", value=ws.removeprefix("session_"), key=f"ws_rename_input_{ws}", label_visibility="collapsed", placeholder="e.g. trial_v2")
        c1, c2 = st.columns(2)
        if c1.button("Save", key=f"ws_rename_save_{ws}", use_container_width=True, type="primary"):
            new_name = f"session_{suffix.strip()}"
            if _SAFE_SESSION_NAME.match(new_name) and len(new_name) <= 64 and (new_name == ws or new_name not in all_sessions):
                new_path = Session.rename(SESSION_BASE / ws, new_name)
                if ws == cur_name:
                    _load_session_into_state(Session.open(new_path))
                st.session_state.pop(rk, None)
                st.rerun()
            st.error("Invalid or duplicate name.")
        if c2.button("Cancel", key=f"ws_rename_cancel_{ws}", use_container_width=True):
            st.session_state.pop(rk, None)
            st.rerun()
    elif st.session_state.get(dk):
        st.warning(f"Delete **{ws.removeprefix('session_')}**?", icon="⚠️")
        c1, c2 = st.columns(2)
        if c1.button("Delete", key=f"ws_del_confirm_{ws}", use_container_width=True, type="primary"):
            rem = [s for s in all_sessions if s != ws]
            if ws == cur_name:
                _switch_to_session(Session.open(SESSION_BASE / rem[0]) if rem else Session(SESSION_BASE))
            Session.delete(SESSION_BASE / ws)
            st.session_state.pop(dk, None)
            st.rerun()
        if c2.button("Cancel", key=f"ws_del_cancel_{ws}", use_container_width=True):
            st.session_state.pop(dk, None)
            st.rerun()
    else:
        c1, c2, c3 = st.columns([6, 0.5, 0.5])
        if c1.button(ws.removeprefix("session_"), key=f"ws_pick_{ws}", use_container_width=True, type="primary" if ws == cur_name else "secondary"):
            if ws != cur_name:
                _switch_to_session(Session.open(SESSION_BASE / ws))
            st.rerun()
        if c2.button("Rename session", key=f"ws_rename_btn_{ws}", use_container_width=True):
            st.session_state[rk] = True
            st.rerun()
        if c3.button("Delete session", key=f"ws_del_btn_{ws}", use_container_width=True):
            st.session_state[dk] = True
            st.rerun()


def main() -> None:
    _init_session_state()
    _render_sidebar()
    match st.session_state.get("current_page", "Profile Editor"):
        case "Phase 1: Extract Annotations": render_phase1(PROFILES_DIR)
        case "Phase 2: Extract Fields": render_phase2(PROFILES_DIR)
        case "Phase 3: Match": render_phase3()
        case "Phase 4: Output": render_phase4()
        case _: render_profile_editor(PROFILES_DIR)


main()
