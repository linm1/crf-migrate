"""Phase 2: Field extraction and review UI."""
import uuid
from pathlib import Path

import streamlit as st

from src.csv_handler import export_fields_csv, import_fields_csv
from src.field_parser import extract_fields
from src.models import FieldRecord
from ui.components import (
    FIELD_TYPES,
    invalidate_phases,
    render_breakdown,
    render_csv_toolbar,
    render_field_editor_list,
    render_totals,
    resolve_total_pages,
    run_with_loader,
)


def _commit_fields(session, updated: list[FieldRecord], *, log_edit: bool = False) -> None:
    session.save_fields(updated)
    st.session_state["fields"] = updated
    invalidate_phases([3, 4])
    if log_edit:
        session.log_action("phase2_edit", {"count": len(updated)})
    st.rerun()


def render_phase2(profiles_dir: Path) -> None:
    """Render Phase 2: Extract Fields page."""
    session = st.session_state.get("session")
    profile = st.session_state.get("profile")
    rule_engine = st.session_state.get("rule_engine")

    if profile is None or rule_engine is None:
        st.warning("No profile loaded. Go to Profile Editor to select a profile.")
        return

    fields = st.session_state.get("fields", [])

    render_csv_toolbar(
        "Phase 2: Extract Fields",
        "p2",
        fields,
        session,
        "fields",
        export_fields_csv,
        import_fields_csv,
        session.save_fields if session else (lambda _: None),
        [3, 4],
        confirm_missing=True,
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
    if fields:
        _render_review_panel(fields, session, st.session_state.get("target_pdf_path"))


def _render_upload_card(session, profile, rule_engine) -> None:
    with st.container(border=True, key="p2_upload_card"):
        st.subheader("Target CRF PDF")
        uploaded = st.file_uploader(
            "Target CRF PDF", type=["pdf"],
            key="phase2_upload", label_visibility="collapsed",
        )
        if uploaded is not None:
            pdf_path = session.workspace / "target_crf.pdf"
            pdf_path.write_bytes(uploaded.read())
            st.session_state["target_pdf_path"] = pdf_path
            st.session_state["target_pdf_name"] = uploaded.name

        target_pdf_path = st.session_state.get("target_pdf_path")
        has_pdf = bool(target_pdf_path and target_pdf_path.exists())
        if st.button(
            "Extract Fields",
            use_container_width=True,
            key="p2_extract_btn", type="primary",
            disabled=not has_pdf,
        ):
            records, err = run_with_loader(
                "Extracting…",
                lambda: extract_fields(target_pdf_path, profile, rule_engine),
            )
            if err is not None:
                st.error(f"Extraction failed: {err}")
            else:
                session.save_fields(records)
                st.session_state["fields"] = records
                st.session_state["phases_complete"][2] = True
                invalidate_phases([3, 4])
                session.log_action("phase2_extract", {"count": len(records)})
                st.rerun()


def _render_review_panel(
    fields: list[FieldRecord],
    session,
    target_pdf_path,
) -> None:
    total_pages = resolve_total_pages(target_pdf_path, fields)
    st.subheader("Review Fields")

    def _save_field(idx: int, updated: FieldRecord) -> None:
        _commit_fields(
            session,
            [updated if i == idx else f for i, f in enumerate(st.session_state["fields"])],
            log_edit=True,
        )

    def _delete_field(idx: int) -> None:
        _commit_fields(
            session,
            [f for i, f in enumerate(st.session_state["fields"]) if i != idx],
        )

    render_field_editor_list(
        fields, total_pages,
        nav_key="phase2_nav", prefix="p2",
        on_save=_save_field, on_delete=_delete_field,
    )
    _render_add_field(fields, session)


def _render_add_field(fields: list[FieldRecord], session) -> None:
    with st.expander("Add New Field"):
        with st.form("p2_add_form"):
            col1, col2 = st.columns(2)
            with col1:
                label = st.text_input("Label")
                form_name = st.text_input("Form Name")
            with col2:
                field_type = st.selectbox("Field Type", FIELD_TYPES)
                visit = st.text_input("Visit")
            if st.form_submit_button("Add Field") and label.strip():
                new_record = FieldRecord(
                    id=str(uuid.uuid4()),
                    page=1,
                    label=label,
                    form_name=form_name,
                    visit=visit,
                    rect=[0.0, 0.0, 100.0, 20.0],
                    field_type=field_type,
                )
                _commit_fields(session, fields + [new_record])
