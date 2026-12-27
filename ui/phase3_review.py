"""Phase 3: Match review UI."""
from __future__ import annotations

import html as _html
from pathlib import Path

import streamlit as st
from rapidfuzz import fuzz as _fuzz, process as _process

from src.csv_handler import export_matches_csv, import_matches_csv
from src.matcher import _visit_match, apply_manual_match, batch_approve_exact, compute_target_rect, match_annotations
from src.models import AnnotationRecord, FieldRecord, MatchRecord
from src.pdf_utils import build_form_clusters_from_toc
from src.session import Session
from ui.components import (
    get_page_dims_from_pdf, invalidate_phases, render_breakdown, render_confidence_badge,
    render_csv_topbar, render_match_type_badge, render_page_navigator_windowed,
    render_page_with_box, render_totals, run_with_loader,
)

_DEFAULT_VISIT_BOOST, _DEFAULT_CROSS_FORM_THRESHOLD, _PREVIEW_WIDTH_PX = 5.0, 0.5, 960
_MATCH_TYPE_ORDER = ["exact", "fuzzy", "position_only", "unmatched", "manual"]
_FIELD_TYPE_BADGE: dict[str, tuple[str, str, str, str]] = {
    "text_field": ("TF", "#EEF2FF", "#C7D2FE", "#4F46E5"), "checkbox": ("CB", "#FEF9C3", "#FDE047", "#A16207"),
    "date_field": ("DF", "#F0FDF4", "#BBF7D0", "#16A34A"), "table_row": ("TR", "#F4EFEA", "#D4CEC8", "#6B7280"),
    "section_header": ("SH", "#F4EFEA", "#D4CEC8", "#383838"),
}


def _restore_filter_state(key: str, available_options: list[str], fallback_values: list[str]) -> list[str]:
    values = st.session_state.get(key, []) if key in st.session_state else fallback_values
    restored = [v for v in values if v in available_options]
    st.session_state[key] = restored
    return restored


def _compute_predicted_confidence(annot: AnnotationRecord, field: FieldRecord, visit_boost: float) -> float:
    return min((_fuzz.token_sort_ratio(annot.anchor_text, field.label) + visit_boost * _visit_match(annot.visit, field.visit)) / 100.0, 1.0)


def _score_fields(annot: AnnotationRecord, fields: list[FieldRecord], visit_boost: float) -> dict[str, float]:
    if not fields:
        return {}
    try:
        raw = _process.cdist([annot.anchor_text], [f.label for f in fields], scorer=_fuzz.token_sort_ratio)[0]
        return {f.id: min((float(s) + visit_boost * _visit_match(annot.visit, f.visit)) / 100.0, 1.0) for f, s in zip(fields, raw)}
    except Exception:
        return {f.id: _compute_predicted_confidence(annot, f, visit_boost) for f in fields}


def _field_display_label(field: FieldRecord | None) -> str:
    return "—" if field is None else f"{field.label}  ·  {field.form_name}  ·  p.{field.page}"


def _commit_matches(session: Session, records: list[MatchRecord], *, rerun: bool = True) -> None:
    session.save_matches(records)
    st.session_state["matches"] = records
    invalidate_phases([4])
    if rerun:
        st.rerun()


def render_phase3() -> None:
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
    profile, annotations = st.session_state.get("profile"), st.session_state.get("annotations", [])
    fields, matches = st.session_state.get("fields", []), st.session_state.get("matches", [])
    render_csv_topbar(
        "Phase 3: Match Annotations to Fields", "p3", matches, session, export_matches_csv, import_matches_csv,
        "matches.csv", lambda r: (session.save_matches(r), st.session_state.__setitem__("matches", r)),
        [4], confirm_delete=False, missing_label="matches",
    )
    c1, c2, c3 = st.columns(3, gap="small")
    with c1:
        _render_action_card(session, profile, annotations, fields)
    with c2, st.container(border=True, key="p3_rate_card"):
        exact = sum(1 for m in matches if m.match_type == "exact")
        render_totals("Exact Matches", "Exact match rate", f"{round(exact / len(annotations) * 100) if annotations else 0}%", "Exact matches", exact)
    with c3, st.container(border=True, key="p3_bytype_card"):
        counts = {mt: 0 for mt in _MATCH_TYPE_ORDER}
        for m in matches:
            if m.match_type in counts:
                counts[m.match_type] += 1
        render_breakdown("By Type", _MATCH_TYPE_ORDER, counts)
    if session is None:
        st.error("No active session. Please restart the app.")
        return
    _render_match_rows(_render_filters(matches, session), matches, session)


