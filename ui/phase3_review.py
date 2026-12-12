"""Phase 3: Match review UI."""
from __future__ import annotations

import html as _html
import threading
import time
from pathlib import Path

import streamlit as st
from rapidfuzz import fuzz as _fuzz

from src.csv_handler import export_matches_csv, import_matches_csv
from src.matcher import apply_manual_match, batch_approve_exact, compute_target_rect, match_annotations
from src.models import AnnotationRecord, FieldRecord, MatchRecord
from src.pdf_utils import build_form_clusters_from_toc
from src.session import Session
from ui.components import (
    render_breakdown,
    render_totals,
    get_page_dims_from_pdf,
    invalidate_phases,
    render_confidence_badge,
    render_match_type_badge,
    render_page_navigator_windowed,
    render_page_with_box,
)
from ui.loader import clear_loader, loader_html

_DEFAULT_VISIT_BOOST: float = 5.0
_DEFAULT_CROSS_FORM_THRESHOLD: float = 0.5
_HIGH_CONFIDENCE_THRESHOLD: float = 0.9

_MATCH_TYPE_ORDER = ["exact", "fuzzy", "position_only", "unmatched", "manual"]


def _restore_filter_state(
    key: str,
    available_options: list[str],
    fallback_values: list[str],
) -> list[str]:
    """Restore a multiselect from session state and drop unavailable values."""
    if key not in st.session_state:
        values = fallback_values
    else:
        values = st.session_state.get(key, [])

    restored = [value for value in values if value in available_options]
    st.session_state[key] = restored
    return restored


def _compute_predicted_confidence(
    annot: AnnotationRecord,
    field: FieldRecord,
    visit_boost: float,
) -> float:
    """Predict match confidence using the same formula as matcher fuzzy passes.

    Score = token_sort_ratio(anchor_text, label) + visit_boost × visit_match
    Normalised to 0.0–1.0, capped at 1.0.
    """
    raw = _fuzz.token_sort_ratio(annot.anchor_text, field.label)
    visit_a, visit_b = annot.visit.lower(), field.visit.lower()
    if visit_a and visit_b:
        if visit_a == visit_b:
            boost = visit_boost
        elif visit_a in visit_b or visit_b in visit_a:
            boost = visit_boost * 0.5
        else:
            boost = 0.0
    else:
        boost = 0.0
    return min((raw + boost) / 100.0, 1.0)


def _field_display_label(field: FieldRecord | None) -> str:
    """Format a FieldRecord as a human-readable string for display."""
    if field is None:
        return "—"
    return f"{field.label}  ·  {field.form_name}  ·  p.{field.page}"


# (label_text, fill, border, text_color) — matches Phase 2 field-type color system
_FIELD_TYPE_BADGE: dict[str, tuple[str, str, str, str]] = {
    "text_field":     ("TF", "#EEF2FF", "#C7D2FE", "#4F46E5"),
    "checkbox":       ("CB", "#FEF9C3", "#FDE047", "#A16207"),
    "date_field":     ("DF", "#F0FDF4", "#BBF7D0", "#16A34A"),
    "table_row":      ("TR", "#F4EFEA", "#D4CEC8", "#6B7280"),
    "section_header": ("SH", "#F4EFEA", "#D4CEC8", "#383838"),
}


def _render_topbar_p3(
    matches: list[MatchRecord],
    session: Session | None,
) -> None:
    """Topbar row: Export CSV and Import CSV buttons (Phase 2 style)."""
    with st.container(key="page_toolbar"):
        title, tb_export, tb_import_btn = st.columns([5, 1, 1])
        title.header("Phase 3: Match Annotations to Fields")

    with tb_export:
        _p3_export_data: bytes = b""
        if matches and session:
            csv_path = session.workspace / "matches_export.csv"
            export_matches_csv(matches, csv_path)
            _p3_export_data = csv_path.read_bytes()
        st.download_button(
            "Export CSV",
            data=_p3_export_data,
            file_name="matches.csv",
            mime="text/csv",
            key="p3_export_btn",
            use_container_width=True,
            disabled=not bool(matches and session),
        )

    with tb_import_btn:
        csv_upload = st.file_uploader(
            "Import CSV",
            type=["csv"],
            key="p3_csv_upload",
            label_visibility="collapsed",
        )

    if csv_upload is not None:
        if not session:
            st.error("No active session — cannot import.")
        elif not matches:
            st.info("Run matching first before importing a CSV.")
        else:
            csv_path = session.workspace / "matches_import.csv"
            csv_path.write_bytes(csv_upload.read())
            updated, flagged = import_matches_csv(csv_path, matches)
            if flagged:
                st.warning(f"{len(flagged)} matches missing from CSV.")
            session.save_matches(updated)
            st.session_state["matches"] = updated
            invalidate_phases([4])
            st.rerun()


