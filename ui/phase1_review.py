"""Phase 1: Annotation extraction and review UI."""
import uuid
from pathlib import Path

import streamlit as st

from src.csv_handler import export_annotations_csv, import_annotations_csv
from src.extractor import extract_source_pdf
from src.models import AnnotationRecord, FieldRecord
from ui.components import (
    invalidate_phases,
    render_breakdown,
    render_csv_toolbar,
    render_field_editor_list,
    render_page_navigator_windowed,
    render_totals,
    resolve_total_pages,
    run_with_loader,
    unique_record_key,
)

_ANNOT_CATEGORIES = ["sdtm_mapping", "domain_label", "not_submitted", "note", "_exclude"]


def _commit_annotations(session, updated: list[AnnotationRecord]) -> None:
    session.save_annotations(updated)
    st.session_state["annotations"] = updated
    invalidate_phases([3, 4])
    st.rerun()


def render_phase1(profiles_dir: Path) -> None:
    """Render Phase 1: Extract Annotations page."""
    session = st.session_state.get("session")
    profile = st.session_state.get("profile")
    rule_engine = st.session_state.get("rule_engine")

    if profile is None or rule_engine is None:
        st.warning("No profile loaded. Go to Profile Editor to select a profile.")
        return

    annotations = st.session_state.get("annotations", [])
    source_fields = st.session_state.get("source_fields", [])

    render_csv_toolbar(
        "Phase 1: Extract Annotations",
        "p1",
        annotations,
        session,
        "annotations",
        export_annotations_csv,
        import_annotations_csv,
        session.save_annotations if session else (lambda _: None),
        [3, 4],
        confirm_missing=True,
    )

    c1, c2, c3 = st.columns(3, gap="small")
    with c1:
        _render_upload_card(session, profile, rule_engine)
    with c2:
        with st.container(border=True, key="p1_counts_card"):
            render_totals("Counts", "Annotations", len(annotations), "Fields", len(source_fields))
    with c3:
        by_category: dict[str, int] = {}
        for a in annotations:
            by_category[a.category] = by_category.get(a.category, 0) + 1
        with st.container(border=True, key="p1_category_card"):
            render_breakdown("By Category", _ANNOT_CATEGORIES, by_category)

    annotations = st.session_state.get("annotations", [])
    source_fields = st.session_state.get("source_fields", [])
    if annotations or source_fields:
        _render_review_panel(
            annotations, source_fields, session, st.session_state.get("source_pdf_path")
        )


def _render_upload_card(session, profile, rule_engine) -> None:
    with st.container(border=True, key="p1_upload_card"):
        st.subheader("Source aCRF PDF")
        uploaded = st.file_uploader(
            "Source aCRF PDF", type=["pdf"],
            key="phase1_upload", label_visibility="collapsed",
        )
        if uploaded is not None:
            pdf_path = session.workspace / "source_acrf.pdf"
            pdf_path.write_bytes(uploaded.read())
            st.session_state["source_pdf_path"] = pdf_path
            st.session_state["source_pdf_name"] = uploaded.name

        source_pdf_path = st.session_state.get("source_pdf_path")
        has_pdf = bool(source_pdf_path and source_pdf_path.exists())
        if st.button(
            "Extract Annotations & Fields",
            use_container_width=True,
            key="p1_extract_btn", type="primary",
            disabled=not has_pdf,
        ):
            res, err = run_with_loader(
                "Extracting…",
                lambda: extract_source_pdf(source_pdf_path, profile, rule_engine),
            )
            if err is not None:
                st.error(f"Extraction failed: {err}")
            else:
                records, fields, arrows, arrow_qc_issues = res
                session.save_annotations(records)
                session.save_arrows(arrows)
                st.session_state["annotations"] = records
                st.session_state["source_fields"] = fields
                st.session_state["arrows"] = arrows
                st.session_state["phases_complete"][1] = True
                invalidate_phases([3, 4])
                session.log_action("phase1_extract", {
                    "annotations": len(records),
                    "fields": len(fields),
                })
                session.log_action("phase1_extract_arrows", {
                    "arrows": len(arrows),
                    "qc_issues": arrow_qc_issues,
                })
                st.rerun()


