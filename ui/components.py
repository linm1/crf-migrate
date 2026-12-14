"""Shared UI widgets and utility functions for CRF-Migrate."""
from __future__ import annotations

import functools
import hashlib
from html import escape
import math
from pathlib import Path
import threading
import time
from typing import Any, Callable, TypeVar

import fitz  # PyMuPDF
import streamlit as st

from src.models import FieldRecord
from ui.loader import clear_loader, loader_html

T = TypeVar("T")

FIELD_TYPES = ["text_field", "checkbox", "date_field", "table_row", "section_header"]


# ---------------------------------------------------------------------------
# Background task + loader seam
# ---------------------------------------------------------------------------


def run_with_loader(message: str, fn: Callable[[], T]) -> tuple[T | None, Exception | None]:
    """Run `fn` on a daemon thread while displaying the loader, always clearing it on exit."""
    loader_ph = st.empty()
    loader_ph.html(loader_html(message))
    outcome: dict[str, Any] = {}

    def _work() -> None:
        try:
            outcome["result"] = fn()
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=_work, daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            time.sleep(0.05)
        thread.join()
    finally:
        clear_loader(loader_ph)

    if "error" in outcome:
        return None, outcome["error"]
    return outcome.get("result"), None


# ---------------------------------------------------------------------------
# Shared CSV toolbar & paginated field editor seams
# ---------------------------------------------------------------------------


def _read_upload_bytes(upload: Any) -> bytes:
    """Read uploaded CSV bytes without exhausting Streamlit UploadedFile across reruns."""
    getvalue = getattr(upload, "getvalue", None)
    if callable(getvalue):
        data = getvalue()
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
    seek = getattr(upload, "seek", None)
    if callable(seek):
        try:
            seek(0)
        except Exception:
            pass
    return bytes(upload.read())


def render_csv_toolbar(
    title: str,
    key_prefix: str,
    records: list[Any],
    session: Any,
    state_key: str,
    export_fn: Callable[[list[Any], Path], None],
    import_fn: Callable[[Path, list[Any]], tuple[list[Any], list[str]]],
    save_fn: Callable[[list[Any]], None],
    invalidate: list[int],
    *,
    confirm_missing: bool = True,
    empty_import_message: str | None = None,
    noun: str | None = None,
) -> None:
    """Render page header with Export CSV / Import CSV toolbar and handle CSV import."""
    with st.container(key="page_toolbar"):
        title_col, tb_export, tb_import_btn = st.columns([5, 1, 1])
        title_col.header(title)

    with tb_export:
        export_data: bytes = b""
        if records and session:
            csv_path = session.workspace / f"{state_key}_export.csv"
            export_fn(records, csv_path)
            export_data = csv_path.read_bytes()
        st.download_button(
            "Export CSV",
            data=export_data,
            file_name=f"{state_key}.csv",
            mime="text/csv",
            key=f"{key_prefix}_export_btn",
            use_container_width=True,
            disabled=not bool(records and session),
        )

    with tb_import_btn:
        csv_upload = st.file_uploader(
            "Import CSV",
            type=["csv"],
            key=f"{key_prefix}_csv_upload",
            label_visibility="collapsed",
        )

    sig_key = f"_{key_prefix}_csv_sig"
    if csv_upload is None:
        st.session_state.pop(sig_key, None)
        return
    if not session:
        if empty_import_message:
            st.error("No active session — cannot import.")
        return
    if not records:
        if empty_import_message:
            st.info(empty_import_message)
        return

    try:
        raw_bytes = _read_upload_bytes(csv_upload)
    except Exception as exc:
        st.error(f"CSV import failed: {exc}")
        return

    fid = getattr(csv_upload, "file_id", None)
    fname = getattr(csv_upload, "name", None)
    upload_sig = (
        fid if isinstance(fid, (str, int)) else None,
        fname if isinstance(fname, str) else None,
        hashlib.sha256(raw_bytes).hexdigest(),
    )
    if st.session_state.get(sig_key) == upload_sig:
        return

    csv_path = session.workspace / f"{state_key}_import.csv"
    try:
        csv_path.write_bytes(raw_bytes)
        updated, flagged = import_fn(csv_path, records)
    except Exception as exc:
        st.error(f"CSV import failed: {exc}")
        return

    def _commit(rows: list[Any]) -> None:
        save_fn(rows)
        st.session_state[state_key] = rows
        st.session_state[sig_key] = upload_sig
        invalidate_phases(invalidate)
        st.rerun()

    label = noun or state_key
    if not flagged:
        _commit(updated)
        return
    if not confirm_missing:
        st.warning(f"{len(flagged)} {label} missing from CSV.")
        _commit(updated)
        return

    st.warning(
        f"{len(flagged)} existing {label} missing from CSV: "
        f"{', '.join(flagged[:5])}{'...' if len(flagged) > 5 else ''}"
    )
    c1, c2 = st.columns(2)
    if c1.button("Confirm (remove missing)", key=f"{key_prefix}_csv_confirm"):
        flagged_set = set(flagged)
        _commit([r for r in updated if getattr(r, "id", None) not in flagged_set])
    if c2.button("Keep all", key=f"{key_prefix}_csv_keep"):
        _commit(updated)


