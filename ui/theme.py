"""Design system for the Streamlit shell.

The :root token block holds the design tokens (light ground, one yellow accent, mono + serif type).
Injected last in app.py so it overrides the page-scoped legacy CSS (same !important, later wins).
"""
import streamlit as st

THEMES = ("light", "dark")

_FONTS = (
    "@import url('https://fonts.googleapis.com/css2?family=Doto:wght@500;700"
    "&family=Geist+Mono:wght@400;500&family=Instrument+Serif&display=swap');"
)

# Reference :root block, copied unchanged; app-only derived tokens follow in a second rule.
_TOKENS = """
  :root {
    --taste-ground: #f2f2f2;
    --taste-tile: #e3e3e3;
    --taste-raised: #ffffff;
    --taste-ink: #1c1c1c;
    --taste-ink-soft: #606060;
    --taste-ink-faint: #777777;
    --taste-line: #e3e3e3;
    --taste-line-strong: #c8c8c8;
    --taste-accent: #ffc700;
    --taste-alert: #d71921;
    --taste-serif: "Instrument Serif", Georgia, serif;
    --taste-mono: "Geist Mono", ui-monospace, monospace;
    --taste-dot: "Doto", "Geist Mono", monospace;
    --taste-radius: 16px;
    --taste-ease: cubic-bezier(.4, 0, .2, 1);
    --taste-dots: radial-gradient(circle, rgb(200 200 200 / .4) .9px, transparent .9px) 0 0 / 14px 14px;
  }
:root { --taste-hov:#e3e3e3; --taste-pill:#1c1c1c; --taste-pill-ink:#f2f2f2; }
.stApp:has(#ui-theme-dark), body:has(#ui-theme-dark) {
  --taste-ground:#000000; --taste-tile:#323232; --taste-raised:#1c1c1c; --taste-ink:#f2f2f2;
  --taste-ink-soft:#c8c8c8; --taste-ink-faint:#777777; --taste-line:#323232; --taste-line-strong:#484848;
  --taste-hov:#323232; --taste-pill:#f2f2f2; --taste-pill-ink:#1c1c1c;
  --taste-dots:radial-gradient(circle, rgb(72 72 72 / .5) .9px, transparent .9px) 0 0 / 14px 14px;
}
"""

