"""Shared layout, typography and light/dark palettes for the Streamlit shell."""
from base64 import b64encode
from functools import lru_cache
from pathlib import Path

import streamlit as st

THEMES = ("light", "dark", "system")

_FONTS = (
    "@import url('https://fonts.googleapis.com/css2?family=Geist+Mono:wght@400;700"
    "&family=Instrument+Serif&display=swap');"
)


@lru_cache(maxsize=1)
def _icon_css() -> str:
    """Local Font Awesome Free masks retain native button names for assistive tech."""
    icons = Path(__file__).resolve().parents[1] / "assets" / "icons"
    variables = []
    for icon in sorted(icons.glob("*.svg")):
        data = b64encode(icon.read_bytes()).decode("ascii")
        variables.append(f'--fa-{icon.stem}: url("data:image/svg+xml;base64,{data}");')
    return ":root {" + "".join(variables) + "}"


# One dark palette, used by the Dark choice and by System when the OS is dark.
_DARK_TOKENS = """
  --taste-ground: #000;
  --taste-tile: #323232;
  --taste-raised: #1c1c1c;
  --taste-ink: #f2f2f2;
  --taste-ink-soft: #cdcdcd;
  --taste-line: #484848;
  --taste-line-strong: #989898;
  --taste-alert: #ff9098;
  --taste-success: #98e4af;
"""

