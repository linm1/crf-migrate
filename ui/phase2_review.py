"""Phase 2: Field extraction and review UI."""
import uuid
from pathlib import Path

import streamlit as st

from src.csv_handler import export_fields_csv, import_fields_csv
from src.field_parser import extract_fields
from src.models import FieldRecord
from ui.components import (
    FIELD_TYPES,
    get_pdf_page_count,
    invalidate_phases,
    render_breakdown,
    render_csv_topbar,
    render_field_editor_list,
    render_page_navigator_windowed,
    render_totals,
    run_with_loader,
)


def render_phase2(profiles_dir: Path) -> None:
    session = st.session_state.get("session")
    profile = st.session_state.get("profile")
    rule_engine = st.session_state.get("rule_engine")
    if profile is None or rule_engine is None:
        st.warning("No profile loaded. Go to Profile Editor to select a profile.")
        return

    fields = st.session_state.get("fields", [])

    def _commit(records: list[FieldRecord]) -> None:
        session.save_fields(records)
        st.session_state["fields"] = records

    render_csv_topbar(
        "Phase 2: Extract Fields", "p2", fields, session,
        export_fields_csv, import_fields_csv, "fields.csv",
        _commit, [3, 4], missing_label="fields",
    )

    c1, c2, c3 = st.columns(3, gap="small")
    with c1:
        _render_upload_card(session, profile, rule_engine)
    with c2:
        forms = len({f.form_name for f in fields if f.form_name})
        with st.container(border=True, key="p2_counts_card"):
            render_totals("Counts", "Forms", forms, "Fields", len(fields))
    with c3:
        by_type: dict[str, int] = {}
        for f in fields:
            by_type[f.field_type] = by_type.get(f.field_type, 0) + 1
        with st.container(border=True, key="p2_bytype_card"):
            render_breakdown("By Type", FIELD_TYPES, by_type)

    fields = st.session_state.get("fields", [])
    if not fields:
        return
    tgt_pdf = st.session_state.get("target_pdf_path")
    try:
        total_pages = get_pdf_page_count(tgt_pdf) if tgt_pdf and tgt_pdf.exists() else 1
    except Exception:
        total_pages = max((f.page for f in fields), default=1)

    st.subheader("Review Fields")
    pg = render_page_navigator_windowed(total_pages, key="phase2_nav")

    def _save(gidx: int, updated: FieldRecord) -> None:
        new_list = [updated if i == gidx else f for i, f in enumerate(st.session_state["fields"])]
        session.save_fields(new_list)
        st.session_state["fields"] = new_list
        invalidate_phases([3, 4])
        session.log_action("phase2_edit", {"count": len(new_list)})
        st.rerun()

    def _delete(gidx: int) -> None:
        new_list = [f for i, f in enumerate(st.session_state["fields"]) if i != gidx]
        session.save_fields(new_list)
        st.session_state["fields"] = new_list
        invalidate_phases([3, 4])
        st.rerun()

    render_field_editor_list(fields, pg, "p2", _save, _delete)
    with st.expander("Add New Field"):
        with st.form("p2_add_form"):
            lc, rc = st.columns(2)
            label = lc.text_input("Label")
            form_name = lc.text_input("Form Name")
            field_type = rc.selectbox("Field Type", FIELD_TYPES)
            visit = rc.text_input("Visit")
            if st.form_submit_button("Add Field") and label.strip():
                rec = FieldRecord(
                    id=str(uuid.uuid4()), page=1, label=label, form_name=form_name,
                    visit=visit, rect=[0.0, 0.0, 100.0, 20.0], field_type=field_type,
                )
                _commit(fields + [rec])
                invalidate_phases([3, 4])
                st.rerun()


def _render_upload_card(session, profile, rule_engine) -> None:
    with st.container(border=True, key="p2_upload_card"):
        st.subheader("Target CRF PDF")
        uploaded = st.file_uploader("Target CRF PDF", type=["pdf"], key="phase2_upload", label_visibility="collapsed")
        if uploaded is not None:
            pdf_path = session.workspace / "target_crf.pdf"
            pdf_path.write_bytes(uploaded.read())
            st.session_state["target_pdf_path"] = pdf_path
            st.session_state["target_pdf_name"] = uploaded.name
        tgt_pdf = st.session_state.get("target_pdf_path")
        if st.button("Extract Fields", use_container_width=True, key="p2_extract_btn", type="primary",
                     disabled=not bool(tgt_pdf and tgt_pdf.exists())):
            result: dict = {}

            def _work() -> None:
                try:
                    result["records"] = extract_fields(tgt_pdf, profile, rule_engine)
                except Exception as exc:
                    result["error"] = exc

            run_with_loader("Extracting…", _work)
            if "error" in result:
                st.error(f"Extraction failed: {result['error']}")
                return
            records = result["records"]
            session.save_fields(records)
            st.session_state["fields"] = records
            st.session_state["phases_complete"][2] = True
            invalidate_phases([3, 4])
            session.log_action("phase2_extract", {"count": len(records)})
            st.rerun()
