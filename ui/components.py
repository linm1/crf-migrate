"""Shared UI widgets and utility functions for CRF-Migrate."""
import functools
from html import escape
import math
from pathlib import Path

import fitz  # PyMuPDF
import streamlit as st

from src.models import AnnotationRecord, FieldRecord


# ---------------------------------------------------------------------------
# Phase status bar
# ---------------------------------------------------------------------------

def render_phase_status_bar(phases_complete: dict[int, bool]) -> None:
    """Render a 4-column phase status bar with color-coded dots."""
    cols = st.columns(4)
    labels = {
        1: "Phase 1: Extract Annotations",
        2: "Phase 2: Extract Fields",
        3: "Phase 3: Match",
        4: "Phase 4: Output",
    }
    # Determine current phase = first incomplete
    current = next((p for p in [1, 2, 3, 4] if not phases_complete.get(p, False)), None)
    for i, col in enumerate(cols):
        phase_num = i + 1
        if phases_complete.get(phase_num, False):
            color = "#53dbc9"  # teal
            symbol = "●"
        elif phase_num == current:
            color = "#c0c0c0"  # light gray
            symbol = "●"
        else:
            color = "#6c757d"  # gray
            symbol = "●"
        col.markdown(
            f'<span style="color:{color};font-size:18px">{symbol}</span> '
            f'<strong>{labels[phase_num]}</strong>',
            unsafe_allow_html=True,
        )


# ---------------------------------------------------------------------------
# Page navigator
# ---------------------------------------------------------------------------

def render_page_navigator(total_pages: int, key: str) -> int:
    """Return 1-indexed selected page number."""
    if total_pages <= 0:
        return 1
    if total_pages <= 100:
        options = list(range(1, total_pages + 1))
        return st.selectbox(
            f"Page (1–{total_pages})", options, key=key, index=0
        )
    else:
        return st.number_input(
            f"Page (1–{total_pages})", min_value=1, max_value=total_pages,
            value=1, step=1, key=key
        )


def render_page_navigator_inline(total_pages: int, key: str) -> int:
    """Render a compact ‹ [N] / T › inline navigator. Returns current 1-indexed page.

    Stores page in st.session_state[key] so prev/next buttons update it.
    Designed to sit inside a narrow column alongside a tab bar.
    """
    if total_pages <= 0:
        return 1

    state_key = f"_pgnav_{key}"
    if state_key not in st.session_state:
        st.session_state[state_key] = 1

    current = int(st.session_state[state_key])

    # Inject CSS: hide native number_input steppers, tighten width
    st.markdown(
        f"""<style>
        .st-key-{key}_nav_input input[type=number] {{
            -moz-appearance: textfield;
        }}
        .st-key-{key}_nav_input input::-webkit-outer-spin-button,
        .st-key-{key}_nav_input input::-webkit-inner-spin-button {{
            -webkit-appearance: none; margin: 0;
        }}
        .st-key-{key}_nav_input div[data-testid="stNumberInput"] {{
            width: 64px !important;
        }}
        .st-key-{key}_nav_input div[data-testid="stNumberInput"] > div {{
            min-width: 0 !important;
        }}
        .st-key-{key}_nav_wrap {{
            display: flex; align-items: center; gap: 4px;
            justify-content: flex-end; padding-top: 4px;
        }}
        </style>""",
        unsafe_allow_html=True,
    )

    prev_col, input_col, label_col, next_col = st.columns(
        [1, 2, 2, 1], gap="small", vertical_alignment="center"
    )

    with prev_col:
        if st.button("‹", key=f"{key}_prev", disabled=current <= 1,
                     use_container_width=True):
            st.session_state[state_key] = max(1, current - 1)
            st.rerun()

    with input_col:
        with st.container(key=f"{key}_nav_input"):
            jumped = st.number_input(
                "page", min_value=1, max_value=total_pages,
                value=current, step=1,
                label_visibility="collapsed",
                key=f"{key}_num",
            )
        if jumped != current:
            st.session_state[state_key] = int(jumped)
            st.rerun()

    with label_col:
        st.markdown(
            f'<span style="font-size:13px;'
            f'color:var(--taste-ink-soft);white-space:nowrap;">/ {total_pages}</span>',
            unsafe_allow_html=True,
        )

    with next_col:
        if st.button("›", key=f"{key}_next", disabled=current >= total_pages,
                     use_container_width=True):
            st.session_state[state_key] = min(total_pages, current + 1)
            st.rerun()

    return int(st.session_state[state_key])


