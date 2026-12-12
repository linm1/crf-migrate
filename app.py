"""CRF-Migrate Streamlit application entry point."""
import html
import re
from pathlib import Path

import streamlit as st
from pydantic import ValidationError

from src.profile_loader import list_profiles, load_profile
from src.rule_engine import RuleEngine
from src.session import Session
from ui.phase1_review import render_phase1
from ui.phase2_review import render_phase2
from ui.phase3_review import render_phase3, _inject_page_css as _inject_phase3_css
from ui.phase4_review import _inject_page_css as _inject_phase4_css
from ui.profile_editor import _inject_page_css as _inject_pe_css
from ui.phase4_review import render_phase4
from ui.profile_editor import render_profile_editor
from ui.style_helpers import build_centered_icon_button_css
from ui.theme import inject_theme, render_theme_toggle

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PROFILES_DIR = Path(__file__).parent / "profiles"
SESSION_BASE = Path(__file__).parent / "sessions"

# Keys cleared when switching sessions
CLEARABLE_STATE_KEYS = [
    "annotations", "fields", "matches", "qc_report",
    "source_pdf_path", "target_pdf_path", "output_pdf_path",
    "phases_complete", "current_page",
    "p1_page", "p2_page", "p3_page",
    "p3_filter_type", "p3_filter_status",
    "sidebar_workspace",
    "arrows", "arrow_matches",
]

_WORKSPACE_ICON_BUTTON_CSS = build_centered_icon_button_css(
    key_prefixes=["ws_rename_btn_", "ws_del_btn_"],
    size_px=24,
    font_size_px=12,
    gap_px=6,
)

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="CRF-Migrate",
    page_icon="assets/icon.png",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Design system CSS injection
# ---------------------------------------------------------------------------

st.markdown(
    """
    <style>
    /* Visual styling lives in ui/theme.py; only layout selectors stay here. */
    section[data-testid="stSidebar"] {
        min-width: 260px !important;
        max-width: 260px !important;
        width: 260px !important;
    }
    /* Always show scrollbar so content width stays constant across phases */
    section[data-testid="stMain"] {
        overflow-y: scroll !important;
    }
    /* Sidebar nav: bold text */
    section[data-testid="stSidebar"] .stButton > button p {
        font-weight: 700 !important;
    }

    /* Session row icon buttons (✎ ✕) — Phase 3 style centered icon treatment */
    """
    + _WORKSPACE_ICON_BUTTON_CSS
    + """
    </style>
    """,
    unsafe_allow_html=True,
)

