"""Phase 1: Annotation extraction and review UI."""
import uuid
from pathlib import Path

import streamlit as st

from src.csv_handler import export_annotations_csv, import_annotations_csv
from src.extractor import extract_annotations, extract_arrows
from src.field_parser import extract_fields
from src.models import AnnotationRecord, FieldRecord
from ui.components import (
    get_pdf_page_count, invalidate_phases, render_breakdown, render_csv_topbar,
    render_field_editor_list, render_page_navigator_windowed, render_totals, run_with_loader,
)

_ANNOT_CATEGORIES = ["sdtm_mapping", "domain_label", "not_submitted", "note", "_exclude"]


def _commit_annots(session, records: list[AnnotationRecord]) -> None:
    session.save_annotations(records)
    st.session_state["annotations"] = records
    invalidate_phases([3, 4])
    st.rerun()


def render_phase1(profiles_dir: Path) -> None:
    session, profile, rule_engine = st.session_state.get("session"), st.session_state.get("profile"), st.session_state.get("rule_engine")
    if profile is None or rule_engine is None:
        st.warning("No profile loaded. Go to Profile Editor to select a profile.")
        return
    annotations, source_fields = st.session_state.get("annotations", []), st.session_state.get("source_fields", [])
    render_csv_topbar(
        "Phase 1: Extract Annotations", "p1", annotations, session, export_annotations_csv, import_annotations_csv,
        "annotations.csv", lambda r: (session.save_annotations(r), st.session_state.__setitem__("annotations", r)),
        [3, 4], missing_label="annotations",
    )
    c1, c2, c3 = st.columns(3, gap="small")
    with c1:
        _render_upload_card(session, profile, rule_engine)
    with c2, st.container(border=True, key="p1_counts_card"):
        render_totals("Counts", "Annotations", len(annotations), "Fields", len(source_fields))
    with c3, st.container(border=True, key="p1_category_card"):
        counts: dict[str, int] = {}
        for a in annotations:
            counts[a.category] = counts.get(a.category, 0) + 1
        render_breakdown("By Category", _ANNOT_CATEGORIES, counts)

    annotations, source_fields = st.session_state.get("annotations", []), st.session_state.get("source_fields", [])
    if annotations or source_fields:
        _render_review_panel(annotations, source_fields, session, st.session_state.get("source_pdf_path"))


def _render_upload_card(session, profile, rule_engine) -> None:
    with st.container(border=True, key="p1_upload_card"):
        st.subheader("Source aCRF PDF")
        if (uploaded := st.file_uploader("Source aCRF PDF", type=["pdf"], key="phase1_upload", label_visibility="collapsed")) is not None:
            pdf_path = session.workspace / "source_acrf.pdf"
            pdf_path.write_bytes(uploaded.read())
            st.session_state["source_pdf_path"], st.session_state["source_pdf_name"] = pdf_path, uploaded.name
        src_pdf = st.session_state.get("source_pdf_path")
        if not st.button("Extract Annotations & Fields", use_container_width=True, key="p1_extract_btn", type="primary", disabled=not bool(src_pdf and src_pdf.exists())):
            return
        res: dict = {}

        def _work() -> None:
            try:
                res["records"] = extract_annotations(src_pdf, profile, rule_engine)
                res["fields"] = extract_fields(src_pdf, profile, rule_engine)
                res["arrows"], res["arrow_qc_issues"] = extract_arrows(src_pdf, res["records"], profile)
            except Exception as exc:
                res["error"] = exc

        run_with_loader("Extracting…", _work)
        if "error" in res:
            st.error(f"Extraction failed: {res['error']}")
            return
        session.save_annotations(res["records"])
        session.save_arrows(res["arrows"])
        st.session_state["annotations"], st.session_state["source_fields"], st.session_state["arrows"] = res["records"], res["fields"], res["arrows"]
        st.session_state["phases_complete"][1] = True
        session.log_action("phase1_extract", {"annotations": len(res["records"]), "fields": len(res["fields"])})
        session.log_action("phase1_extract_arrows", {"arrows": len(res["arrows"]), "qc_issues": res["arrow_qc_issues"]})
        invalidate_phases([3, 4])
        st.rerun()