def _render_action_card(
    session: Session | None,
    profile: object,
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
) -> None:
    """Card 1: Source/Target filenames + Run Matching button at bottom."""
    source_path = st.session_state.get("source_pdf_path")
    target_path = st.session_state.get("target_pdf_path")
    source_name = _html.escape(
        st.session_state.get("source_pdf_name")
        or (Path(source_path).name if source_path else "—")
    )
    target_name = _html.escape(
        st.session_state.get("target_pdf_name")
        or (Path(target_path).name if target_path else "—")
    )

    _no_session_error = False
    with st.container(border=True, key="p3_action_card"):
        st.subheader("Match Files")
        st.markdown(
            f'<div class="ui-label">Source aCRF</div><div class="ui-filename">{source_name}</div>'
            f'<div class="ui-label">Target CRF</div><div class="ui-filename">{target_name}</div>',
            unsafe_allow_html=True,
        )
        if st.button("Run Matching", key="p3_run_btn", type="primary", use_container_width=True):
            if not session:
                _no_session_error = True
            else:
                source_pdf_path = st.session_state.get("source_pdf_path")
                target_pdf_path = st.session_state.get("target_pdf_path")
                _loader_ph = st.empty()
                _loader_ph.html(loader_html("Running matching passes…"))

                _result: dict = {}

                def _work() -> None:
                    try:
                        source_dims = get_page_dims_from_pdf(source_pdf_path) if source_pdf_path else {}
                        target_dims = get_page_dims_from_pdf(target_pdf_path) if target_pdf_path else {}
                        src_clusters = build_form_clusters_from_toc(source_pdf_path) if source_pdf_path else {}
                        tgt_clusters = build_form_clusters_from_toc(target_pdf_path) if target_pdf_path else {}
                        _result["matches"] = match_annotations(
                            annotations, fields, profile, source_dims, target_dims,
                            source_form_clusters=src_clusters,
                            target_form_clusters=tgt_clusters,
                        )
                    except Exception as exc:
                        _result["error"] = exc

                _t = threading.Thread(target=_work, daemon=True)
                _t.start()
                while _t.is_alive():
                    time.sleep(0.05)
                _t.join()
                clear_loader(_loader_ph)

                if "error" in _result:
                    st.error(f"Matching failed: {_result['error']}")
                else:
                    new_matches = _result["matches"]
                    session.save_matches(new_matches)
                    st.session_state["matches"] = new_matches
                    st.session_state["phases_complete"][3] = True
                    invalidate_phases([4])
                    session.log_action("phase3_match", {"count": len(new_matches)})
                    st.rerun()
    if _no_session_error:
        st.error("No active session. Please restart the app.")


def _render_rate_card(matches: list[MatchRecord]) -> None:
    """Card 2: Match Rate % and exact count."""
    total_annotations = len(st.session_state.get("annotations", []))
    exact_count = len([m for m in matches if m.match_type == "exact"])
    pct = round(exact_count / total_annotations * 100) if total_annotations else 0

    with st.container(border=True, key="p3_rate_card"):
        render_totals("Exact Matches", "Exact match rate", f"{pct}%", "Exact matches", exact_count)


def _render_bytype_card_p3(matches: list[MatchRecord]) -> None:
    """Card 3: By Match Type breakdown with labeled rows."""
    type_counts: dict[str, int] = {mt: 0 for mt in _MATCH_TYPE_ORDER}
    for m in matches:
        if m.match_type in type_counts:
            type_counts[m.match_type] += 1

    with st.container(border=True, key="p3_bytype_card"):
        render_breakdown("By Type", _MATCH_TYPE_ORDER, type_counts)