def render_page_navigator_windowed(total_pages: int, key: str) -> int:
    """Windowed paginator: shows 10 page buttons at a time with Prev/Next window shift.

    Renders as a full-width horizontal row. Returns current 1-indexed page.
    State keys: _pgnav_{key} (current page), _pgwin_{key} (window start).
    """
    if total_pages <= 0:
        return 1

    page_key = f"_pgnav_{key}"
    win_key  = f"_pgwin_{key}"
    if page_key not in st.session_state:
        st.session_state[page_key] = 1
    if win_key not in st.session_state:
        st.session_state[win_key] = 1

    current   = int(st.session_state[page_key])

    # Window boundaries: 1–9, 10–19, 20–29, ..., 100–109, ...
    # win_start: 1 for pages 1-9, then multiples of 10 (10, 20, 30...)
    def _window_start_for(p: int) -> int:
        return 1 if p < 10 else (p // 10) * 10

    def _window_end_for(ws: int) -> int:
        return min(ws + 8 if ws == 1 else ws + 9, total_pages)

    win_start = _window_start_for(current)
    win_end   = _window_end_for(win_start)
    # Store win_start so prev/next can navigate
    st.session_state[win_key] = win_start

    def _go_prev_window():
        ws = int(st.session_state[win_key])
        new_win = 1 if ws <= 10 else ws - 10
        st.session_state[win_key]  = new_win
        st.session_state[page_key] = new_win

    def _go_next_window():
        ws = int(st.session_state[win_key])
        new_win = min((10 if ws == 1 else ws + 10), total_pages)
        st.session_state[win_key]  = new_win
        st.session_state[page_key] = new_win

    def _go_page(p: int):
        st.session_state[page_key] = p

    st.markdown(
        f"""<style>
        .stApp .st-key-{key}_pg{current} .stButton button {{
            background: var(--taste-ink);
            color: var(--taste-ground);
        }}
        </style>""",
        unsafe_allow_html=True,
    )

    with st.container(key=f"{key}_pgwrap"):
        with st.container(horizontal=True):
            st.button("Previous pages", key=f"{key}_pgprev",
                      on_click=_go_prev_window, disabled=(win_start == 1))
            for p in range(win_start, win_end + 1):
                st.button(str(p), key=f"{key}_pg{p}",
                          on_click=_go_page, args=[p])
            st.button("Next pages", key=f"{key}_pgnext",
                      on_click=_go_next_window, disabled=win_end >= total_pages)

    return int(st.session_state[page_key])


# ---------------------------------------------------------------------------
# Annotation card
# ---------------------------------------------------------------------------

_ANNOT_CATEGORIES = ["sdtm_mapping", "domain_label", "not_submitted", "note", "_exclude"]


def render_annotation_card(
    annot: AnnotationRecord,
    index: int,
    key_prefix: str,
    on_save,    # callable(updated: AnnotationRecord) -> None
    on_delete,  # callable() -> None
) -> None:
    """Use the same label layout as the annotation review panel."""
    label = f"**{annot.form_name or annot.domain}** · {annot.content or annot.anchor_text}"
    with st.container(key=f"annot_exp_{key_prefix}_{index}"):
        with st.expander(label, expanded=False):
            col1, col2 = st.columns(2)
            with col1:
                content = st.text_area(
                    "Content", value=annot.content,
                    key=f"{key_prefix}_{index}_content",
                )
                domain = st.text_input(
                    "Domain", value=annot.domain,
                    key=f"{key_prefix}_{index}_domain",
                )
                cat_idx = _ANNOT_CATEGORIES.index(annot.category) \
                    if annot.category in _ANNOT_CATEGORIES else 0
                category = st.selectbox(
                    "Category", _ANNOT_CATEGORIES, index=cat_idx,
                    key=f"{key_prefix}_{index}_category",
                )
            with col2:
                anchor_text = st.text_input(
                    "Anchor Text", value=annot.anchor_text,
                    key=f"{key_prefix}_{index}_anchor",
                )
                form_name = st.text_input(
                    "Form Name", value=annot.form_name,
                    key=f"{key_prefix}_{index}_form",
                )
                visit = st.text_input(
                    "Visit", value=annot.visit,
                    key=f"{key_prefix}_{index}_visit",
                )
            btn_save, btn_del, _ = st.columns([1, 1, 4], gap="small")
            with btn_save:
                if st.button("Save", key=f"{key_prefix}_{index}_save",
                             use_container_width=True):
                    on_save(annot.model_copy(update={
                        "content": content,
                        "domain": domain,
                        "category": category,
                        "anchor_text": anchor_text,
                        "form_name": form_name,
                        "visit": visit,
                    }))
            with btn_del:
                if st.button("Delete", key=f"{key_prefix}_{index}_del",
                             use_container_width=True):
                    on_delete()


# ---------------------------------------------------------------------------
# Field card
# ---------------------------------------------------------------------------

_FIELD_TYPES = ["text_field", "checkbox", "date_field", "table_row", "section_header"]


def render_field_card(
    field: FieldRecord,
    index: int,
    key_prefix: str,
    on_save,    # callable(updated: FieldRecord) -> None
    on_delete,  # callable() -> None
) -> None:
    """Use the same label layout as the field review panel."""
    suffix = field.label if field.form_name else field.field_type
    expander_label = f"**{field.form_name or field.label}** · {suffix}"
    with st.container(key=f"field_exp_{key_prefix}_{index}"):
        with st.expander(expander_label, expanded=False):
            col1, col2 = st.columns(2)
            with col1:
                label_val = st.text_input(
                    "Label", value=field.label,
                    key=f"{key_prefix}_{index}_label",
                )
                form_name = st.text_input(
                    "Form Name", value=field.form_name,
                    key=f"{key_prefix}_{index}_form",
                )
                visit = st.text_input(
                    "Visit", value=field.visit,
                    key=f"{key_prefix}_{index}_visit",
                )
            with col2:
                type_idx = _FIELD_TYPES.index(field.field_type) \
                    if field.field_type in _FIELD_TYPES else 0
                field_type = st.selectbox(
                    "Field Type", _FIELD_TYPES, index=type_idx,
                    key=f"{key_prefix}_{index}_type",
                )
            btn_save, btn_del, _ = st.columns([1, 1, 4], gap="small")
            with btn_save:
                if st.button("Save", key=f"{key_prefix}_{index}_save",
                             use_container_width=True):
                    on_save(field.model_copy(update={
                        "label": label_val,
                        "form_name": form_name,
                        "visit": visit,
                        "field_type": field_type,
                    }))
            with btn_del:
                if st.button("Delete", key=f"{key_prefix}_{index}_del",
                             use_container_width=True):
                    on_delete()


# ---------------------------------------------------------------------------
# Annotation row (compact, design-spec style)
# ---------------------------------------------------------------------------

def render_annotation_row(
    annot: AnnotationRecord,
    index: int,
    key_prefix: str,
    on_delete,  # callable() -> None
) -> None:
    """Compact annotation row with room for the full label."""
    domain = (annot.domain or annot.category or "—").upper()
    title = annot.form_name or annot.content or "—"
    subtitle = f"FreeText · Page {annot.page}"
    if annot.anchor_text:
        subtitle += f" · anchor: {annot.anchor_text}"
    row_html = (
        f'<span class="ui-badge">{escape(domain)}</span> {escape(title)}'
        f'<div class="ui-label">{escape(subtitle)}</div>'
    )
    col_row, col_btn = st.columns([10, 1], gap="small")
    with col_row:
        st.markdown(row_html, unsafe_allow_html=True)
    with col_btn:
        if st.button("✕", key=f"{key_prefix}_{index}_del", help="Delete annotation"):
            on_delete()


# ---------------------------------------------------------------------------
# Badges
# ---------------------------------------------------------------------------

def render_confidence_badge(confidence: float) -> None:
    """Render a monochrome progress-bar confidence widget (number above filled bar)."""
    fill_width = int(confidence * 64)
    st.markdown(
        f'<span style="display:inline-flex;flex-direction:column;align-items:center;gap:var(--xs);vertical-align:middle">'
        f'<span style="font:var(--caption);color:var(--taste-ink)">{confidence:.0%}</span>'
        f'<span style="display:inline-block;width:64px;height:6px;background:var(--taste-line-strong)">'
        f'<span style="display:block;width:{fill_width}px;height:6px;background:var(--taste-ink)"></span>'
        f'</span>'
        f'</span>',
        unsafe_allow_html=True,
    )


def render_match_type_badge(match_type: str) -> None:
    """Use the same labels as the summary above the table."""
    st.markdown(f'<span class="ui-badge">{escape(match_type)}</span>', unsafe_allow_html=True)


def render_breakdown(title: str, labels: list[str], counts: dict[str, int]) -> None:
    """Keep a breakdown's heading, labels and counts together when cards stack."""
    st.subheader(title)
    rows = "".join(
        f'<div class="ui-count"><span class="ui-badge">{escape(label)}</span>'
        f'<strong>{counts.get(label, 0)}</strong></div>'
        for label in labels
    )
    st.markdown(rows, unsafe_allow_html=True)


def render_totals(title: str, first: str, value: int | str, second: str, total: int) -> None:
    st.subheader(title)
    st.markdown(
        f'<div class="ui-label">{first}</div><div class="ui-value">{value}</div>'
        f'<div class="ui-label">{second}</div><div class="ui-value">{total}</div>',
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# PDF utilities
# ---------------------------------------------------------------------------

def _normalize_rect(rect: object) -> tuple[float, float, float, float] | tuple[()]:
    """Convert rect to a hash-safe 4-tuple of finite floats, or () when invalid."""
    if rect is None:
        return ()
    try:
        items = list(rect)  # type: ignore[arg-type]
    except TypeError:
        return ()
    if len(items) != 4:
        return ()
    try:
        coords = tuple(float(v) for v in items)
    except (TypeError, ValueError):
        return ()
    if not all(math.isfinite(v) for v in coords):
        return ()
    return coords  # type: ignore[return-value]


@functools.lru_cache(maxsize=32)
def _cached_page_dims_from_pdf(
    path_str: str,
    mtime_ns: int,
    size: int,
) -> dict[int, tuple[float, float]]:
    doc = fitz.open(path_str)
    try:
        return {
            i + 1: (page.rect.width, page.rect.height)
            for i, page in enumerate(doc)
        }
    finally:
        doc.close()


def get_page_dims_from_pdf(pdf_path: Path) -> dict[int, tuple[float, float]]:
    """Return {page_num (1-indexed): (width, height)} for all pages."""
    stat_res = Path(pdf_path).stat()
    return dict(_cached_page_dims_from_pdf(str(pdf_path), stat_res.st_mtime_ns, stat_res.st_size))


@functools.lru_cache(maxsize=64)
def _cached_render_page_with_box(
    path_str: str,
    mtime_ns: int,
    size: int,
    page_num: int,
    norm_rect: tuple[float, float, float, float] | tuple[()],
    width_px: int,
    zoom_to_box: bool,
) -> bytes | None:
    try:
        doc = fitz.open(path_str)
    except (RuntimeError, OSError):  # missing or damaged PDF: show no preview, keep the drawer usable
        return None
    try:
        if not 1 <= page_num <= doc.page_count:
            return None
        page = doc[page_num - 1]
        clip = None
        if len(norm_rect) == 4 and norm_rect[2] > norm_rect[0] and norm_rect[3] > norm_rect[1]:
            red = (0.84, 0.1, 0.13)
            box = fitz.Rect(norm_rect)
            page.draw_rect(box, color=red, fill=red, width=2.5, fill_opacity=0.14)
            if zoom_to_box:
                clip = _band_around(page, box)
        zoom = width_px / page.rect.width
        pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
        return pixmap.tobytes("png")
    finally:
        doc.close()


def render_page_with_box(
    pdf_path: Path,
    page_num: int,
    rect: list[float],
    width_px: int = 480,
    zoom_to_box: bool = False,
) -> bytes | None:
    """PNG of one page with `rect` highlighted, or None if the page can't be shown.

    `zoom_to_box` crops to a full-width band around the box. Draws on an in-memory
    copy; the file is never saved.
    """
    try:
        stat_res = Path(pdf_path).stat()
    except OSError:
        return None
    return _cached_render_page_with_box(
        str(pdf_path),
        stat_res.st_mtime_ns,
        stat_res.st_size,
        int(page_num),
        _normalize_rect(rect),
        int(width_px),
        bool(zoom_to_box),
    )


def _band_around(page: fitz.Page, box: fitz.Rect) -> fitz.Rect | None:
    """Full-width strip of `page` centred on `box`; None when the box is off the page."""
    shown = box * page.rotation_matrix  # boxes are unrotated coordinates, clips are not
    if not shown.intersects(page.rect):
        return None
    page_h = page.rect.height
    height = min(page_h, max(0.35 * page_h, 1.4 * shown.height))
    top = (shown.y0 + shown.y1 - height) / 2
    top = min(max(top, page.rect.y0), page.rect.y1 - height)
    return fitz.Rect(page.rect.x0, top, page.rect.x1, top + height)


@functools.lru_cache(maxsize=32)
def _cached_render_pdf_page_png(
    path_str: str,
    mtime_ns: int,
    size: int,
    page_num: int,
    target_height_px: int,
) -> bytes | None:
    try:
        doc = fitz.open(path_str)
    except (RuntimeError, OSError):
        return None
    try:
        if not 1 <= page_num <= doc.page_count:
            return None
        page = doc[page_num - 1]
        if page.rect.height <= 0 or target_height_px <= 0:
            return None
        zoom = target_height_px / page.rect.height
        pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pixmap.tobytes("png")
    finally:
        doc.close()


def render_pdf_page_png(
    pdf_path: Path,
    page_num: int,
    target_height_px: int,
) -> bytes | None:
    """PNG of one 1-indexed page scaled to `target_height_px`, or None if unreadable/OOB."""
    try:
        stat_res = Path(pdf_path).stat()
    except OSError:
        return None
    return _cached_render_pdf_page_png(
        str(pdf_path),
        stat_res.st_mtime_ns,
        stat_res.st_size,
        int(page_num),
        int(target_height_px),
    )


@functools.lru_cache(maxsize=32)
def _cached_pdf_page_count(path_str: str, mtime_ns: int, size: int) -> int:
    doc = fitz.open(path_str)
    try:
        return doc.page_count
    finally:
        doc.close()


def get_pdf_page_count(pdf_path: Path) -> int:
    """Return total page count of a PDF."""
    stat_res = Path(pdf_path).stat()
    return _cached_pdf_page_count(str(pdf_path), stat_res.st_mtime_ns, stat_res.st_size)


# ---------------------------------------------------------------------------
# Phase invalidation
# ---------------------------------------------------------------------------

def invalidate_phases(phase_numbers: list[int]) -> None:
    """Mark phases as incomplete and clear downstream state."""
    phases = st.session_state.setdefault("phases_complete", {1: False, 2: False, 3: False, 4: False})
    for n in phase_numbers:
        phases[n] = False
    if 3 in phase_numbers:
        st.session_state.pop("matches", None)
    if 4 in phase_numbers:
        st.session_state.pop("output_pdf_path", None)
        st.session_state.pop("qc_report", None)
        # arrow_matches is a Phase-4 output (resolve_arrows runs at Generate
        # time, not Phase 3) — invalidate it alongside qc_report/output_pdf_path.
        st.session_state.pop("arrow_matches", None)
