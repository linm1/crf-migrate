"""Phase 4: Output generation UI."""
from functools import lru_cache
import json
from pathlib import Path

import fitz
import streamlit as st

from src.matcher import resolve_arrows
from src.models import MatchRecord
from src.writer import write_annotations
from ui.components import get_pdf_page_count, render_page_navigator_windowed, run_with_loader


def render_phase4() -> None:
    if not st.session_state.get("phases_complete", {}).get(3):
        st.header("Phase 4: Generate Output aCRF")
        st.warning("Phase 3 must be complete before generating output.")
        return
    matches = st.session_state.get("matches", [])
    if not any(m.status == "approved" for m in matches):
        st.header("Phase 4: Generate Output aCRF")
        st.warning("No approved matches found. Go to Phase 3 to approve matches before generating output.")
        return
    _render_topbar(matches)
    output_pdf_path = st.session_state.get("output_pdf_path")
    if output_pdf_path and output_pdf_path.exists():
        _render_qc_summary(st.session_state.get("qc_report"))
        _render_pdf_preview(output_pdf_path)


def _render_qc_summary(qc_report: dict | None) -> None:
    if not qc_report:
        return

    def _n(val) -> int:
        return len(val) if isinstance(val, list) else int(val or 0)

    counts = (
        ("Written", qc_report.get("written")),
        ("Skipped", qc_report.get("skipped")),
        ("Unmatched", qc_report.get("unmatched_annotation_ids")),
        ("Still re-pairing", qc_report.get("re_pairing_annotation_ids")),
        ("Placement adjusted", qc_report.get("placement_adjusted_ids")),
    )
    for col, (label, val) in zip(st.columns(len(counts)), counts):
        col.metric(label, _n(val))
    if qc_report.get("arrows_total"):
        st.caption(
            f"Arrows: {_n(qc_report.get('arrows_written'))} written · "
            f"{_n(qc_report.get('arrows_skipped'))} skipped · "
            f"{_n(qc_report.get('arrow_review_recommended_ids'))} to review"
        )
    st.download_button(
        "Download QC report (JSON)", data=json.dumps(qc_report, indent=2),
        file_name="qc_report.json", mime="application/json", key="p4_qc_download_btn",
    )


def _render_topbar(matches: list[MatchRecord]) -> None:
    session = st.session_state.get("session")
    profile = st.session_state.get("profile")
    annotations = st.session_state.get("annotations", [])
    fields = st.session_state.get("fields", [])
    arrows = st.session_state.get("arrows", [])
    tgt_pdf = st.session_state.get("target_pdf_path")
    out_pdf = st.session_state.get("output_pdf_path")

    with st.container(key="page_toolbar"):
        title, tb_gen, tb_dl = st.columns([5, 1, 1])
        title.header("Phase 4: Generate Output aCRF")

    if tb_gen.button("Generate", key="p4_generate_btn", type="primary", use_container_width=True,
                     disabled=not session or tgt_pdf is None or not tgt_pdf.exists()):
        out_path = session.workspace / "output_acrf.pdf"
        result: dict = {}

        def _work() -> None:
            try:
                active_arrows = arrows if profile.arrows.enabled else []
                am = resolve_arrows(active_arrows, matches, fields, tgt_pdf, profile, annotations=annotations)
                result["arrow_matches"] = am
                result["qc_report"] = write_annotations(
                    tgt_pdf, out_path, matches, annotations, profile, arrows=active_arrows, arrow_matches=am
                )
            except Exception as exc:
                result["error"] = exc

        run_with_loader("Writing annotations to target PDF…", _work)
        if "error" in result:
            st.error(f"Output generation failed: {result['error']}")
        else:
            session.save_qc_report(result["qc_report"])
            session.save_arrow_matches(result["arrow_matches"])
            st.session_state["output_pdf_path"] = out_path
            st.session_state["qc_report"] = result["qc_report"]
            st.session_state["arrow_matches"] = result["arrow_matches"]
            st.session_state["phases_complete"][4] = True
            session.log_action("phase4_write", result["qc_report"])
            st.rerun()

    if out_pdf and out_pdf.exists():
        tb_dl.download_button(
            "Download PDF", data=out_pdf.read_bytes(), file_name="output_acrf.pdf",
            mime="application/pdf", key="p4_download_btn", use_container_width=True,
        )


@lru_cache(maxsize=32)
def _render_output_png(path_str: str, mtime_ns: int, size: int, page_idx: int, height: int) -> bytes:
    with fitz.open(path_str) as doc:
        page = doc[page_idx]
        zoom = height / page.rect.height
        return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("png")


def _render_pdf_preview(output_pdf_path: Path) -> None:
    st.markdown("---")
    st.subheader("Preview")
    page_count = get_pdf_page_count(output_pdf_path)
    st.session_state.setdefault("p4_preview_height", 800)
    height = st.slider("Viewer height (px)", min_value=400, max_value=1200, step=50, key="p4_preview_height")
    page_idx = render_page_navigator_windowed(page_count, key="p4_preview_nav") - 1
    info = output_pdf_path.stat()
    st.image(_render_output_png(str(output_pdf_path), info.st_mtime_ns, info.st_size, page_idx, height), use_container_width=True)