def _render_cards(
    session: Session | None,
    profile: object,
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
    matches: list[MatchRecord],
) -> None:
    """Always-visible 3-column card row (Phase 2 pattern)."""
    _render_topbar_p3(matches, session)
    c1, c2, c3 = st.columns(3, gap="small")
    with c1:
        _render_action_card(session, profile, annotations, fields)
    with c2:
        _render_rate_card(matches)
    with c3:
        _render_bytype_card_p3(matches)


def render_phase3() -> None:
    """Render Phase 3: Match page."""
    phases = st.session_state.get("phases_complete", {})
    if not phases.get(1) or not phases.get(2):
        st.header("Phase 3: Match Annotations to Fields")
    if not phases.get(1):
        st.warning("Phase 1 must be complete before running matching.")
        return
    if not phases.get(2):
        st.warning("Phase 2 must be complete before running matching.")
        return

    session: Session | None = st.session_state.get("session")
    profile = st.session_state.get("profile")
    annotations: list[AnnotationRecord] = st.session_state.get("annotations", [])
    fields: list[FieldRecord] = st.session_state.get("fields", [])
    matches: list[MatchRecord] = st.session_state.get("matches", [])

    _render_cards(session, profile, annotations, fields, matches)

    if session is None:
        st.error("No active session. Please restart the app.")
        return

    filtered = _render_filters(matches, session)
    _render_match_rows(filtered, matches, session)


# ---------------------------------------------------------------------------
# D. Filters
# ---------------------------------------------------------------------------

def _render_filters(matches: list[MatchRecord], session: Session) -> list[MatchRecord]:
    all_types = sorted({m.match_type for m in matches})
    all_statuses = sorted({m.status for m in matches})

    _DEFAULT_TYPES = [t for t in ["fuzzy", "position_only", "unmatched"] if t in all_types]
    _restore_filter_state("p3_filter_type", all_types, _DEFAULT_TYPES)
    _restore_filter_state("p3_filter_status", all_statuses, [])

    t_col, s_col, ba_col = st.columns([3, 3, 2], vertical_alignment="bottom")
    with t_col:
        sel_types = st.multiselect("Match Type", all_types,
                                   key="p3_filter_type", label_visibility="visible")
    with s_col:
        sel_statuses = st.multiselect("Status", all_statuses,
                                      key="p3_filter_status", label_visibility="visible")
    with ba_col:
        pending_exact = [m for m in matches if m.match_type == "exact" and m.status == "pending"]
        if pending_exact:
            if st.button(f"Batch Approve Exact ({len(pending_exact)})",
                         key="p3_batch_approve", use_container_width=True):
                updated = batch_approve_exact(matches)
                session.save_matches(updated)
                st.session_state["matches"] = updated
                invalidate_phases([4])
                st.rerun()

    # Each active filter acts as a constraint; empty filter = no constraint on that axis.
    # Both empty → show nothing.
    if not sel_types and not sel_statuses:
        filtered = []
    else:
        filtered = [
            m for m in matches
            if (not sel_types or m.match_type in sel_types)
            and (not sel_statuses or m.status in sel_statuses)
        ]
    st.caption(f"Showing {len(filtered)} of {len(matches)} matches")
    return filtered


# ---------------------------------------------------------------------------
# E. Match rows
# ---------------------------------------------------------------------------