_COMPONENTS = """
/* The theme marker sets the same tokens on portals as on the app. */
:root {
  --taste-ground: #f2f2f2;
  --taste-tile: #e3e3e3;
  --taste-raised: #fff;
  --taste-ink: #1c1c1c;
  --taste-ink-soft: #565656;
  --taste-line: #cdcdcd;
  --taste-line-strong: #767676;
  --taste-accent: #ffc700;
  --taste-alert: #ad1c28;
  --taste-success: #166534;
  --taste-serif: "Instrument Serif", Georgia, serif;
  --taste-mono: "Geist Mono", ui-monospace, monospace;
  --caption: 400 12px/16px var(--taste-mono);
  --body: 400 15px/24px var(--taste-mono);
  --section: 400 24px/32px var(--taste-serif);
  --title: 400 40px/48px var(--taste-serif);
  --taste-radius: 16px;
  --xs: 4px;
  --sm: 8px;
  --md: 16px;
  --lg: 24px;
  --xl: 32px;
  --taste-dots: radial-gradient(circle, color-mix(in srgb, var(--taste-line) 60%, transparent) .75px, transparent .75px) 0 0 / 16px 16px;
}
body:has(#ui-theme-dark) {{_DARK}}
/* System follows the OS live, with no rerun. */
@media (prefers-color-scheme: dark) { body:has(#ui-theme-system) {{_DARK}} }
.ui-os-dark { display: none; }
@media (prefers-color-scheme: dark) { .ui-os-dark { display: inline; } .ui-os-light { display: none; } }

/* Streamlit layout. The header contains the menu and sidebar opener. */
.stApp, [data-testid="stAppViewContainer"] {
  background: var(--taste-dots), var(--taste-ground) !important;
  color: var(--taste-ink);
  font: var(--body);
}
[data-testid="stHeader"] { background: var(--taste-ground) !important; color: var(--taste-ink); }
[data-testid="stHeader"] button { color: inherit !important; }
.stApp [data-testid="stMain"] { scrollbar-gutter: stable; }
.stApp .block-container { max-width: 100%; padding: 64px 12px var(--md); }
@media (min-width: 768px) {
  .stApp .block-container { padding: 64px var(--lg) var(--xl); }
}
:is(.stApp,[data-testid="stDialog"]) :is(.stVerticalBlock, .stHorizontalBlock) { gap: var(--sm); }
/* Style-only markdown elements must not participate in the flex gap. */
.stElementContainer:has([data-testid="stMarkdownContainer"] > style:only-child),
.stElementContainer:has([id^="ui-theme-"]) { display: none; }
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) hr { margin: var(--sm) 0; border-color: var(--taste-line); }
:is(.stApp,[data-testid="stDialog"]) :is(p, li, label, [data-testid="stMarkdownContainer"]) {
  color: var(--taste-ink); font: var(--body); overflow-wrap: anywhere;
}
:is(.stApp,[data-testid="stDialog"]) :is([data-testid="stCaptionContainer"] p, small, .pe-help-text, .pe-sidebar-label, [data-testid="stWidgetLabel"] p),
.ui-label {
  font: var(--caption) !important; color: var(--taste-ink-soft) !important;
}
:is(.stApp,[data-testid="stDialog"]) :is(.pe-sidebar-label, [data-testid="stWidgetLabel"] p), .ui-label { text-transform: uppercase; }
:is(.stApp,[data-testid="stDialog"]) :is(h1,h2,h3), .stApp .pe-section-title {
  font: var(--section) !important; color: var(--taste-ink); padding: 0; margin: 0; overflow-wrap: anywhere;
}
.stApp h2 { font: var(--title) !important; }
.stApp a { color: var(--taste-ink); text-decoration: underline; }
:is(.stApp,[data-testid="stDialog"]) :is(.material-symbols-rounded,[data-testid="stIconMaterial"]) { font-family: "Material Symbols Rounded" !important; }
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is(button, a, input, textarea, [role="switch"], [role="slider"], summary):focus-visible {
  outline: 2px solid var(--taste-ink) !important; outline-offset: 2px;
}

/* Controls can grow vertically, including the markdown and tooltip wrappers. */
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is(.stButton, .stDownloadButton, .stFormSubmitButton,
    [data-testid="stFileUploaderDropzone"], [data-testid="stPopover"]) button,
.stApp button[role="tab"] {
  min-height: 40px; height: auto; min-width: 0; max-width: 100%;
  border: 1px solid var(--taste-line-strong); border-radius: var(--taste-radius);
  padding: var(--xs) var(--md); background: var(--taste-raised); color: var(--taste-ink);
  font: var(--body); white-space: normal; overflow-wrap: anywhere;
}
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) button :is([data-testid="stMarkdownContainer"],p) {
  font: inherit; color: inherit; min-width: 0; white-space: inherit; overflow-wrap: anywhere;
}
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is(.stButton,.stDownloadButton,[data-testid="stPopover"]) button:hover:not(:disabled),
.stApp [data-testid="stFileUploaderDropzone"] button:hover { background: var(--taste-tile); color: var(--taste-ink); }
:is(.stApp,[data-testid="stDialog"]) :is(.stButton,.stDownloadButton,.stFormSubmitButton) button[kind^="primary"],
[data-baseweb="popover"] .stButton button[kind="primary"] {
  color: #1c1c1c; background: var(--taste-accent); border-color: var(--taste-line-strong);
}
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) .stButton button[kind="primary"]:hover:not(:disabled) { background: #1c1c1c; color: var(--taste-accent); }
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is(.stButton,.stDownloadButton) button:disabled {
  opacity: 1; color: var(--taste-ink-soft); background: var(--taste-tile); border-color: var(--taste-line); cursor: not-allowed;
}
:is(.stApp,[data-testid="stDialog"]) :is([data-testid="stFileUploaderDropzone"], [data-testid="stDataFrame"], [data-testid="stExpander"] details) {
  border: 1px solid var(--taste-line); border-radius: var(--taste-radius);
  background: var(--taste-raised); color: var(--taste-ink);
}
:is(.stApp,[data-testid="stDialog"]) [data-testid="stExpander"] summary { padding: var(--sm) var(--md); }
:is(.stApp,[data-testid="stDialog"]) [data-testid="stExpander"] summary p { white-space: normal; }
:is(.stApp,[data-testid="stDialog"]) [data-testid="stExpander"] summary em { color: var(--taste-ink-soft); }
:is(.stApp,[data-testid="stDialog"]) [data-testid="stExpanderDetails"] { padding: var(--sm) var(--md) var(--md) !important; }
.stApp [data-testid="stFileUploader"] :is(span, small, div) { color: inherit; overflow-wrap: anywhere; }

/* Native inputs have a second, opaque inner wrapper in Streamlit 1.52. */
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is([data-baseweb="input"], [data-baseweb="textarea"], [data-baseweb="select"] > div) {
  background: var(--taste-raised); border: 1px solid var(--taste-line-strong);
  border-radius: var(--taste-radius); color: var(--taste-ink);
}
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is([data-baseweb="input"], [data-baseweb="textarea"]) :is(input,textarea,div,button),
:is(.stApp,[data-testid="stDialog"]) [data-baseweb="select"] :is(input,div,svg) {
  background: transparent; color: var(--taste-ink); -webkit-text-fill-color: currentColor; font: var(--body);
}
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is(input,textarea)::placeholder { color: var(--taste-ink-soft); opacity: 1; }
.stApp [data-baseweb="tag"] {
  color: var(--taste-ink) !important; background: var(--taste-tile) !important;
  max-width: 100%; min-width: 0; height: auto; padding: var(--xs) var(--sm); border-radius: var(--taste-radius);
}
.stApp [data-baseweb="tag"] span[title] { font: var(--caption); max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
[data-baseweb="popover"] > div, [data-baseweb="popover"][data-testid="stPopoverBody"],
[data-baseweb="popover"] :is([role="listbox"],li) {
  background: var(--taste-raised) !important; color: var(--taste-ink); font: var(--body);
}
[data-baseweb="popover"] li:hover, [data-baseweb="popover"] li[aria-selected=true] { background: var(--taste-tile) !important; }
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) [data-testid="stAlert"] [role="alert"] {
  background: var(--taste-tile); color: var(--taste-ink); border-radius: var(--taste-radius);
}
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) [role="alert"]:has([data-testid="stAlertContentError"]) { border: 1px solid var(--taste-alert); }

/* A fluid title column and aligned actions. */
.st-key-page_toolbar { margin-bottom: var(--sm); }
.stApp .st-key-page_toolbar .stHorizontalBlock {
  display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); align-items: center;
}
.stApp .st-key-page_toolbar .stHorizontalBlock:has(> :nth-child(3):last-child) {
  grid-template-columns: repeat(2, minmax(0,1fr));
}
.stApp .st-key-page_toolbar .stColumn:first-child { grid-column: 1 / -1; }
/* Keep Generate against the edge while Download PDF is absent. */
.st-key-page_toolbar:has(.st-key-p4_generate_btn):not(:has(.st-key-p4_download_btn)) .stColumn:last-child { display: none; }
.st-key-page_toolbar:has(.st-key-p4_generate_btn):not(:has(.st-key-p4_download_btn)) .stColumn:nth-child(2) {
  grid-column: 1 / -1;
}
.stApp :is(.st-key-page_toolbar,.st-key-domain_entry,[class*="st-key-list_row_"]) .stColumn {
  min-width: 0; width: 100%; max-width: 100%;
}
@media (min-width: 1024px) {
  .stApp .st-key-page_toolbar .stHorizontalBlock {
    grid-template-columns: minmax(0,1fr) repeat(3, 144px);
  }
  .stApp .st-key-page_toolbar .stHorizontalBlock:has(> :nth-child(3):last-child) {
    grid-template-columns: minmax(0,1fr) repeat(2, 160px);
  }
  .stApp .st-key-page_toolbar .stColumn:first-child { grid-column: auto; }
  .st-key-page_toolbar:has(.st-key-p4_generate_btn):not(:has(.st-key-p4_download_btn)) .stColumn:nth-child(2) {
    grid-column: -2 / -1;
  }
}
.stApp .stTabs [role="tablist"] { flex-wrap: wrap; height: auto; gap: var(--xs); padding: 0; }
.stApp .stTabs button[role="tab"] {
  background: transparent; border-color: transparent; padding: var(--xs) var(--sm); min-height: 32px;
}
.stApp .stTabs button[role="tab"][aria-selected="true"] {
  color: var(--taste-ground); background: var(--taste-ink);
}
.stApp .stTabs :is([data-baseweb="tab-highlight"],[data-baseweb="tab-border"]) { display: none; }
.stApp .stTabs [role="tabpanel"] { padding-top: var(--md); }

/* Navigation and session controls */
.stApp [data-testid="stSidebar"] { background: var(--taste-tile); }
.stApp [data-testid="stSidebarUserContent"] { padding: 0 var(--md) var(--md); }
.stApp [data-testid="stSidebar"] .stVerticalBlock { gap: var(--xs); }
.stApp [data-testid="stSidebar"] .stButton button {
  justify-content: flex-start; text-align: left; background: transparent; border-color: transparent;
  padding: var(--sm); min-height: 32px;
}
.stApp [data-testid="stSidebar"] .stButton button p { text-align: left; }
.stApp [data-testid="stSidebar"] .stButton button:hover:not(:disabled) { background: var(--taste-raised); }
.stApp [data-testid="stSidebar"] .stButton button[kind="primary"] {
  background: var(--taste-ink); color: var(--taste-ground);
}
.ui-brand { font: 700 20px/24px var(--taste-mono); display: flex; align-items: center; gap: var(--sm); padding: var(--sm); }
.ui-brand img { width: 32px; height: 32px; }
.stApp :is(.pe-sidebar-label,.pe-sidebar-current) { margin: 0 var(--sm); }
.stApp .pe-sidebar-current { margin-bottom: var(--xs); }

/* Profile controls */
.stApp .st-key-domain_entry .stHorizontalBlock {
  display: grid; grid-template-columns: minmax(0,1fr) auto; align-items: center;
}
.st-key-domain_entry .stColumn:first-child { grid-column: 1 / -1; }
@media (min-width: 900px) {
  .stApp .st-key-domain_entry .stHorizontalBlock { grid-template-columns: 1fr minmax(240px, 32%) auto; }
  .st-key-domain_entry .stColumn:first-child { grid-column: auto; }
}
.stApp .st-key-domain_codes { margin-top: var(--sm); flex-wrap: wrap; }
.stApp .st-key-domain_codes .stButton button { padding: var(--xs) var(--sm); min-height: 32px; }
.stApp [class*="st-key-list_row_"] .stHorizontalBlock {
  display: grid; grid-template-columns: minmax(0,1fr) 40px;
}
.stApp .pe-slider-label { display: flex; align-items: center; gap: var(--sm); justify-content: space-between; margin-top: var(--sm); }
.pe-slider-badge { background: var(--taste-ink); color: var(--taste-ground); font: var(--caption); padding: var(--xs) var(--sm); border-radius: var(--taste-radius); }
.pe-swatch { display: inline-block; width: 24px; height: 24px; border: 1px solid var(--taste-ink); vertical-align: middle; margin-left: var(--sm); }
.stApp [data-testid="stSlider"] :is([data-testid="stTickBarMin"],[data-testid="stTickBarMax"]) { display: none; }
.stApp [data-testid="stSlider"] [role="slider"] { background: var(--taste-ink); }
@media (prefers-reduced-motion: reduce) { :is(.stApp,[data-testid="stDialog"]) * { transition: none !important; animation: none !important; } }

/* Streamlit compensates for a final paragraph margin even on custom markup. */
:is(.stApp,[data-testid="stDialog"]) :is(.stMarkdown,[data-testid="stHeading"]) [data-testid="stMarkdownContainer"],
:is(.stApp,[data-testid="stDialog"]) .stMarkdown [data-testid="stMarkdownContainer"] > :last-child { margin-bottom: 0; }
.stApp [data-testid="stSidebarContent"] { padding: 0; }
.stApp [data-testid="stSidebar"] hr { margin: var(--sm) 0; border-color: transparent; }
.stApp [data-testid="stHeader"] :is(button,svg) { color: var(--taste-ink) !important; }
.stApp [data-testid="stSidebar"] :is(.stButton, .stButton button) { width: 100%; }
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is(.stButton,.stDownloadButton) button { gap: var(--sm); }
:is(.stApp,[data-baseweb="popover"],[data-testid="stDialog"]) :is(.stButton,.stDownloadButton) button > div { flex: 0 1 auto; width: auto; min-width: 0; }
.stApp .st-key-domain_codes .stButton button { gap: var(--xs); }
.stApp [data-testid="stSidebar"] .stButton button > div { justify-content: flex-start; }
.stApp [data-testid="stSidebar"] .stButton button[disabled] { border-color: transparent; }
.stApp .stTabs::before, .stApp .stTabs::after { display: none; }
@media (max-width: 767px) {
  .stApp :is(.st-key-pe_dup,.st-key-pe_imp_toggle,.st-key-pe_save_top,.st-key-add_domain_code) .stButton button { gap: 0; }
  .stApp .st-key-page_toolbar h2 { font-size: 32px !important; line-height: 40px !important; }
}

:is(.stApp,[data-testid="stDialog"]) [data-testid="stExpander"] details[open] summary,
:is(.stApp,[data-testid="stDialog"]) [data-testid="stExpander"] details summary:hover {
  background: var(--taste-tile) !important; color: var(--taste-ink) !important;
}
.stApp [data-testid="stSliderThumbValue"] { color: var(--taste-ink) !important; }
.stApp [class*="st-key-mc_"] [data-testid="stSliderThumbValue"] { visibility: hidden; }
.stApp [data-testid="stHeader"] [data-testid="stIconMaterial"] { color: var(--taste-ink); }
.stApp [data-testid="stSlider"] [data-baseweb="slider"] > div > div:has([role="slider"]) {
  background: var(--taste-line-strong);
}

.stApp [data-testid="stSidebar"] [class*="st-key-nav_"] button:disabled::after {
  content: ""; flex: none; width: 16px; height: 16px; margin-left: auto;
  background: currentColor; mask: var(--fa-lock) center / contain no-repeat;
}
.stApp :is([data-testid="stSidebarCollapseButton"],[data-testid="stWidgetLabel"]) :is(svg,[data-testid="stIconMaterial"]) {
  color: var(--taste-ink) !important;
}
.stApp [data-baseweb="checkbox"]:has(input:not(:checked)) > span:first-child {
  background: var(--taste-raised); border: 1px solid var(--taste-line-strong);
}
.stApp [data-testid="stNumberInputContainer"] {
  border: 1px solid var(--taste-line-strong); border-radius: var(--taste-radius);
  background: var(--taste-raised); overflow: hidden;
}
.stApp [data-testid="stNumberInputContainer"] [data-baseweb="input"] { border: 0; }
.stApp [data-testid="stNumberInputContainer"] button {
  background: var(--taste-raised); color: var(--taste-ink); border-radius: 0;
}
.stApp [data-testid="stNumberInputContainer"] button:hover:not(:disabled) { background: var(--taste-tile); }
.stApp :is([data-testid="stNumberInputContainer"],[data-baseweb="input"],[data-baseweb="textarea"]):has(:disabled:is(input,textarea)),
.stApp [data-testid="stNumberInputContainer"] button:disabled {
  background: var(--taste-tile); color: var(--taste-ink-soft); border-color: var(--taste-line); cursor: not-allowed;
}
.stApp :is([data-baseweb="input"],[data-baseweb="textarea"]) :is(input,textarea):disabled {
  color: var(--taste-ink-soft); cursor: not-allowed; opacity: 1;
}
.stApp [data-testid="stNumberInputContainer"]:focus-within { outline: 2px solid var(--taste-ink); }
.stApp [data-testid="stCode"] :is(pre,button) { background: var(--taste-raised); color: var(--taste-ink); }
.stApp [data-testid="stCode"] :is(code,code span) { color: var(--taste-ink) !important; font: var(--body); }
.stApp [data-testid="stCode"] code .key { font-weight: 700; }
.stApp [class*="st-key-mc_"] [data-baseweb="slider"] > div { padding: var(--sm) 0; }
.stApp [class*="st-key-mc_"] [data-testid="stSlider"] { margin-top: calc(-1 * var(--xs)); }
@media (max-width: 767px) {
  .stApp .st-key-page_toolbar .stHorizontalBlock:has(.st-key-pe_dup) { grid-template-columns: repeat(3, 48px); }
  .stApp .st-key-page_toolbar .stHorizontalBlock:has(.st-key-pe_dup) .stColumn:first-child { min-width: max-content; }
  .stApp :is(.st-key-pe_dup,.st-key-pe_imp_toggle,.st-key-pe_save_top,.st-key-add_domain_code) .stButton button {
    min-height: 48px; padding: var(--sm);
  }
}


/* Summary cards stretch together only when they share a row. */
.stApp .stHorizontalBlock:has(> .stColumn [class*="_card"]) {
  display: grid; grid-template-columns: minmax(0,1fr); gap: var(--md);
  align-items: stretch; margin-bottom: var(--sm);
}
.stApp .stHorizontalBlock:has(> .stColumn [class*="_card"]) > .stColumn {
  width: 100%; min-width: 0;
}
.stApp :is(.st-key-p1_upload_card,.st-key-p2_upload_card,.st-key-p3_action_card,
    .st-key-p1_counts_card,.st-key-p2_counts_card,.st-key-p3_rate_card,
    .st-key-p1_category_card,.st-key-p2_bytype_card,.st-key-p3_bytype_card) {
  background: var(--taste-raised); color: var(--taste-ink); border: 1px solid var(--taste-line);
  padding: var(--md); border-radius: var(--taste-radius); height: 100%;
}
@media (min-width: 1024px) {
  .stApp .stHorizontalBlock:has(> .stColumn [class*="_card"]) {
    grid-template-columns: minmax(0, 1.5fr) repeat(2,minmax(0,1fr));
  }
}
.ui-filename { overflow-wrap: anywhere; }
.ui-value { font: 700 24px/32px var(--taste-mono); }
:is(.ui-value,.ui-filename) + .ui-label { margin-top: var(--md); }
.ui-count { display: flex; gap: var(--sm); justify-content: space-between; align-items: center; }
.ui-count + .ui-count { margin-top: var(--xs); }
.ui-badge, .p3-status-approved, .p3-status-repairing {
  display: inline-block; max-width: 100%; overflow-wrap: anywhere;
  background: var(--taste-tile); color: var(--taste-ink); font: var(--caption);
  padding: var(--xs) var(--sm); border-radius: var(--taste-radius);
}
.p3-status-approved { color: var(--taste-success); }
.p3-status-repairing { color: var(--taste-alert); }
.stApp [data-testid="stFileUploaderDropzoneInstructions"] :is(span,small) {
  white-space: normal; overflow-wrap: anywhere;
}
.stApp [data-testid="stFileUploaderDropzone"] { padding: var(--sm); height: auto; gap: var(--sm); }
.stApp [data-testid="stFileUploaderDropzone"] > :is(span,button) { flex-shrink: 0; max-width: 100%; }
.stApp [data-testid="stFileUploaderFileName"] { white-space: normal; overflow-wrap: anywhere; }
.stApp [class*="_pgwrap"] .stHorizontalBlock { gap: var(--xs); flex-wrap: wrap; }
.stApp [class*="_pgwrap"] .stButton button { padding: var(--xs) var(--sm); min-width: 40px; }

/* Match records reflow on available row width, on narrow screens too. */
.stApp [class*="st-key-row_"] {
  container-type: inline-size; padding: var(--sm); border-radius: var(--taste-radius);
  background: var(--taste-raised); border: 1px solid var(--taste-line);
}
.stApp [class*="st-key-row_"] .stHorizontalBlock {
  display: grid; align-items: center; grid-template-columns: 1fr auto 40px;
  grid-template-areas: "kind kind action" "source source source" "target target target" "confidence status status";
}
.stApp [class*="st-key-row_"] .stColumn { width: 100%; min-width: 0; }
[class*="st-key-row_"] .stColumn:nth-child(1) { grid-area: kind; }
[class*="st-key-row_"] .stColumn:nth-child(2) { grid-area: source; }
[class*="st-key-row_"] .stColumn:nth-child(3) { grid-area: target; }
[class*="st-key-row_"] .stColumn:nth-child(4) { grid-area: confidence; }
[class*="st-key-row_"] .stColumn:nth-child(5) { grid-area: status; }
[class*="st-key-row_"] .stColumn:nth-child(6) { grid-area: action; }
@container (min-width: 480px) {
  .stApp [class*="st-key-row_"] .stHorizontalBlock {
    grid-template-columns: 128px 1fr 104px 40px;
    grid-template-areas: "kind source status action" "confidence target target target";
  }
}
@container (min-width: 768px) {
  .stApp [class*="st-key-row_"] .stHorizontalBlock {
    grid-template-columns: 128px 1fr 1fr 64px 104px 40px;
    grid-template-areas: "kind source target confidence status action";
  }
}
:is(.stApp,[data-testid="stDialog"]) :is([class*="st-key-p3_pick_"],[class*="st-key-p3_picksel_"]) .stButton button {
  text-align: left; justify-content: flex-start; white-space: pre-line;
}
:is(.stApp,[data-testid="stDialog"]) [class*="st-key-p3_picksel_"] .stButton button { background: var(--taste-tile); border-color: var(--taste-ink); }
.stApp [data-testid="stMetric"] {
  border: 1px solid var(--taste-line);
  padding: var(--md); background: var(--taste-raised); border-radius: var(--taste-radius); height: 100%;
  display: flex; flex-direction: column; justify-content: space-between;
}
.stApp [data-testid="stMetric"] :is(label,p,div) { white-space: normal; overflow-wrap: anywhere; color: var(--taste-ink); }
.stApp [data-testid="stMetricValue"] div { font: 700 24px/32px var(--taste-mono); }
.stApp .stHorizontalBlock:has([data-testid="stMetric"]) {
  display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); align-items: stretch;
}
.stApp .stHorizontalBlock:has([data-testid="stMetric"]) .stColumn { min-width: 0; width: 100%; }
@media (min-width: 1024px) {
  .stApp .stHorizontalBlock:has([data-testid="stMetric"]) { grid-template-columns: repeat(5,minmax(0,1fr)); }
}

/* CSV upload uses Streamlit's native picker inside the page toolbar. */
.stApp .st-key-page_toolbar [data-testid="stFileUploaderDropzone"] {
  background: transparent; padding: 0; min-height: 0; border: 0;
}
.st-key-page_toolbar :is([data-testid="stFileUploaderDropzoneInstructions"], [data-testid="stFileUploaderFile"]) {
  display: none;
}
.stApp .st-key-page_toolbar [data-testid="stFileUploaderDropzone"] > span,
.stApp .st-key-page_toolbar [data-testid="stFileUploaderDropzone"] button { width: 100%; }
.stApp .st-key-page_toolbar [data-testid="stFileUploaderDropzone"] button {
  font-size: 0; padding: var(--xs) var(--sm); gap: var(--xs);
}
.st-key-page_toolbar [data-testid="stFileUploaderDropzone"] button::after {
  content: "Import CSV"; font: var(--body); color: var(--taste-ink);
}
.stApp .st-key-page_toolbar :is(.stDownloadButton,.stButton) button { padding-inline: var(--sm); }
:is(.stApp,[data-testid="stDialog"]) [data-testid="stWidgetLabel"] { height: auto; }
.stApp [data-testid="stMetricLabel"] {
  min-height: var(--xl); height: auto; align-items: flex-start;
}
.stApp [data-testid="stMetricLabel"] p { font: var(--caption); color: var(--taste-ink-soft); text-transform: uppercase; }
.stApp [data-testid="stMetricValue"] { margin-top: auto; }
@media (max-width: 1023px) {
  .stApp .stHorizontalBlock:has([data-testid="stMetric"]) > .stColumn:last-child { grid-column: 1 / -1; }
}
.stApp [data-testid="stWidgetLabel"] :is([data-testid="stTooltipIcon"],svg) {
  stroke: var(--taste-ink); color: var(--taste-ink); opacity: 1;
}
.stApp [data-baseweb="checkbox"]:has(input:checked) > span:first-child {
  border-color: var(--taste-line-strong); background-color: #1c1c1c;
}
.stApp [class*="_pgwrap"] .stButton button { gap: 0; }


:is(.stApp,[data-testid="stDialog"]) [data-testid="stCaptionContainer"] { opacity: 1; }
:is(.stApp,[data-testid="stDialog"]) [data-baseweb="select"] > div { background: var(--taste-raised); }
.stApp [data-testid="stLayoutWrapper"]:has(> [class*="_card"]) { flex: 1; }
.stApp .stHorizontalBlock:has([data-testid="stMetric"]) .stElementContainer { flex: 1; }
.stApp .stHorizontalBlock:has([data-testid="stMetric"]) .stElementContainer > div { height: 100%; }
.stApp .stHorizontalBlock:has(.st-key-p3_filter_type) {
  display: grid; grid-template-columns: minmax(0,1fr); align-items: start;
}
.stApp .stHorizontalBlock:has(.st-key-p3_filter_type) > .stColumn { width: 100%; min-width: 0; margin: 0; }
.stApp .st-key-p3_batch_approve button { padding-inline: var(--sm); }
@media (min-width: 1024px) {
  .stApp .stHorizontalBlock:has(.st-key-p3_filter_type) {
    grid-template-columns: minmax(0,1.5fr) minmax(0,1fr) 264px;
  }
  .stApp .stHorizontalBlock:has(.st-key-p3_filter_type) > .stColumn:last-child { padding-top: 28px; }
}
.stApp [data-baseweb="select"] [data-baseweb="tag"] span { color: var(--taste-ink); }
.stApp [data-testid="stFileUploaderDropzone"] [data-testid="stFileUploaderDropzoneInstructions"] { min-width: 0; }


.stApp .st-key-add_domain_code .stButton button { min-width: 48px; }
.stApp [data-testid="stCode"] code { white-space: pre-wrap !important; overflow-wrap: anywhere; }


/* Font Awesome masks use the control's foreground in both themes. */
.st-key-pe_dup { --icon: var(--fa-copy); }
:is(.st-key-pe_imp_toggle,[class*="_csv_upload"]) { --icon: var(--fa-file-import); }
.st-key-pe_save_top { --icon: var(--fa-floppy-disk); }
.st-key-add_domain_code { --icon: var(--fa-plus); }
[class*="st-key-ws_rename_btn_"] { --icon: var(--fa-pen); }
[class*="st-key-p3_repairopen_"] { --icon: var(--fa-rotate-left); }
[class*="st-key-"][class*="_pgprev"] { --icon: var(--fa-chevron-left); }
[class*="st-key-"][class*="_pgnext"] { --icon: var(--fa-chevron-right); }
:is([class*="st-key-ws_del_btn_"],[class*="st-key-del_row_"],.st-key-domain_codes) { --icon: var(--fa-xmark); }
:is(.st-key-p4_download_btn,.st-key-p4_qc_download_btn,.st-key-yaml_download,[class*="_export_btn"]) { --icon: var(--fa-download); }
:is(.st-key-pe_dup,.st-key-pe_imp_toggle,.st-key-pe_save_top,.st-key-add_domain_code,
    [class*="st-key-ws_rename_btn_"],[class*="st-key-ws_del_btn_"],[class*="st-key-del_row_"],
    [class*="st-key-p3_repairopen_"],[class*="_pgprev"],[class*="_pgnext"],
    .st-key-p4_download_btn,.st-key-p4_qc_download_btn,.st-key-yaml_download,[class*="_export_btn"],[class*="_csv_upload"]) button::before,
.st-key-domain_codes button::after {
  content: ""; mask: var(--icon) center / contain no-repeat; background: currentColor;
  width: 16px; height: 16px; flex: none;
}
:is([class*="st-key-ws_rename_btn_"],[class*="st-key-ws_del_btn_"],[class*="st-key-del_row_"],
    [class*="st-key-p3_repairopen_"],[class*="_pgprev"],[class*="_pgnext"]) .stButton button {
  padding: 0; gap: 0; width: 40px; min-width: 40px; justify-content: center;
}
:is([class*="st-key-ws_rename_btn_"],[class*="st-key-ws_del_btn_"],[class*="st-key-del_row_"],
    [class*="st-key-p3_repairopen_"],[class*="_pgprev"],[class*="_pgnext"]) button p {
  position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden;
}
[data-baseweb="popover"] .stHorizontalBlock:has([class*="st-key-ws_pick_"]) {
  display: grid; grid-template-columns: minmax(0,1fr) 40px 40px; gap: var(--xs);
}
[data-baseweb="popover"] .stHorizontalBlock:has([class*="st-key-ws_pick_"]) .stColumn { width: 100%; min-width: 0; }
@media (max-width: 767px) {
  :is(.st-key-pe_dup,.st-key-pe_imp_toggle,.st-key-pe_save_top,.st-key-add_domain_code) button p {
    position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden;
  }
}

/* Re-pair dialog. It renders outside .stApp; Streamlit sets header and body spacing and type inline. */
[data-testid="stDialog"] [role="dialog"] {
  background: var(--taste-ground); color: var(--taste-ink); font: var(--body);
  border: 1px solid var(--taste-line); border-radius: var(--taste-radius);
}
[data-testid="stDialog"] [role="dialog"] > div:first-child {
  padding: var(--md) var(--lg) var(--sm) !important; font: var(--section) !important; color: var(--taste-ink);
}
[data-testid="stDialog"] [role="dialog"] > div:first-child :is(p,[data-testid="stMarkdownContainer"]) {
  font: var(--section) !important; color: var(--taste-ink);
}
[data-testid="stDialog"] [role="dialog"] > div:nth-child(2) {
  padding: var(--sm) var(--lg) var(--lg) !important; color: var(--taste-ink) !important; font: var(--body) !important;
}
[data-testid="stDialog"] [role="dialog"] > button { color: var(--taste-ink); top: calc(var(--md) + var(--xs)); }
[data-testid="stDialog"] .st-key-p3_annotation_detail {
  background: var(--taste-raised); border: 1px solid var(--taste-line);
  padding: var(--sm) var(--md); border-radius: var(--taste-radius);
}
[data-testid="stDialog"] .st-key-p3_annotation_detail.stVerticalBlock { gap: var(--xs); }

/* Stage | rail. Matches only the outer block, never the preview or action grids inside it. */
[data-testid="stDialog"] .stHorizontalBlock:has(> .stColumn .st-key-p3_annotation_detail) {
  display: grid; grid-template-columns: minmax(0,1fr); gap: var(--md); align-items: start;
}
[data-testid="stDialog"] .stHorizontalBlock:has(> .stColumn .st-key-p3_annotation_detail) > .stColumn {
  width: 100%; min-width: 0;
}
[data-testid="stDialog"] :is(.st-key-pair_preview,.st-key-pair_actions) .stHorizontalBlock {
  display: grid; grid-template-columns: repeat(2,minmax(0,1fr));
}
[data-testid="stDialog"] .st-key-pair_preview .stHorizontalBlock { align-items: start; }
[data-testid="stDialog"] .st-key-pair_actions .stHorizontalBlock { align-items: end; }
[data-testid="stDialog"] :is(.st-key-pair_preview,.st-key-pair_actions) .stColumn { width: 100%; min-width: 0; }
.st-key-pair_preview .ui-label { min-height: var(--xl); }
/* Images have no toolbar actions inside a dialog; the empty container shows as a stray dot. */
[data-testid="stDialog"] .st-key-pair_preview [data-testid="stElementToolbar"] { display: none; }
@media (min-width: 1024px) {
  [data-testid="stDialog"] .stHorizontalBlock:has(> .stColumn .st-key-p3_annotation_detail) {
    grid-template-columns: minmax(0,1fr) 360px;
  }
}
/* 898px = 360px of dialog chrome + 538px, the height of a 380px-wide A4 page (380 * 842 / 595). */
@media (min-width: 1024px) and (min-height: 898px) {
  /* The previews stay in view while the dialog scrolls the field list. */
  [data-testid="stDialog"] .stHorizontalBlock:has(> .stColumn .st-key-p3_annotation_detail) > .stColumn:first-child {
    position: sticky; top: 0; align-self: start;
  }
  [data-testid="stDialog"] .st-key-pair_preview img { max-height: calc(100vh - 360px); object-fit: contain; object-position: left top; }
}
@media (max-width: 767px) {
  [data-testid="stDialog"] > div { padding-top: var(--md); }
  [data-testid="stDialog"] [role="dialog"] { margin: var(--sm); }
  [data-testid="stDialog"] [role="dialog"] > div:first-child { padding: var(--md) var(--md) var(--sm) !important; }
  [data-testid="stDialog"] [role="dialog"] > div:nth-child(2) { padding: var(--sm) var(--md) var(--md) !important; }
  [data-testid="stDialog"] .st-key-pair_preview .stHorizontalBlock { grid-template-columns: minmax(0,1fr); }
}

/* Settings drawer. The gear and Back are icon buttons; their words stay for screen readers. */
.stApp :is(.st-key-brand_row,.st-key-settings_head) { display: grid; align-items: center; gap: var(--xs); }
.stApp .st-key-brand_row { grid-template-columns: minmax(0,1fr) 32px; }
.stApp .st-key-settings_head { grid-template-columns: 40px minmax(0,1fr); padding: var(--xs) 0; }
/* 18px name and 28px mark keep the brand on one line beside the gear in the 204px column. */
.stApp .st-key-brand_row .ui-brand { padding-right: 0; white-space: nowrap; font-size: 18px; }
.stApp .st-key-brand_row .ui-brand img { width: 28px; height: 28px; }
.stApp [data-testid="stSidebar"] :is(.st-key-ui_settings_gear,.st-key-ui_settings_back) button {
  justify-content: center; padding: 0; gap: 0; min-height: 32px;
}
.stApp [data-testid="stSidebar"] .st-key-ui_settings_gear button { width: 32px; min-width: 32px; height: 32px; }
.stApp [data-testid="stSidebar"] .st-key-ui_settings_back button { width: 40px; min-width: 40px; height: 40px; }
.st-key-ui_settings_gear { --icon: var(--fa-gear); }
.st-key-ui_settings_back { --icon: var(--fa-arrow-left); }
.st-key-ui_theme_pick button:nth-of-type(1) { --icon: var(--fa-sun); }
.st-key-ui_theme_pick button:nth-of-type(2) { --icon: var(--fa-moon); }
.st-key-ui_theme_pick button:nth-of-type(3) { --icon: var(--fa-desktop); }
.stApp :is(.st-key-ui_settings_gear,.st-key-ui_settings_back,.st-key-ui_theme_pick) button::before {
  content: ""; mask: var(--icon) center / contain no-repeat; background: currentColor;
  width: 16px; height: 16px; flex: none;
}
/* High Contrast replaces backgrounds, which would blank the masks and the selected fill: use system colours. */
@media (forced-colors: active) {
  .stApp :is(.st-key-ui_settings_gear,.st-key-ui_settings_back,.st-key-ui_theme_pick) button::before {
    forced-color-adjust: none; background: ButtonText;
  }
  .stApp .st-key-ui_theme_pick button[kind$="Active"] {
    forced-color-adjust: none; background: Highlight; border-color: Highlight;
  }
  .stApp .st-key-ui_theme_pick button[kind$="Active"]::before { background: HighlightText; }
}
/* The hidden label's wrapper takes no room, so the icon sits centred. */
.stApp :is(.st-key-ui_settings_gear,.st-key-ui_settings_back,.st-key-ui_theme_pick) button > div { position: absolute; }
.stApp :is(.st-key-ui_settings_gear,.st-key-ui_settings_back) button p,
.stApp .st-key-ui_theme_pick button p {
  position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; white-space: nowrap;
}
.stApp .ui-drawer-title { font: var(--section) !important; margin: 0; }
.stApp [data-testid="stSidebar"] .st-key-ui_theme_pick { margin: var(--sm) var(--sm) 0; }
.stApp .ui-drawer-note, .stApp .ui-path { margin: 0 var(--sm); }
/* Selected theme: ink fill like the active page, never the yellow primary colour. */
.stApp .st-key-ui_theme_pick [data-baseweb="button-group"] { gap: var(--xs); }
.stApp .st-key-ui_theme_pick button {
  min-height: 32px; width: 48px; padding: 0; gap: 0; justify-content: center; border-radius: var(--taste-radius);
  background: var(--taste-raised); color: var(--taste-ink); border: 1px solid var(--taste-line-strong);
}
.stApp .st-key-ui_theme_pick button:hover { background: var(--taste-tile); color: var(--taste-ink); }
.stApp .st-key-ui_theme_pick button[kind$="Active"] {
  background: var(--taste-ink); color: var(--taste-ground); border-color: var(--taste-ink);
}
.stApp .ui-drawer-note { font: var(--caption); color: var(--taste-ink-soft); }
.stApp .ui-path {
  display: block; font: var(--caption); color: var(--taste-ink); background: var(--taste-raised);
  border: 1px solid var(--taste-line); border-radius: var(--taste-radius); padding: var(--sm);
  overflow-wrap: anywhere; /* wraps at the <wbr> after each separator; breaks a name only if it is wider than the box */
}

""".replace("{_DARK}", _DARK_TOKENS)


def current_theme() -> str:
    theme = st.session_state.get("ui_theme", "system")
    return theme if theme in THEMES else "system"


def inject_theme() -> None:
    """Inject tokens + component CSS and mark the app root with the active theme."""
    theme = current_theme()
    st.markdown(
        # Streamlit gives no hook on .stApp, so a hidden marker + :has() carries the theme.
        f"<style>{_FONTS}{_icon_css()}{_COMPONENTS}</style><div id='ui-theme-{theme}' hidden></div>",
        unsafe_allow_html=True,
    )