def _render_action_card(session: Session | None, profile, annotations: list[AnnotationRecord], fields: list[FieldRecord]) -> None:
    src_p, tgt_p = st.session_state.get("source_pdf_path"), st.session_state.get("target_pdf_path")
    src_n = _html.escape(st.session_state.get("source_pdf_name") or (Path(src_p).name if src_p else "—"))
    tgt_n = _html.escape(st.session_state.get("target_pdf_name") or (Path(tgt_p).name if tgt_p else "—"))
    no_sess = False
    with st.container(border=True, key="p3_action_card"):
        st.subheader("Match Files")
        st.markdown(f'<div class="ui-label">Source aCRF</div><div class="ui-filename">{src_n}</div><div class="ui-label">Target CRF</div><div class="ui-filename">{tgt_n}</div>', unsafe_allow_html=True)
        if st.button("Run Matching", key="p3_run_btn", type="primary", use_container_width=True):
            if not session:
                no_sess = True
            else:
                res: dict = {}

                def _work() -> None:
                    try:
                        res["matches"] = match_annotations(
                            annotations, fields, profile,
                            get_page_dims_from_pdf(src_p) if src_p else {},
                            get_page_dims_from_pdf(tgt_p) if tgt_p else {},
                            source_form_clusters=build_form_clusters_from_toc(src_p) if src_p else {},
                            target_form_clusters=build_form_clusters_from_toc(tgt_p) if tgt_p else {},
                        )
                    except Exception as exc:
                        res["error"] = exc

                run_with_loader("Running matching passes…", _work)
                if "error" in res:
                    st.error(f"Matching failed: {res['error']}")
                else:
                    st.session_state["phases_complete"][3] = True
                    session.log_action("phase3_match", {"count": len(res["matches"])})
                    _commit_matches(session, res["matches"])
    if no_sess:
        st.error("No active session. Please restart the app.")


def _render_filters(matches: list[MatchRecord], session: Session) -> list[MatchRecord]:
    all_types, all_statuses = sorted({m.match_type for m in matches}), sorted({m.status for m in matches})
    _restore_filter_state("p3_filter_type", all_types, [t for t in ("fuzzy", "position_only", "unmatched") if t in all_types])
    _restore_filter_state("p3_filter_status", all_statuses, [])
    t_col, s_col, ba_col = st.columns([3, 3, 2], vertical_alignment="bottom")
    sel_t = t_col.multiselect("Match Type", all_types, key="p3_filter_type", label_visibility="visible")
    sel_s = s_col.multiselect("Status", all_statuses, key="p3_filter_status", label_visibility="visible")
    pending = sum(1 for m in matches if m.match_type == "exact" and m.status == "pending")
    if pending and ba_col.button(f"Batch Approve Exact ({pending})", key="p3_batch_approve", use_container_width=True):
        _commit_matches(session, batch_approve_exact(matches))
    filtered = [] if (not sel_t and not sel_s) else [m for m in matches if (not sel_t or m.match_type in sel_t) and (not sel_s or m.status in sel_s)]
    st.caption(f"Showing {len(filtered)} of {len(matches)} matches")
    return filtered