def _render_match_rows(
    filtered: list[MatchRecord],
    all_matches: list[MatchRecord],
    session: Session,
) -> None:
    annotations: list[AnnotationRecord] = st.session_state.get("annotations", [])
    annot_by_id = {a.id: a for a in annotations}
    fields: list[FieldRecord] = st.session_state.get("fields", [])
    field_by_id = {f.id: f for f in fields}
    profile = st.session_state.get("profile")
    visit_boost: float = profile.matching_config.visit_boost if profile else _DEFAULT_VISIT_BOOST
    cross_form_threshold: float = (
        profile.matching_config.fuzzy_cross_form_threshold if profile
        else _DEFAULT_CROSS_FORM_THRESHOLD
    )

    updated_matches = list(all_matches)
    match_index = {m.annotation_id: i for i, m in enumerate(all_matches)}
    drawer_id: str | None = st.session_state.get("_p3_drawer_id")

    # Page navigator — only meaningful for rows with a real target field.
    # Rows without a paired field (position_only / unmatched / pre-assignment)
    # have target_page set to source page or 0; grouping them by target_page
    # would lie about target geometry. Hide the nav when no real-target rows
    # exist, and pin unassigned rows to the top across all pages otherwise.
    real_rows = [m for m in filtered if m.field_id is not None and m.target_page >= 1]
    unassigned_rows = [m for m in filtered if not (m.field_id is not None and m.target_page >= 1)]
    page_groups = sorted({m.target_page for m in real_rows})
    if len(page_groups) > 1:
        selected_page = render_page_navigator_windowed(len(page_groups), key="p3_match_nav")
        current_page_val = page_groups[selected_page - 1]
        real_rows = [m for m in real_rows if m.target_page == current_page_val]
    filtered = unassigned_rows + real_rows

    # Decide layout: columns([2,1]) when drawer open, container() when closed
    if drawer_id and any(m.annotation_id == drawer_id for m in filtered):
        col_list, col_drawer = st.columns([2, 1], gap="medium")
    else:
        col_list = st.container()
        col_drawer = None

    action_taken = False

    with col_list:
        for m in filtered:
            annot = annot_by_id.get(m.annotation_id)
            field = field_by_id.get(m.field_id) if m.field_id else None
            annot_label = _html.escape(annot.content if annot else m.annotation_id)

            # Container key drives CSS styling
            if m.status == "re-pairing":
                row_key = f"row_repair_{m.annotation_id}"
            elif m.match_type == "manual":
                row_key = f"row_manual_{m.annotation_id}"
            else:
                row_key = f"row_std_{m.annotation_id}"

            with st.container(key=row_key):
                col_type, col1, col2, col3, col_status, col_action = st.columns(
                    [0.8, 2.5, 2.5, 1, 1.2, 0.35]
                )

                with col_type:
                    render_match_type_badge(m.match_type)

                with col1:
                    st.markdown(
                        f'<span class="match-label">{annot_label}</span>',
                        unsafe_allow_html=True,
                    )

                with col2:
                    field_lbl = _html.escape(_field_display_label(field))
                    form_sub = "manually paired · rect recomputed" if m.match_type == "manual" else ""
                    st.markdown(
                        f'<span class="match-label">{field_lbl}</span>'
                        + (f'<br><span class="ui-label">{form_sub}</span>' if form_sub else ""),
                        unsafe_allow_html=True,
                    )

                with col3:
                    render_confidence_badge(m.confidence)

                with col_status:
                    # Status badge
                    if m.status == "approved":
                        st.markdown('<span class="p3-status-approved">approved</span>', unsafe_allow_html=True)
                    elif m.status == "re-pairing":
                        st.markdown('<span class="p3-status-repairing">re-pairing</span>', unsafe_allow_html=True)

                with col_action:
                    if m.status == "approved":
                        # ↺ button to re-open as re-pairing
                        if st.button("Re-pair", key=f"p3_repairopen_{m.annotation_id}", help="Re-pair this match",
                                     use_container_width=True):
                            idx = match_index.get(m.annotation_id)
                            if idx is not None:
                                updated_matches[idx] = m.model_copy(update={"status": "re-pairing"})
                                st.session_state["_p3_drawer_id"] = m.annotation_id
                                action_taken = True
                    elif m.status == "re-pairing":
                        if st.button("Re-pair", key=f"p3_repairopen_{m.annotation_id}", help="Open re-pair panel",
                                     use_container_width=True):
                            st.session_state["_p3_drawer_id"] = m.annotation_id
                            action_taken = True

    # Render drawer in right column
    if col_drawer is not None and drawer_id:
        drawer_annot_id = drawer_id
        drawer_m = next((m for m in all_matches if m.annotation_id == drawer_annot_id), None)
        drawer_annot = annot_by_id.get(drawer_annot_id)
        if drawer_m and drawer_annot:
            with col_drawer:
                new_matches = _render_drawer_panel(
                    drawer_m, drawer_annot, fields, field_by_id,
                    updated_matches, match_index, visit_boost, cross_form_threshold,
                )
                if new_matches is not None:
                    updated_matches = new_matches
                    action_taken = True

    if action_taken:
        session.save_matches(updated_matches)
        st.session_state["matches"] = updated_matches
        invalidate_phases([4])
        st.rerun()