_COMPONENTS = """
/* ground: dot grid, mono body */
.stApp, [data-testid="stAppViewContainer"], .main {
  background: var(--taste-dots), var(--taste-ground) !important; color: var(--taste-ink);
  font-family: var(--taste-mono) !important; font-size: 14px; line-height: 20px;
}
[data-testid="stHeader"] { background: transparent !important; }
.stApp p, .stApp li, .stApp label, .stApp span, .stApp div { font-family: var(--taste-mono); }
.stApp, .stApp p, .stApp li, .stApp label, [data-testid="stMarkdownContainer"] { color: var(--taste-ink); }
.stApp [data-testid="stCaptionContainer"], .stApp small { color: var(--taste-ink-soft) !important; }
.stApp .material-symbols-rounded, .stApp [data-testid="stIconMaterial"] { font-family: "Material Symbols Rounded" !important; }

/* serif display */
.stApp h1 { font: 400 44px/44px var(--taste-serif) !important; text-transform: none; letter-spacing: 0; color: var(--taste-ink); }
.stApp h2, .stApp h3 { font: 400 24px/24px var(--taste-serif) !important; text-transform: none; letter-spacing: 0; color: var(--taste-ink); }
.stApp h4, .stApp h5, .stApp h6 { font: 400 12px/17px var(--taste-mono) !important; text-transform: uppercase; letter-spacing: 0; color: var(--taste-ink-soft); }

/* radii: 16 tiles/frames, 8 controls, full pills; no shadows, no gradients on surfaces */
*, *::before, *::after { box-shadow: none !important; }
.stApp [data-testid="stVerticalBlockBorderWrapper"], .stApp details[data-testid="stExpander"],
.stApp [data-testid="stExpander"] details {
  border: 1px solid var(--taste-line) !important; border-radius: var(--taste-radius) !important;
  background: var(--taste-raised) !important;
}
.stApp [data-testid="stFileUploaderDropzone"], .stApp [data-testid="stDataFrame"] {
  border: 1px solid var(--taste-line) !important; border-radius: var(--taste-radius) !important;
  background: var(--taste-raised) !important;
}
.stApp [data-testid="stMetric"] { background: var(--taste-tile); border-radius: var(--taste-radius) !important; padding: 12px 16px; }
.stApp [data-testid="stMetricLabel"] p { font: 400 12px/17px var(--taste-mono) !important; text-transform: uppercase; color: var(--taste-ink-soft) !important; }
.stApp [data-testid="stMetricValue"], .stApp [data-testid="stMetricValue"] * { color: var(--taste-ink) !important; }

/* pills: secondary = raised/white, primary = the one yellow */
.stApp .stButton button, .stApp .stDownloadButton button, .stApp .stFormSubmitButton > button,
.stApp [data-testid="stFileUploaderDropzone"] button, .stApp [data-testid="stPopover"] button {
  min-height: 32px; height: auto; padding: 0 12px !important; border: 0 !important; border-radius: 9999px !important;
  background: var(--taste-raised) !important; color: var(--taste-ink) !important; text-transform: none !important;
  font: 500 14px/20px var(--taste-mono) !important; letter-spacing: 0 !important; transform: none !important;
  transition: all .15s var(--taste-ease);
}
.stApp .stButton button p, .stApp .stDownloadButton button p {
  font: 500 14px/20px var(--taste-mono) !important; text-transform: none !important; letter-spacing: 0 !important; color: inherit !important;
}
/* labels sit in a markdown wrapper that would otherwise take the page ink, not the button's */
.stApp :is(.stButton, .stDownloadButton, [data-testid="stPopover"]) button [data-testid="stMarkdownContainer"] { color: inherit !important; }
.stApp .stButton button[kind="primary"], .stApp .stFormSubmitButton > button[kind="primaryFormSubmit"],
.stApp .stDownloadButton button[kind="primary"] {
  background: var(--taste-accent) !important; color: #1c1c1c !important;
}
.stApp .stButton button:hover:not(:disabled), .stApp .stDownloadButton button:hover:not(:disabled) {
  background: var(--taste-hov) !important; color: var(--taste-ink) !important;
}
.stApp .stButton button[kind="primary"]:hover:not(:disabled) { background: var(--taste-ink) !important; color: var(--taste-accent) !important; }
.stApp .stButton button:active:not(:disabled) { filter: brightness(.94); }
/* short toolbar labels (Duplicate, Export CSV ...) stay on one line */
.stApp :is(.st-key-p1_export_btn, .st-key-p2_export_btn, .st-key-p3_export_btn, .st-key-pe_dup, .st-key-pe_imp_toggle, .st-key-pe_save_top, .st-key-p4_download_btn) button p { white-space: nowrap; }
.stApp .stButton button:disabled { opacity: .45; cursor: not-allowed; }
.stApp :is(button, [role="tab"], a, input, textarea, [role="switch"], [role="slider"]):focus-visible,
.stApp [data-baseweb="select"] :focus-visible { outline: 2px solid var(--taste-ink) !important; outline-offset: 2px; }

/* inputs: 8px radius, hairline, ground fill, ink border on focus */
.stApp [data-baseweb="input"], .stApp [data-baseweb="textarea"], .stApp [data-baseweb="select"] > div {
  background: var(--taste-ground) !important; border: 1px solid var(--taste-line) !important; border-radius: 8px !important;
  transition: all .15s var(--taste-ease);
}
.stApp [data-baseweb="input"] input, .stApp [data-baseweb="textarea"] textarea, .stApp [data-baseweb="select"] * {
  color: var(--taste-ink) !important; font: 400 14px/20px var(--taste-mono) !important; background: transparent !important;
}
.stApp [data-baseweb="select"] [data-baseweb="tag"] * { color: inherit !important; }
.stApp [data-baseweb="input"]:hover, .stApp [data-baseweb="textarea"]:hover, .stApp [data-baseweb="select"] > div:hover { border-color: var(--taste-line-strong) !important; }
.stApp [data-baseweb="input"]:focus-within, .stApp [data-baseweb="textarea"]:focus-within { border-color: var(--taste-ink) !important; }
.stApp [data-testid="stWidgetLabel"] p, .stApp label p { font: 400 12px/17px var(--taste-mono) !important; text-transform: uppercase; color: var(--taste-ink-soft) !important; }
[data-baseweb="popover"] [role="listbox"], [data-baseweb="popover"] > div { background: var(--taste-raised) !important; border: 1px solid var(--taste-line); border-radius: 8px !important; }
[data-baseweb="popover"] li { color: var(--taste-ink) !important; font-family: var(--taste-mono) !important; }

/* tabs -> segmented pill */
.stApp div[data-testid="stTabs"] > div[role="tablist"] {
  background: var(--taste-ground); border: 1px solid var(--taste-line); border-radius: 9999px !important; padding: 3px; gap: 2px; height: auto; flex-wrap: wrap;
}
.stApp div[data-testid="stTabs"] button[role="tab"] {
  background: none !important; border: 0 !important; border-radius: 9999px !important; height: 26px !important; padding: 0 12px !important;
  font: 400 12px/1 var(--taste-mono) !important; color: var(--taste-ink-soft) !important; text-transform: none !important;
}
.stApp div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] { background: var(--taste-ink) !important; color: var(--taste-ground) !important; font-weight: 500 !important; }
.stApp div[data-testid="stTabs"] button[role="tab"] * { color: inherit !important; font: inherit !important; }
.stApp div[data-testid="stTabs"] [data-baseweb="tab-highlight"], .stApp div[data-testid="stTabs"] [data-baseweb="tab-border"] { display: none !important; }
.stApp div[data-testid="stTabs"] > div[role="tabpanel"] > div[data-testid="stVerticalBlock"] {
  background: var(--taste-raised); border: 1px solid var(--taste-line); border-radius: var(--taste-radius) !important; padding: 16px 20px; margin-top: 8px;
}

/* alerts: hairline tile, red only for errors */
.stApp [data-testid="stAlert"], .stApp div[data-testid="stNotification"] {
  background: var(--taste-tile) !important; border: 1px solid var(--taste-line) !important; border-radius: 8px !important; color: var(--taste-ink) !important;
}
/* Streamlit-native text that otherwise keeps the light theme's colours */
.stApp [data-testid="stFileUploader"] { color: var(--taste-ink); }
.stApp [data-testid="stFileUploader"] :is(span, small, div) { color: inherit !important; }
.stApp details summary em { color: var(--taste-ink-soft) !important; }
.stApp [data-testid="stAlert"] p { color: var(--taste-ink) !important; }
.stApp div[data-testid="stNotification"][kind="error"], .stApp .stException, .stApp [data-testid="stAlert"]:has([data-testid="stAlertContentError"]) { border-left: 3px solid var(--taste-alert) !important; }
.stApp [role="progressbar"] > div > div { background: var(--taste-accent) !important; }
.stApp hr { border-color: var(--taste-line) !important; }
.stApp a { color: var(--taste-ink); text-decoration: underline; }

/* legacy page classes + hardcoded inline colours */
.stApp .pe-section-title { font: 400 24px/24px var(--taste-serif) !important; text-transform: none; letter-spacing: 0; color: var(--taste-ink) !important; }
.stApp .pe-help-text, .stApp .pe-sidebar-label { font: 400 12px/17px var(--taste-mono) !important; color: var(--taste-ink-soft) !important; text-transform: uppercase; letter-spacing: 0 !important; }
/* sidebar titles/captions stay legible on the tile ground in both themes */
section[data-testid="stSidebar"] :is(h1, h2, h3, h4, h5, h6, label p, [data-testid="stCaptionContainer"]) { color: var(--taste-ink) !important; }
section[data-testid="stSidebar"] .stButton button p { color: inherit !important; }
.stApp .pe-field-label, .stApp .pe-sidebar-current { font: 500 14px/20px var(--taste-mono) !important; color: var(--taste-ink) !important; }

/* sidebar */
section[data-testid="stSidebar"] { background: var(--taste-tile) !important; border-right: 1px solid var(--taste-line); }
section[data-testid="stSidebar"] .stButton button { justify-content: flex-start; width: 100%; background: transparent !important; }
section[data-testid="stSidebar"] .stButton button:hover:not(:disabled) { background: var(--taste-hov) !important; }
section[data-testid="stSidebar"] .stButton button[kind="primary"],
.stApp section[data-testid="stSidebar"] .stButton button[kind="primary"]:hover:not(:disabled) { background: var(--taste-accent) !important; color: #1c1c1c !important; }
.ui-brand { font: 500 20px/18px var(--taste-dot); letter-spacing: .02em; color: var(--taste-ink); display: flex; align-items: center; gap: 10px; padding: 8px 0; }
.ui-brand .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--taste-alert); flex: none; }
.ui-brand img { width: 28px; height: 28px; border-radius: 50%; background: #000; }

/* layout: fluid, natural scale (no global zoom) */
.main .block-container { max-width: 100% !important; padding: 1.5rem !important; }
@media (max-width: 900px) {
  .main .block-container { padding: 1rem .75rem !important; }
  .stApp h1 { font-size: 32px !important; line-height: 34px !important; }
  [data-testid="stHorizontalBlock"] { flex-wrap: wrap !important; gap: .5rem; }
  [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] { min-width: min(100%, 260px) !important; flex: 1 1 260px !important; }
}
@media (prefers-reduced-motion: reduce) { .stApp * { transition: none !important; animation: none !important; } }
"""


def current_theme() -> str:
    theme = st.session_state.get("ui_theme", "light")
    return theme if theme in THEMES else "light"


def inject_theme() -> None:
    """Inject tokens + component CSS and mark the app root with the active theme."""
    theme = current_theme()
    st.markdown(
        # Streamlit gives no hook on .stApp, so a hidden marker + :has() carries the theme.
        f"<style>{_FONTS}{_TOKENS}{_COMPONENTS}</style><div id='ui-theme-{theme}' hidden></div>",
        unsafe_allow_html=True,
    )


def render_theme_toggle() -> None:
    """Sidebar control: switch light/dark. Pressed state is announced via the label."""
    theme = current_theme()
    target = "dark" if theme == "light" else "light"
    if st.button(f"Theme: {theme} → {target}", key="ui_theme_toggle", use_container_width=True,
                 help="Switch between the light and dark themes"):
        st.session_state["ui_theme"] = target
        st.rerun()