def _render_match_rows(filtered: list[MatchRecord], all_matches: list[MatchRecord], session: Session) -> None:
    annot_by_id = {a.id: a for a in st.session_state.get("annotations", [])}
    field_by_id = {f.id: f for f in st.session_state.get("fields", [])}
    updated, match_index = list(all_matches), {m.annotation_id: i for i, m in enumerate(all_matches)}
    real = [m for m in filtered if m.field_id is not None and m.target_page >= 1]
    unassigned = [m for m in filtered if not (m.field_id is not None and m.target_page >= 1)]
    pages = sorted({m.target_page for m in real})
    if len(pages) > 1:
        cur_pg = pages[render_page_navigator_windowed(len(pages), key="p3_match_nav") - 1]
        real = [m for m in real if m.target_page == cur_pg]
    action_taken = False
    for m in unassigned + real:
        annot, field = annot_by_id.get(m.annotation_id), field_by_id.get(m.field_id) if m.field_id else None
        rk = f"row_{'repair' if m.status == 're-pairing' else 'manual' if m.match_type == 'manual' else 'std'}_{m.annotation_id}"
        with st.container(key=rk):
            c_type, c_src, c_tgt, c_conf, c_stat, c_act = st.columns([0.8, 2.5, 2.5, 1, 1.2, 0.35])
            with c_type:
                render_match_type_badge(m.match_type)
            c_src.markdown(f'<span class="match-label">{_html.escape(annot.content if annot else m.annotation_id)}</span>', unsafe_allow_html=True)
            sub = '<br><span class="ui-label">manually paired · rect recomputed</span>' if m.match_type == "manual" else ""
            c_tgt.markdown(f'<span class="match-label">{_html.escape(_field_display_label(field))}</span>{sub}', unsafe_allow_html=True)
            with c_conf:
                render_confidence_badge(m.confidence)
            if m.status in ("approved", "re-pairing"):
                c_stat.markdown(f'<span class="{"p3-status-approved" if m.status == "approved" else "p3-status-repairing"}">{m.status}</span>', unsafe_allow_html=True)
                if c_act.button("Re-pair", key=f"p3_repairopen_{m.annotation_id}", help="Re-pair this match" if m.status == "approved" else "Open re-pair panel", use_container_width=True):
                    if m.status == "approved":
                        updated[match_index[m.annotation_id]] = m.model_copy(update={"status": "re-pairing"})
                    st.session_state["_p3_drawer_id"], action_taken = m.annotation_id, True
    if action_taken:
        _commit_matches(session, updated)
    drawer_id = st.session_state.get("_p3_drawer_id")
    if drawer_id in match_index and drawer_id in annot_by_id:
        _render_repair_dialog(drawer_id)
    else:
        st.session_state["_p3_drawer_id"] = None


def _dismiss_repair_dialog() -> None:
    aid = st.session_state.get("_p3_drawer_id")
    st.session_state["_p3_drawer_id"] = None
    sel = dict(st.session_state.get("_p3_drawer_selected", {}))
    sel.pop(aid, None)
    st.session_state["_p3_drawer_selected"] = sel
    for prefix in ("p3_drawer_search_", "p3_drawer_form_", "_p3_zoom_"):
        st.session_state.pop(f"{prefix}{aid}", None)


@st.dialog("Re-pair field", width="large", dismissible=True, on_dismiss=_dismiss_repair_dialog)
def _render_repair_dialog(annotation_id: str) -> None:
    session: Session | None = st.session_state.get("session")
    matches: list[MatchRecord] = st.session_state.get("matches", [])
    annot = next((a for a in st.session_state.get("annotations", []) if a.id == annotation_id), None)
    match = next((m for m in matches if m.annotation_id == annotation_id), None)
    if session is None or match is None or annot is None:
        _dismiss_repair_dialog()
        st.rerun()
    fields: list[FieldRecord] = st.session_state.get("fields", [])
    profile = st.session_state.get("profile")
    v_boost = profile.matching_config.visit_boost if profile else _DEFAULT_VISIT_BOOST
    c_thr = profile.matching_config.fuzzy_cross_form_threshold if profile else _DEFAULT_CROSS_FORM_THRESHOLD
    chosen_id = st.session_state.get("_p3_drawer_selected", {}).get(annotation_id)
    chosen = next((f for f in fields if f.id == chosen_id), None) if chosen_id else None
    zoom_key = f"_p3_zoom_{annotation_id}"
    zoomed = st.session_state.get(zoom_key, False)
    stage, rail = st.columns(2)
    with stage:
        with st.container(border=True, key="p3_annotation_detail"):
            st.markdown(f"**{annot.content}**")
            st.caption(f"{annot.domain} · {annot.form_name} · p.{annot.page}")
            if annot.anchor_text and annot.anchor_text != annot.content:
                st.caption(annot.anchor_text)
        st.button("Show full page" if zoomed else "Zoom to box", key=f"p3_zoom_btn_{annotation_id}",
                  on_click=lambda k: st.session_state.__setitem__(k, not st.session_state.get(k, False)), args=(zoom_key,))
        _render_pair_preview(match, annot, chosen, fields, zoomed)
        if chosen:
            st.caption(f"Picked: {_field_display_label(chosen)}")
    with rail:
        with st.container(key="pair_actions"):
            skip_col, confirm_col = st.columns(2)
        if skip_col.button("Skip", key=f"p3_drawer_skip_{annotation_id}", use_container_width=True):
            _dismiss_repair_dialog()
            st.rerun()
        if confirm_col.button("Confirm", key=f"p3_confirm_repair_{annotation_id}", type="primary", disabled=chosen is None, use_container_width=True):
            new_matches = _confirm_repair(matches, annot, chosen, fields, v_boost)
            _dismiss_repair_dialog()
            _commit_matches(session, new_matches)
        _render_drawer_field_picker(match, annot, fields, v_boost, c_thr)