def _render_annotation_detail(
    m: MatchRecord,
    annot: AnnotationRecord,
    field_by_id: dict[str, FieldRecord],
) -> None:
    """Left panel: annotation context card — simplified."""
    with st.container(border=True, key="p3_annotation_detail"):
        st.markdown('<div class="ui-label">Annotation</div>', unsafe_allow_html=True)
        st.markdown(f"**{annot.content}**")
        st.caption(f"{annot.domain} in {annot.form_name}")
        st.caption(f"{annot.form_name} · p.{annot.page}")
        st.caption(annot.anchor_text or annot.content)


def _render_field_row(
    annotation_id: str,
    score: float,
    f: FieldRecord,
    chosen_field_id: str | None,
    section: str = "",
) -> None:
    """Render one selectable field row as a full-width clickable button card."""
    is_selected = f.id == chosen_field_id
    label_txt, _fill, _brd, _txt = _FIELD_TYPE_BADGE.get(
        f.field_type, ("??", "#F4EFEA", "#D4CEC8", "#383838")
    )
    sec = f"_{section}" if section else ""
    key_prefix = "p3_picksel" if is_selected else "p3_pick"
    btn_key = f"{key_prefix}{sec}_{annotation_id}_{f.id}"

    check = "Selected · " if is_selected else ""
    label = f"{check}[{label_txt}]\n**{f.label}**\n*{f.form_name} · p.{f.page}  → {score:.2f}*"

    if st.button(label, key=btn_key, use_container_width=True):
        sel = dict(st.session_state.get("_p3_drawer_selected", {}))
        if is_selected:
            sel.pop(annotation_id, None)
        else:
            sel[annotation_id] = f.id
        st.session_state["_p3_drawer_selected"] = sel
        st.rerun()


def _render_drawer_field_picker(
    m: MatchRecord,
    annot: AnnotationRecord,
    fields: list[FieldRecord],
    visit_boost: float,
    cross_form_threshold: float,
) -> str | None:
    """Drawer field picker: top suggestions + browse by form. Returns chosen field_id or None."""
    chosen_field_id: str | None = st.session_state.get("_p3_drawer_selected", {}).get(m.annotation_id)

    # Score all fields
    scored: list[tuple[float, FieldRecord]] = sorted(
        ((_compute_predicted_confidence(annot, f, visit_boost), f) for f in fields),
        key=lambda x: -x[0],
    )

    # Top suggestions
    st.subheader("Top Suggestions")
    for score, f in scored[:3]:
        _render_field_row(m.annotation_id, score, f, chosen_field_id, section="top")

    st.markdown("---")

    # Browse by Form
    st.subheader("Browse By Form")

    all_forms = sorted({f.form_name for f in fields})
    default_form_idx = 0
    if annot.form_name in all_forms:
        default_form_idx = all_forms.index(annot.form_name)

    selected_form = st.selectbox(
        "Form",
        all_forms,
        index=default_form_idx,
        key=f"p3_drawer_form_{m.annotation_id}",
        label_visibility="collapsed",
    )

    form_fields = [f for f in fields if f.form_name == selected_form]
    pages = sorted({f.page for f in form_fields})

    # Search / filter by field label
    search_text = st.text_input(
        "Filter fields",
        placeholder="Filter fields",
        key=f"p3_drawer_search_{m.annotation_id}",
        label_visibility="collapsed",
    )

    for page_num in pages:
        page_fields = [f for f in form_fields if f.page == page_num]
        if search_text:
            page_fields = [f for f in page_fields if search_text.lower() in f.label.lower()]
        if not page_fields:
            continue
        with st.expander(f"Page {page_num}  ·  {len(page_fields)} fields", expanded=False):
            for f in page_fields:
                score = _compute_predicted_confidence(annot, f, visit_boost)
                _render_field_row(m.annotation_id, score, f, chosen_field_id, section=f"browse_p{page_num}")

    return chosen_field_id


