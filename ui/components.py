"""Shared UI widgets, cached PDF rendering helpers, and phase-invalidation utilities."""
import csv
from functools import lru_cache
from html import escape
from pathlib import Path
import threading
import time
from typing import Callable

import fitz  # PyMuPDF
import streamlit as st

from src.models import FieldRecord
from src.pdf_utils import unrotated_size
from ui.loader import clear_loader, loader_html

FIELD_TYPES = ["text_field", "checkbox", "date_field", "table_row", "section_header"]


def render_page_navigator_windowed(total_pages: int, key: str) -> int:
    """Windowed paginator showing up to 10 page buttons with Prev/Next window shifts."""
    if total_pages <= 0:
        return 1
    page_key, win_key = f"_pgnav_{key}", f"_pgwin_{key}"
    # A filter or a shorter PDF can leave the stored page past the end.
    current = st.session_state[page_key] = max(1, min(int(st.session_state.setdefault(page_key, 1)), total_pages))
    win_start = 1 if current < 10 else (current // 10) * 10
    win_end = min(win_start + (8 if win_start == 1 else 9), total_pages)
    st.session_state[win_key] = win_start

    def _shift(delta: int) -> None:
        ws = int(st.session_state[win_key])
        st.session_state[win_key] = st.session_state[page_key] = (1 if ws <= 10 else ws - 10) if delta < 0 else min((10 if ws == 1 else ws + 10), total_pages)

    st.markdown(f"<style>.stApp .st-key-{key}_pg{current} .stButton button {{background:var(--taste-ink);color:var(--taste-ground);}}</style>", unsafe_allow_html=True)
    with st.container(key=f"{key}_pgwrap"):
        with st.container(horizontal=True):
            st.button("Previous pages", key=f"{key}_pgprev", on_click=_shift, args=(-1,), disabled=(win_start == 1))
            for p in range(win_start, win_end + 1):
                st.button(str(p), key=f"{key}_pg{p}", on_click=st.session_state.__setitem__, args=(page_key, p))
            st.button("Next pages", key=f"{key}_pgnext", on_click=_shift, args=(1,), disabled=(win_end >= total_pages))
    return int(st.session_state[page_key])


def render_confidence_badge(confidence: float) -> None:
    st.markdown(
        '<span style="display:inline-flex;flex-direction:column;align-items:center;gap:var(--xs);vertical-align:middle">'
        f'<span style="font:var(--caption);color:var(--taste-ink)">{confidence:.0%}</span>'
        '<span style="display:inline-block;width:64px;height:6px;background:var(--taste-line-strong)">'
        f'<span style="display:block;width:{int(confidence * 64)}px;height:6px;background:var(--taste-ink)"></span></span></span>',
        unsafe_allow_html=True,
    )


def render_match_type_badge(match_type: str) -> None:
    st.markdown(f'<span class="ui-badge">{escape(match_type)}</span>', unsafe_allow_html=True)


def render_breakdown(title: str, labels: list[str], counts: dict[str, int]) -> None:
    st.subheader(title)
    st.markdown("".join(f'<div class="ui-count"><span class="ui-badge">{escape(l)}</span><strong>{counts.get(l, 0)}</strong></div>' for l in labels), unsafe_allow_html=True)


def render_totals(title: str, first: str, value: int | str, second: str, total: int) -> None:
    st.subheader(title)
    st.markdown(f'<div class="ui-label">{first}</div><div class="ui-value">{value}</div><div class="ui-label">{second}</div><div class="ui-value">{total}</div>', unsafe_allow_html=True)


def run_with_loader(message: str, work_fn: Callable[[], None]) -> None:
    ph = st.empty()
    ph.html(loader_html(message))
    t = threading.Thread(target=work_fn, daemon=True)
    t.start()
    while t.is_alive():
        time.sleep(0.05)
    t.join()
    clear_loader(ph)


def render_csv_topbar(
    title: str, key_prefix: str, records: list, session, export_fn: Callable, import_fn: Callable,
    file_name: str, on_commit: Callable[[list], None], invalidate: list[int],
    *, confirm_delete: bool = True, missing_label: str = "records",
) -> None:
    with st.container(key="page_toolbar"):
        t_col, tb_export, tb_import = st.columns([5, 1, 1])
        t_col.header(title)
    with tb_export:
        data, stem = b"", file_name.removesuffix(".csv")
        if records and session:
            fp, ck = (str(session.workspace), id(records), len(records)), f"_csv_cache_{key_prefix}"
            cached = st.session_state.get(ck)
            if cached and cached[0] == fp:
                data = cached[1]
            else:
                p = session.workspace / f"{stem}_export.csv"
                export_fn(records, p)
                data = p.read_bytes()
                st.session_state[ck] = (fp, data)
        st.download_button("Export CSV", data=data, file_name=file_name, mime="text/csv", key=f"{key_prefix}_export_btn", use_container_width=True, disabled=not bool(records and session))
    rev_key, note_key = f"_{key_prefix}_csv_rev", f"_{key_prefix}_csv_note"
    with tb_import:
        upload = st.file_uploader("Import CSV", type=["csv"], key=f"{key_prefix}_csv_upload_{st.session_state.get(rev_key, 0)}", label_visibility="collapsed")
    if note := st.session_state.pop(note_key, None):
        st.warning(note)
    if upload is None:
        return
    if not session:
        st.error("No active session — cannot import.")
        return
    if not records:
        if not confirm_delete:
            st.info("Run matching first before importing a CSV.")
        return
    csv_path = session.workspace / f"{stem}_import.csv"
    csv_path.write_bytes(upload.read())
    try:
        updated, flagged = import_fn(csv_path, records)
    except (ValueError, KeyError, csv.Error) as exc:
        st.error(f"Import failed: {exc}")
        return

    def _apply(result: list) -> None:
        # A new uploader key drops the file, so one upload is imported exactly once.
        st.session_state[rev_key] = st.session_state.get(rev_key, 0) + 1
        on_commit(result)
        invalidate_phases(invalidate)
        st.rerun()

    if flagged and confirm_delete:
        st.warning(f"{len(flagged)} existing {missing_label} missing from CSV: {', '.join(flagged[:5])}{'...' if len(flagged) > 5 else ''}")
        c1, c2 = st.columns(2)
        if c1.button("Confirm (remove missing)", key=f"{key_prefix}_csv_confirm"):
            _apply([r for r in updated if r.id not in flagged])
        if c2.button("Keep all", key=f"{key_prefix}_csv_keep"):
            _apply(updated)
    else:
        if flagged:
            st.session_state[note_key] = f"{len(flagged)} {missing_label} missing from CSV."
        _apply(updated)


def render_field_editor_list(
    fields: list[FieldRecord], selected_page: int, key_prefix: str,
    on_save: Callable[[int, FieldRecord], None], on_delete: Callable[[int], None],
) -> None:
    page_fields = [(i, f) for i, f in enumerate(fields) if f.page == selected_page]
    if not page_fields:
        st.info(f"No fields on page {selected_page}.")
        return
    for local_idx, (global_idx, field) in enumerate(page_fields):
        # Keyed by record and CSV revision so a widget never carries a value onto another or a re-imported record.
        k = f"{key_prefix}_f_{field.id}_{st.session_state.get(f'_{key_prefix}_csv_rev', 0)}"
        with st.container(key=f"{key_prefix}_field_p{selected_page}_{local_idx}"):
            with st.expander(f"**{field.field_type or '—'}** · {field.label or '—'}", expanded=False):
                c1, c2 = st.columns(2)
                with c1:
                    label_val = st.text_input("Label", value=field.label, key=f"{k}_label")
                    form_name = st.text_input("Form Name", value=field.form_name, key=f"{k}_form")
                    visit = st.text_input("Visit", value=field.visit, key=f"{k}_visit")
                with c2:
                    tidx = FIELD_TYPES.index(field.field_type) if field.field_type in FIELD_TYPES else 0
                    field_type = st.selectbox("Field Type", FIELD_TYPES, index=tidx, key=f"{k}_type")
                b_save, b_del, _ = st.columns([1, 1, 4], gap="small")
                if b_save.button("Save", key=f"{k}_save", use_container_width=True):
                    on_save(global_idx, field.model_copy(update={"label": label_val, "form_name": form_name, "visit": visit, "field_type": field_type}))
                if b_del.button("Delete", key=f"{k}_del", use_container_width=True):
                    on_delete(global_idx)


def _file_sig(pdf_path: Path) -> tuple[str, int, int] | None:
    try:
        info = pdf_path.stat()
        return (str(pdf_path), info.st_mtime_ns, info.st_size)
    except OSError:
        return None


def get_page_dims_from_pdf(pdf_path: Path) -> dict[int, tuple[float, float]]:
    with fitz.open(str(pdf_path)) as doc:
        return {i + 1: unrotated_size(doc[i]) for i in range(doc.page_count)}


@lru_cache(maxsize=32)
def _cached_page_count(sig: tuple[str, int, int]) -> int:
    with fitz.open(sig[0]) as doc:
        return doc.page_count


def get_pdf_page_count(pdf_path: Path) -> int:
    if (sig := _file_sig(pdf_path)) is not None:
        return _cached_page_count(sig)
    with fitz.open(str(pdf_path)) as doc:
        return doc.page_count


@lru_cache(maxsize=64)
def _render_page_cached(sig: tuple[str, int, int], page_num: int, rect: tuple[float, ...], width_px: int, zoom_to_box: bool) -> bytes | None:
    try:
        doc = fitz.open(sig[0])
    except (RuntimeError, OSError):
        return None
    try:
        if not 1 <= page_num <= doc.page_count:
            return None
        page, clip = doc[page_num - 1], None
        if len(rect) == 4 and rect[2] > rect[0] and rect[3] > rect[1]:
            red = (0.84, 0.1, 0.13)
            page.draw_rect(fitz.Rect(rect), color=red, fill=red, width=2.5, fill_opacity=0.14)
            clip = _band_around(page, fitz.Rect(rect)) if zoom_to_box else None
        zoom = width_px / page.rect.width
        return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False).tobytes("png")
    finally:
        doc.close()


def render_page_with_box(pdf_path: Path, page_num: int, rect: list[float], width_px: int = 480, zoom_to_box: bool = False) -> bytes | None:
    sig = _file_sig(pdf_path)
    return _render_page_cached(sig, page_num, tuple(rect), width_px, zoom_to_box) if sig is not None else None


def _band_around(page: fitz.Page, box: fitz.Rect) -> fitz.Rect | None:
    shown = box * page.rotation_matrix
    if not shown.intersects(page.rect):
        return None
    page_h = page.rect.height
    height = min(page_h, max(0.35 * page_h, 1.4 * shown.height))
    top = min(max((shown.y0 + shown.y1 - height) / 2, page.rect.y0), page.rect.y1 - height)
    return fitz.Rect(page.rect.x0, top, page.rect.x1, top + height)


def invalidate_phases(phase_numbers: list[int]) -> None:
    phases = st.session_state.setdefault("phases_complete", {1: False, 2: False, 3: False, 4: False})
    for n in phase_numbers:
        phases[n] = False
    if 3 in phase_numbers:
        st.session_state.pop("matches", None)
    if 4 in phase_numbers:
        for key in ("output_pdf_path", "qc_report", "arrow_matches"):
            st.session_state.pop(key, None)