def _confirm_repair(matches: list[MatchRecord], annot: AnnotationRecord, chosen: FieldRecord, fields: list[FieldRecord], visit_boost: float) -> list[MatchRecord]:
    paired = apply_manual_match(list(matches), annot.id, chosen.id, compute_target_rect(annot, chosen, fields), chosen.page)
    pred = _compute_predicted_confidence(annot, chosen, visit_boost)
    return [m.model_copy(update={"confidence": pred}) if m.annotation_id == annot.id else m for m in paired]


def _toggle_field_pick(annotation_id: str, field_id: str) -> None:
    sel = dict(st.session_state.get("_p3_drawer_selected", {}))
    if sel.pop(annotation_id, None) != field_id:
        sel[annotation_id] = field_id
    st.session_state["_p3_drawer_selected"] = sel


def _render_field_row(annotation_id: str, score: float, f: FieldRecord, chosen_id: str | None, section: str = "") -> None:
    is_sel = f.id == chosen_id
    badge = _FIELD_TYPE_BADGE.get(f.field_type, ("??", "#F4EFEA", "#D4CEC8", "#383838"))[0]
    btn_key = f"{'p3_picksel' if is_sel else 'p3_pick'}{f'_{section}' if section else ''}_{annotation_id}_{f.id}"
    st.button(f"{'Selected · ' if is_sel else ''}[{badge}]\n**{f.label}**\n*{f.form_name} · p.{f.page}  → {score:.2f}*",
              key=btn_key, use_container_width=True, on_click=_toggle_field_pick, args=(annotation_id, f.id))


def _render_drawer_field_picker(m: MatchRecord, annot: AnnotationRecord, fields: list[FieldRecord], visit_boost: float, cross_form_threshold: float) -> str | None:
    chosen_id = st.session_state.get("_p3_drawer_selected", {}).get(m.annotation_id)
    scores = _score_fields(annot, fields, visit_boost)
    st.subheader("Top Suggestions")
    for score, f in sorted(((scores[f.id], f) for f in fields), key=lambda x: -x[0])[:3]:
        _render_field_row(m.annotation_id, score, f, chosen_id, section="top")
    st.markdown("---")
    st.subheader("Browse By Form")
    all_forms = sorted({f.form_name for f in fields})
    sel_form = st.selectbox("Form", all_forms, index=all_forms.index(annot.form_name) if annot.form_name in all_forms else 0,
                            key=f"p3_drawer_form_{m.annotation_id}", label_visibility="collapsed")
    q = st.text_input("Filter fields", placeholder="Filter fields", key=f"p3_drawer_search_{m.annotation_id}", label_visibility="collapsed")
    filtered_f = [f for f in fields if f.form_name == sel_form and (not q or q.lower() in f.label.lower())]
    for pg in sorted({f.page for f in filtered_f}):
        pg_f = [f for f in filtered_f if f.page == pg]
        with st.expander(f"Page {pg}  ·  {len(pg_f)} fields", expanded=False):
            for f in pg_f:
                _render_field_row(m.annotation_id, scores[f.id], f, chosen_id, section=f"browse_p{pg}")
    return chosen_id


def _render_pair_preview(m: MatchRecord, annot: AnnotationRecord, chosen: FieldRecord | None, fields: list[FieldRecord], zoomed: bool) -> None:
    tgt_pg, tgt_r = (chosen.page, compute_target_rect(annot, chosen, fields)) if chosen else (m.target_page, m.target_rect)
    panes = (("Before · source", st.session_state.get("source_pdf_path"), annot.page, annot.rect),
             ("After · target", st.session_state.get("target_pdf_path"), tgt_pg, tgt_r))
    with st.container(key="pair_preview"):
        cols = st.columns(2)
    for col, (lbl, path, pg, rect) in zip(cols, panes):
        with col:
            st.markdown(f'<div class="ui-label">{lbl} · p.{pg or "—"}</div>', unsafe_allow_html=True)
            png = render_page_with_box(path, pg, rect, width_px=_PREVIEW_WIDTH_PX, zoom_to_box=zoomed) if path and pg else None
            st.image(png, use_container_width=True) if png else st.caption("No page to show.")