def _render_pair_preview(
    m: MatchRecord,
    annot: AnnotationRecord,
    chosen: FieldRecord | None,
    field_by_id: dict[str, FieldRecord],
) -> None:
    """Source page with the annotation boxed, beside the target page with its placement boxed.

    A picked field shows where Confirm would place the annotation (same compute_target_rect call).
    """
    source_path = st.session_state.get("source_pdf_path")
    target_path = st.session_state.get("target_pdf_path")
    if chosen is not None:
        target_page = chosen.page
        target_rect = compute_target_rect(annot, chosen, list(field_by_id.values()))
    else:
        target_page, target_rect = m.target_page, m.target_rect
    panes = (
        ("Source", source_path, annot.page, annot.rect),
        ("Target (picked field)" if chosen else "Target", target_path, target_page, target_rect),
    )
    with st.container(key="pair_preview"):
        columns = st.columns(2)
    for col, (label, path, page, rect) in zip(columns, panes):
        with col:
            st.markdown(f'<div class="ui-label">{label} · p.{page or "—"}</div>', unsafe_allow_html=True)
            png = render_page_with_box(path, page, rect) if path and page else None
            if png:
                st.image(png, use_container_width=True)
            else:
                st.caption("No page to show.")


def _render_drawer_panel(
    m: MatchRecord,
    annot: AnnotationRecord,
    fields: list[FieldRecord],
    field_by_id: dict[str, FieldRecord],
    updated_matches: list[MatchRecord],
    match_index: dict[str, int],
    visit_boost: float,
    cross_form_threshold: float = _DEFAULT_CROSS_FORM_THRESHOLD,
) -> list[MatchRecord] | None:
    """Render the right-column repair panel. Returns updated match list on Confirm, else None."""

    def _close_drawer() -> None:
        st.session_state["_p3_drawer_id"] = None
        st.session_state.pop(f"p3_drawer_search_{m.annotation_id}", None)
        sel = dict(st.session_state.get("_p3_drawer_selected", {}))
        sel.pop(m.annotation_id, None)
        st.session_state["_p3_drawer_selected"] = sel

    with st.container(key="p3_drawer_header_wrap", horizontal=True):
        st.subheader("Re-pair Field")
        if st.button("Close panel", key="p3_drawer_close"):
            _close_drawer()
            st.rerun()

    # ── Annotation context (simplified) ──
    _render_annotation_detail(m, annot, field_by_id)

    # chosen_field_id read from session state here so Confirm can be enabled/disabled
    chosen_field_id: str | None = st.session_state.get("_p3_drawer_selected", {}).get(m.annotation_id)
    _render_pair_preview(m, annot, field_by_id.get(chosen_field_id) if chosen_field_id else None, field_by_id)

    # ── Skip / Confirm — immediately below annotation, before suggestions ──
    with st.container(key="pair_actions"):
        skip_col, confirm_col = st.columns([1, 1])
    with skip_col:
        if st.button("Skip", key=f"p3_drawer_skip_{m.annotation_id}", use_container_width=True):
            _close_drawer()
            st.rerun()
    with confirm_col:
        if st.button(
            "Confirm",
            key=f"p3_confirm_repair_{m.annotation_id}",
            disabled=chosen_field_id is None,
            use_container_width=True,
        ):
            chosen_field = field_by_id.get(chosen_field_id) if chosen_field_id else None
            if chosen_field:
                new_rect = compute_target_rect(annot, chosen_field, list(field_by_id.values()))
                predicted = _compute_predicted_confidence(annot, chosen_field, visit_boost)
                new_list = apply_manual_match(
                    list(updated_matches),
                    m.annotation_id,
                    chosen_field.id,
                    new_rect,
                    chosen_field.page,
                )
                idx = match_index.get(m.annotation_id)
                if idx is not None:
                    new_list[idx] = new_list[idx].model_copy(update={"confidence": predicted})
                _close_drawer()
                return new_list

    st.markdown("---")

    # ── Scored field list (top suggestions + browse by form) ──
    _render_drawer_field_picker(m, annot, fields, visit_boost, cross_form_threshold)

    return None