st.markdown(
    """
    <style>
    /* === Topbar CSV buttons — layout only (look comes from ui/theme.py) === */
    /* Scoped to widget key wrappers; does NOT affect the card file uploader in column 1 */
    .st-key-p1_export_btn button,
    .st-key-p2_export_btn button,
    .st-key-p3_export_btn button,
    .st-key-pe_dup button,
    .st-key-pe_imp_toggle button,
    .st-key-pe_save_top button {
        width: 100% !important;
        height: 38px !important;
    }

    /* Import CSV: collapse dropzone, style Browse button identically */
    .stApp .st-key-p1_csv_upload [data-testid="stFileUploaderDropzone"],
    .stApp .st-key-p2_csv_upload [data-testid="stFileUploaderDropzone"],
    .stApp .st-key-p3_csv_upload [data-testid="stFileUploaderDropzone"] {
        border: none !important;
        padding: 0 !important;
        background: transparent !important;
        box-shadow: none !important;
        min-height: unset !important;
        display: flex !important;
        align-items: center !important;
    }
    .st-key-p1_csv_upload [data-testid="stFileUploaderDropzoneInstructions"],
    .st-key-p2_csv_upload [data-testid="stFileUploaderDropzoneInstructions"],
    .st-key-p3_csv_upload [data-testid="stFileUploaderDropzoneInstructions"] {
        display: none !important;
    }
    /* Width: force dropzone, span wrapper, and button to fill column */
    .st-key-p1_csv_upload [data-testid="stFileUploader"],
    .st-key-p2_csv_upload [data-testid="stFileUploader"],
    .st-key-p3_csv_upload [data-testid="stFileUploader"],
    .st-key-p1_csv_upload [data-testid="stFileUploaderDropzone"],
    .st-key-p2_csv_upload [data-testid="stFileUploaderDropzone"],
    .st-key-p3_csv_upload [data-testid="stFileUploaderDropzone"],
    .st-key-p1_csv_upload [data-testid="stFileUploaderDropzone"] > span,
    .st-key-p2_csv_upload [data-testid="stFileUploaderDropzone"] > span,
    .st-key-p3_csv_upload [data-testid="stFileUploaderDropzone"] > span {
        width: 100% !important;
    }
    .stApp .st-key-p1_csv_upload [data-testid="stFileUploaderDropzone"] button,
    .stApp .st-key-p2_csv_upload [data-testid="stFileUploaderDropzone"] button,
    .stApp .st-key-p3_csv_upload [data-testid="stFileUploaderDropzone"] button {
        width: 100% !important;
        padding: 0.25rem 0.75rem !important;
        height: 38px !important;
        /* font-size: 0 below hides the bare "Browse files" text node */
        font-size: 0 !important;
        color: transparent !important;
    }
    .st-key-p1_csv_upload [data-testid="stFileUploaderDropzone"] button:hover,
    .st-key-p2_csv_upload [data-testid="stFileUploaderDropzone"] button:hover,
    .st-key-p3_csv_upload [data-testid="stFileUploaderDropzone"] button:hover {
        background: var(--taste-hov) !important;
    }
    /* Inject "Import CSV" via ::after — button text is a bare text node,
       confirmed via DevTools: <button>Browse files</button> (no child elements).
       span::after doesn't work; button::after does. */
    .st-key-p1_csv_upload [data-testid="stFileUploaderDropzone"] button::after,
    .st-key-p2_csv_upload [data-testid="stFileUploaderDropzone"] button::after,
    .st-key-p3_csv_upload [data-testid="stFileUploaderDropzone"] button::after {
        content: "Import CSV" !important;
        font-size: 14px !important;
        color: var(--taste-ink) !important;
    }
    /* Hide filename badge after upload — keep topbar clean */
    .st-key-p1_csv_upload [data-testid="stFileUploaderFile"],
    .st-key-p2_csv_upload [data-testid="stFileUploaderFile"],
    .st-key-p3_csv_upload [data-testid="stFileUploaderFile"] {
        display: none !important;
    }
    /* Hide label (label_visibility="collapsed" in Python) */
    .st-key-p1_csv_upload label,
    .st-key-p2_csv_upload label,
    .st-key-p3_csv_upload label {
        display: none !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

_inject_phase3_css()
_inject_phase4_css()
_inject_pe_css()
inject_theme()  # last: overrides every legacy rule above with the design tokens

# ---------------------------------------------------------------------------
# Session state initialization
# ---------------------------------------------------------------------------


_SAFE_SESSION_NAME = re.compile(r'^session_[\w\-]+$')


def _valid_session_name(name: str) -> bool:
    return bool(_SAFE_SESSION_NAME.match(name)) and len(name) <= 64


def _load_session_into_state(sess: Session) -> None:
    """Load all artifacts from sess into st.session_state."""
    st.session_state["session"] = sess
    ws = sess.workspace

    try:
        st.session_state["annotations"] = sess.load_annotations()
    except FileNotFoundError:
        st.session_state["annotations"] = []

    try:
        st.session_state["fields"] = sess.load_fields()
    except FileNotFoundError:
        st.session_state["fields"] = []

    try:
        st.session_state["matches"] = sess.load_matches()
    except FileNotFoundError:
        st.session_state["matches"] = []

    try:
        st.session_state["qc_report"] = sess.load_qc_report()
    except FileNotFoundError:
        st.session_state["qc_report"] = None

    try:
        st.session_state["arrows"] = sess.load_arrows()
    except (FileNotFoundError, ValidationError):
        # A ValidationError here means an old-schema arrows.json from an
        # earlier experiment (e.g. a stray file predating a model change) —
        # treat it the same as "absent": re-run Phase 1, don't crash the
        # whole session load.
        st.session_state["arrows"] = []

    try:
        st.session_state["arrow_matches"] = sess.load_arrow_matches()
    except (FileNotFoundError, ValidationError):
        st.session_state["arrow_matches"] = []

    for key, fname in [
        ("source_pdf_path", "source_acrf.pdf"),
        ("target_pdf_path", "target_crf.pdf"),
        ("output_pdf_path", "output_acrf.pdf"),
    ]:
        p = ws / fname
        st.session_state[key] = p if p.exists() else None

    st.session_state["phases_complete"] = {
        1: (ws / "annotations.json").exists(),
        2: (ws / "fields.json").exists(),
        3: (ws / "matches.json").exists(),
        4: (ws / "output_acrf.pdf").exists(),
    }


def _init_session_state() -> None:
    """Initialize all session state keys exactly once per browser session."""
    if "session" not in st.session_state:
        SESSION_BASE.mkdir(parents=True, exist_ok=True)
        sess = Session.latest(SESSION_BASE)
        if sess is None:
            sess = Session(SESSION_BASE)
        _load_session_into_state(sess)

    st.session_state.setdefault("current_page", "Profile Editor")

    if "profile" not in st.session_state:
        profiles = list_profiles(PROFILES_DIR)
        if profiles:
            default_name = profiles[0]
            st.session_state["profile_name"] = default_name
            try:
                profile_path = PROFILES_DIR / f"{default_name}.yaml"
                profile = load_profile(profile_path, PROFILES_DIR)
                st.session_state["profile"] = profile
                st.session_state["rule_engine"] = RuleEngine(profile)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Sidebar navigation
# ---------------------------------------------------------------------------


def _render_sidebar() -> None:
    with st.sidebar:
        import base64
        with open("assets/icon.png", "rb") as _f:
            _icon_b64 = base64.b64encode(_f.read()).decode()
        st.markdown(
            f"""<div class="ui-brand">
            <img src="data:image/png;base64,{_icon_b64}" alt="" />
            <span>CRF-MIGRATE</span><span class="dot" aria-hidden="true"></span>
            </div>""",
            unsafe_allow_html=True,
        )
        render_theme_toggle()
        st.divider()

        phases = st.session_state.get("phases_complete", {})

        pages = [
            ("Profile Editor", True),
            ("Phase 1: Extract Annotations", True),
            ("Phase 2: Extract Fields", phases.get(1, False)),
            ("Phase 3: Match", phases.get(1, False) and phases.get(2, False)),
            ("Phase 4: Output", phases.get(3, False)),
        ]

        current = st.session_state.get("current_page", "Profile Editor")
        for page_name, enabled in pages:
            if st.button(
                page_name,
                key=f"nav_{page_name}",
                disabled=not enabled,
                use_container_width=True,
                type="primary" if page_name == current else "secondary",
            ):
                st.session_state["current_page"] = page_name
                st.rerun()

        st.divider()
        # Profile quick-switch in sidebar
        profiles = list_profiles(PROFILES_DIR)
        if profiles:
            current_profile = st.session_state.get("profile_name", profiles[0])
            if current_profile not in profiles:
                current_profile = profiles[0]
                st.session_state["profile_name"] = profiles[0]
            st.markdown(
                '<p class="pe-sidebar-label">ACTIVE PROFILE</p>',
                unsafe_allow_html=True,
            )
            st.markdown(
                f'<p class="pe-sidebar-current">{html.escape(current_profile)}</p>',
                unsafe_allow_html=True,
            )
            with st.popover("Change", use_container_width=True):
                for p in profiles:
                    if st.button(
                        p,
                        key=f"prof_pick_{p}",
                        use_container_width=True,
                        type="primary" if p == current_profile else "secondary",
                    ):
                        if p != current_profile:
                            try:
                                profile_path = PROFILES_DIR / f"{p}.yaml"
                                profile = load_profile(profile_path, PROFILES_DIR)
                                st.session_state["profile"] = profile
                                st.session_state["profile_name"] = p
                                st.session_state["rule_engine"] = RuleEngine(profile)
                                st.session_state.pop("draft_profile_data", None)
                            except Exception as e:
                                st.error(f"Failed to load profile: {e}")
                        st.rerun()

        st.divider()
        st.markdown(
            '<p class="pe-sidebar-label">WORKSPACE</p>',
            unsafe_allow_html=True,
        )
        all_sessions = Session.list_sessions(SESSION_BASE)
        current_sess = st.session_state.get("session")
        current_name = current_sess.workspace.name if current_sess else None

        if all_sessions:
            _raw_name = current_name or all_sessions[0]
            display_name = _raw_name.removeprefix("session_")
            st.markdown(
                f'<p class="pe-sidebar-current">{html.escape(display_name)}</p>',
                unsafe_allow_html=True,
            )
            with st.popover("Change", use_container_width=True):
                if st.button("+ New Session", key="ws_new_session", use_container_width=True, type="primary"):
                    for k in CLEARABLE_STATE_KEYS:
                        st.session_state.pop(k, None)
                    SESSION_BASE.mkdir(parents=True, exist_ok=True)
                    new_sess = Session(SESSION_BASE)
                    _load_session_into_state(new_sess)
                    st.session_state["current_page"] = "Profile Editor"
                    st.rerun()
                st.divider()
                for ws in all_sessions:
                    rename_key = f"ws_rename_{ws}"
                    del_key = f"ws_delete_confirm_{ws}"

                    if st.session_state.get(rename_key):
                        # Rename mode — show only the human-editable suffix; session_ is auto-prepended on save
                        _PREFIX = "session_"
                        suffix_default = ws[len(_PREFIX):] if ws.startswith(_PREFIX) else ws
                        new_suffix = st.text_input(
                            "New name", value=suffix_default,
                            key=f"ws_rename_input_{ws}",
                            label_visibility="collapsed",
                            placeholder="e.g. trial_v2",
                        )
                        c1, c2 = st.columns(2)
                        if c1.button("Save", key=f"ws_rename_save_{ws}", use_container_width=True, type="primary"):
                            new_name = _PREFIX + new_suffix.strip()
                            if _valid_session_name(new_name) and (new_name == ws or new_name not in all_sessions):
                                old_path = SESSION_BASE / ws
                                new_path = Session.rename(old_path, new_name)
                                if ws == current_name:
                                    _load_session_into_state(Session.open(new_path))
                                st.session_state.pop(rename_key, None)
                                st.rerun()
                            else:
                                st.error("Invalid or duplicate name.")
                        if c2.button("Cancel", key=f"ws_rename_cancel_{ws}", use_container_width=True):
                            st.session_state.pop(rename_key, None)
                            st.rerun()

                    elif st.session_state.get(del_key):
                        # Delete confirm mode
                        st.warning(f"Delete **{ws.removeprefix('session_')}**?", icon="⚠️")
                        c1, c2 = st.columns(2)
                        if c1.button("Delete", key=f"ws_del_confirm_{ws}", use_container_width=True, type="primary"):
                            workspace_path = SESSION_BASE / ws
                            remaining = [s for s in all_sessions if s != ws]
                            if ws == current_name:
                                for k in CLEARABLE_STATE_KEYS:
                                    st.session_state.pop(k, None)
                                if remaining:
                                    _load_session_into_state(Session.open(SESSION_BASE / remaining[0]))
                                else:
                                    new_sess = Session(SESSION_BASE)
                                    _load_session_into_state(new_sess)
                                st.session_state.setdefault("current_page", "Profile Editor")
                            Session.delete(workspace_path)
                            st.session_state.pop(del_key, None)
                            st.rerun()
                        if c2.button("Cancel", key=f"ws_del_cancel_{ws}", use_container_width=True):
                            st.session_state.pop(del_key, None)
                            st.rerun()

                    else:
                        # Normal mode — session name + edit/delete icons
                        c1, c2, c3 = st.columns([6, 0.5, 0.5])
                        if c1.button(ws.removeprefix("session_"), key=f"ws_pick_{ws}", use_container_width=True,
                                     type="primary" if ws == current_name else "secondary"):
                            if ws != current_name:
                                for k in CLEARABLE_STATE_KEYS:
                                    st.session_state.pop(k, None)
                                _load_session_into_state(Session.open(SESSION_BASE / ws))
                                st.session_state.setdefault("current_page", "Profile Editor")
                            st.rerun()
                        if c2.button("✎", key=f"ws_rename_btn_{ws}", use_container_width=True):
                            st.session_state[rename_key] = True
                            st.rerun()
                        if c3.button("✕", key=f"ws_del_btn_{ws}", use_container_width=True):
                            st.session_state[del_key] = True
                            st.rerun()


# ---------------------------------------------------------------------------
# Main routing
# ---------------------------------------------------------------------------


def main() -> None:
    _init_session_state()
    _render_sidebar()

    current_page = st.session_state.get("current_page", "Profile Editor")
    phases = st.session_state.get("phases_complete", {})

    match current_page:
        case "Profile Editor":
            render_profile_editor(PROFILES_DIR)
        case "Phase 1: Extract Annotations":
            render_phase1(PROFILES_DIR)
        case "Phase 2: Extract Fields":
            render_phase2(PROFILES_DIR)
        case "Phase 3: Match":
            render_phase3()
        case "Phase 4: Output":
            render_phase4()
        case _:
            render_profile_editor(PROFILES_DIR)


main()