def _render_review_panel(
    annotations: list[AnnotationRecord],
    source_fields: list[FieldRecord],
    session,
    source_pdf_path,
) -> None:
    total_pages = resolve_total_pages(source_pdf_path, [*annotations, *source_fields])
    tab_annot, tab_fields = st.tabs(["SDTM Annotations", "CRF Fields"])

    with tab_annot:
        selected_page = render_page_navigator_windowed(total_pages, key="p1_annot_nav")
        page_annots = [(i, a) for i, a in enumerate(annotations) if a.page == selected_page]
        if not page_annots:
            st.info(f"No annotations on page {selected_page}.")
        else:
            seen_keys: set[str] = set()
            for _local_idx, (global_idx, annot) in enumerate(page_annots):
                rec_key = unique_record_key(getattr(annot, "id", ""), global_idx, seen_keys)
                badge = annot.category or "—"
                suffix = (annot.content if annot.content else annot.anchor_text) or "—"
                with st.container(key=f"p1_annot_p{selected_page}_{rec_key}"):
                    with st.expander(f"**{badge}** · {suffix}", expanded=False):
                        c1, c2 = st.columns(2)
                        with c1:
                            content = st.text_area(
                                "Content", value=annot.content,
                                key=f"p1_a_p{selected_page}_{rec_key}_content",
                            )
                            domain = st.text_input(
                                "Domain", value=annot.domain,
                                key=f"p1_a_p{selected_page}_{rec_key}_domain",
                            )
                            cat_idx = (
                                _ANNOT_CATEGORIES.index(annot.category)
                                if annot.category in _ANNOT_CATEGORIES else 0
                            )
                            category = st.selectbox(
                                "Category", _ANNOT_CATEGORIES, index=cat_idx,
                                key=f"p1_a_p{selected_page}_{rec_key}_cat",
                            )
                        with c2:
                            anchor = st.text_input(
                                "Anchor Text", value=annot.anchor_text,
                                key=f"p1_a_p{selected_page}_{rec_key}_anchor",
                            )
                            form_name = st.text_input(
                                "Form Name", value=annot.form_name,
                                key=f"p1_a_p{selected_page}_{rec_key}_form",
                            )
                            visit = st.text_input(
                                "Visit", value=annot.visit,
                                key=f"p1_a_p{selected_page}_{rec_key}_visit",
                            )
                        btn_save, btn_del, _ = st.columns([1, 1, 4], gap="small")
                        with btn_save:
                            if st.button("Save", key=f"p1_a_p{selected_page}_{rec_key}_save",
                                         use_container_width=True):
                                updated = annot.model_copy(update={
                                    "content": content, "domain": domain,
                                    "category": category, "anchor_text": anchor,
                                    "form_name": form_name, "visit": visit,
                                })
                                _commit_annotations(session, [
                                    updated if i == global_idx else a
                                    for i, a in enumerate(st.session_state["annotations"])
                                ])
                        with btn_del:
                            if st.button("Delete", key=f"p1_a_p{selected_page}_{rec_key}_del",
                                         use_container_width=True):
                                _commit_annotations(session, [
                                    a for i, a in enumerate(st.session_state["annotations"])
                                    if i != global_idx
                                ])
        _render_add_annotation(annotations, session)

    with tab_fields:
        def _save_source_field(idx: int, updated: FieldRecord) -> None:
            st.session_state["source_fields"] = [
                updated if i == idx else f
                for i, f in enumerate(st.session_state["source_fields"])
            ]
            st.rerun()

        def _delete_source_field(idx: int) -> None:
            st.session_state["source_fields"] = [
                f for i, f in enumerate(st.session_state["source_fields"])
                if i != idx
            ]
            st.rerun()

        render_field_editor_list(
            source_fields, total_pages,
            nav_key="p1_fields_nav", prefix="p1",
            on_save=_save_source_field, on_delete=_delete_source_field,
        )


def _render_add_annotation(annotations: list[AnnotationRecord], session) -> None:
    with st.expander("Add New Annotation"):
        with st.form("p1_add_form"):
            col1, col2 = st.columns(2)
            with col1:
                content = st.text_area("Content")
                domain = st.text_input("Domain")
            with col2:
                category = st.selectbox("Category", _ANNOT_CATEGORIES)
                form_name = st.text_input("Form Name")
                visit = st.text_input("Visit")
            if st.form_submit_button("Add Annotation") and content.strip():
                new_record = AnnotationRecord(
                    id=str(uuid.uuid4()),
                    page=1,
                    content=content,
                    domain=domain,
                    category=category,
                    matched_rule="manual",
                    rect=[0.0, 0.0, 100.0, 20.0],
                    anchor_text="",
                    form_name=form_name,
                    visit=visit,
                )
                _commit_annotations(session, annotations + [new_record])