def _render_review_panel(annotations: list[AnnotationRecord], source_fields: list[FieldRecord], session, source_pdf_path) -> None:
    try:
        total_pages = get_pdf_page_count(source_pdf_path) if source_pdf_path and source_pdf_path.exists() else 1
    except Exception:
        total_pages = max((a.page for a in annotations), default=1)
    tab_annot, tab_fields = st.tabs(["SDTM Annotations", "CRF Fields"])
    with tab_annot:
        pg = render_page_navigator_windowed(total_pages, key="p1_annot_nav")
        page_annots = [(i, a) for i, a in enumerate(annotations) if a.page == pg]
        if not page_annots:
            st.info(f"No annotations on page {pg}.")
        for local_idx, (global_idx, a) in enumerate(page_annots):
            k = f"p1_a_{a.id}_{st.session_state.get('_p1_csv_rev', 0)}"
            with st.container(key=f"p1_annot_p{pg}_{local_idx}"), st.expander(f"**{a.category or '—'}** · {(a.content or a.anchor_text) or '—'}", expanded=False):
                c1, c2 = st.columns(2)
                content = c1.text_area("Content", value=a.content, key=f"{k}_content")
                domain = c1.text_input("Domain", value=a.domain, key=f"{k}_domain")
                cats = _ANNOT_CATEGORIES if a.category in _ANNOT_CATEGORIES else [*_ANNOT_CATEGORIES, a.category]
                cat = c1.selectbox("Category", cats, index=cats.index(a.category), key=f"{k}_cat")
                anchor = c2.text_input("Anchor Text", value=a.anchor_text, key=f"{k}_anchor")
                form_name = c2.text_input("Form Name", value=a.form_name, key=f"{k}_form")
                visit = c2.text_input("Visit", value=a.visit, key=f"{k}_visit")
                b_save, b_del, _ = st.columns([1, 1, 4], gap="small")
                if b_save.button("Save", key=f"{k}_save", use_container_width=True):
                    upd = a.model_copy(update={"content": content, "domain": domain, "category": cat, "anchor_text": anchor, "form_name": form_name, "visit": visit})
                    _commit_annots(session, [upd if i == global_idx else x for i, x in enumerate(st.session_state["annotations"])])
                if b_del.button("Delete", key=f"{k}_del", use_container_width=True):
                    _commit_annots(session, [x for i, x in enumerate(st.session_state["annotations"]) if i != global_idx])
        with st.expander("Add New Annotation"), st.form("p1_add_form"):
            c1, c2 = st.columns(2)
            content, domain = c1.text_area("Content"), c1.text_input("Domain")
            cat, form_name, visit = c2.selectbox("Category", _ANNOT_CATEGORIES), c2.text_input("Form Name"), c2.text_input("Visit")
            if st.form_submit_button("Add Annotation") and content.strip():
                rec = AnnotationRecord(id=str(uuid.uuid4()), page=1, content=content, domain=domain, category=cat, matched_rule="manual", rect=[0.0, 0.0, 100.0, 20.0], anchor_text="", form_name=form_name, visit=visit)
                _commit_annots(session, annotations + [rec])
    with tab_fields:
        pg_f = render_page_navigator_windowed(total_pages, key="p1_fields_nav")
        render_field_editor_list(
            source_fields, pg_f, "p1",
            lambda gi, u: (st.session_state.__setitem__("source_fields", [u if i == gi else f for i, f in enumerate(st.session_state["source_fields"])]), st.rerun()),
            lambda gi: (st.session_state.__setitem__("source_fields", [f for i, f in enumerate(st.session_state["source_fields"]) if i != gi]), st.rerun()),
        )