def resolve_total_pages(pdf_path: Path | None, records: list[Any]) -> int:
    """Return page count from `pdf_path`, falling back to max record page (min 1)."""
    if pdf_path is not None and Path(pdf_path).exists():
        try:
            return max(1, get_pdf_page_count(Path(pdf_path)))
        except Exception:
            pass
    return max(1, max((getattr(r, "page", 1) for r in records), default=1))


def unique_record_key(raw_id: str, fallback_idx: int, seen: set[str]) -> str:
    """Return a deterministic widget key unique within `seen`, preferring `raw_id`."""
    base = raw_id or f"idx_{fallback_idx}"
    candidate = base
    suffix = 1
    while candidate in seen:
        candidate = f"{base}__{suffix}"
        suffix += 1
    seen.add(candidate)
    return candidate


def render_field_editor_list(
    fields: list[FieldRecord],
    total_pages: int,
    *,
    nav_key: str,
    prefix: str,
    on_save: Callable[[int, FieldRecord], None],
    on_delete: Callable[[int], None],
) -> None:
    """Render paginated FieldRecord expanders with inline Save/Delete callbacks."""
    selected_page = render_page_navigator_windowed(total_pages, key=nav_key)
    page_fields = [(i, f) for i, f in enumerate(fields) if f.page == selected_page]
    if not page_fields:
        st.info(f"No fields on page {selected_page}.")
        return

    seen_keys: set[str] = set()
    for _local_idx, (global_idx, field) in enumerate(page_fields):
        rec_key = unique_record_key(getattr(field, "id", ""), global_idx, seen_keys)
        badge = field.field_type or "—"
        suffix = field.label if field.label else "—"
        expander_label = f"**{badge}** · {suffix}"
        with st.container(key=f"{prefix}_field_p{selected_page}_{rec_key}"):
            with st.expander(expander_label, expanded=False):
                c1, c2 = st.columns(2)
                with c1:
                    label_val = st.text_input(
                        "Label", value=field.label,
                        key=f"{prefix}_f_p{selected_page}_{rec_key}_label",
                    )
                    form_name = st.text_input(
                        "Form Name", value=field.form_name,
                        key=f"{prefix}_f_p{selected_page}_{rec_key}_form",
                    )
                    visit = st.text_input(
                        "Visit", value=field.visit,
                        key=f"{prefix}_f_p{selected_page}_{rec_key}_visit",
                    )
                with c2:
                    type_idx = (
                        FIELD_TYPES.index(field.field_type)
                        if field.field_type in FIELD_TYPES else 0
                    )
                    field_type = st.selectbox(
                        "Field Type", FIELD_TYPES, index=type_idx,
                        key=f"{prefix}_f_p{selected_page}_{rec_key}_type",
                    )
                btn_save, btn_del, _ = st.columns([1, 1, 4], gap="small")
                with btn_save:
                    if st.button("Save", key=f"{prefix}_f_p{selected_page}_{rec_key}_save",
                                 use_container_width=True):
                        on_save(global_idx, field.model_copy(update={
                            "label": label_val,
                            "form_name": form_name,
                            "visit": visit,
                            "field_type": field_type,
                        }))
                with btn_del:
                    if st.button("Delete", key=f"{prefix}_f_p{selected_page}_{rec_key}_del",
                                 use_container_width=True):
                        on_delete(global_idx)


# ---------------------------------------------------------------------------
# Page navigator
# ---------------------------------------------------------------------------


def render_page_navigator_windowed(total_pages: int, key: str) -> int:
    """Windowed paginator: shows 10 page buttons at a time with Prev/Next window shift.

    Renders as a full-width horizontal row. Returns current 1-indexed page.
    State keys: _pgnav_{key} (current page), _pgwin_{key} (window start).
    """
    if total_pages <= 0:
        return 1

    page_key = f"_pgnav_{key}"
    win_key = f"_pgwin_{key}"
    if page_key not in st.session_state:
        st.session_state[page_key] = 1
    if win_key not in st.session_state:
        st.session_state[win_key] = 1

    current = int(st.session_state[page_key])

    win_start = 1 if current < 10 else (current // 10) * 10
    win_end = min(win_start + 8 if win_start == 1 else win_start + 9, total_pages)
    st.session_state[win_key] = win_start

    def _go_prev_window() -> None:
        ws = int(st.session_state[win_key])
        new_win = 1 if ws <= 10 else ws - 10
        st.session_state[win_key] = new_win
        st.session_state[page_key] = new_win

    def _go_next_window() -> None:
        ws = int(st.session_state[win_key])
        new_win = min((10 if ws == 1 else ws + 10), total_pages)
        st.session_state[win_key] = new_win
        st.session_state[page_key] = new_win

    def _go_page(p: int) -> None:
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
# Badges & summary cards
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


def _pdf_stat_key(pdf_path: Path) -> tuple[str, int, int]:
    stat_res = Path(pdf_path).stat()
    return str(pdf_path), stat_res.st_mtime_ns, stat_res.st_size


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
    return dict(_cached_page_dims_from_pdf(*_pdf_stat_key(pdf_path)))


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
        key = _pdf_stat_key(pdf_path)
    except OSError:
        return None
    return _cached_render_page_with_box(
        *key,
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
        key = _pdf_stat_key(pdf_path)
    except OSError:
        return None
    return _cached_render_pdf_page_png(
        *key,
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
    return _cached_pdf_page_count(*_pdf_stat_key(pdf_path))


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
