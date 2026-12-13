"""Stage 3 tests: stdlib CSV edge cases, UI PDF caches, and Phase 3 picker dedup."""
from __future__ import annotations

import ast
import contextlib
import csv
import math
from pathlib import Path
from unittest.mock import MagicMock, patch

import fitz
import pytest
from pydantic import ValidationError

from src.csv_handler import (
    export_annotations_csv,
    export_fields_csv,
    export_matches_csv,
    import_annotations_csv,
    import_fields_csv,
    import_matches_csv,
)
from src.models import AnnotationRecord, FieldRecord, MatchRecord, StyleInfo
import ui.components as components
import ui.phase3_review as phase3_review
import ui.phase4_review as phase4_review


def _make_pdf(path: Path, pages: list[tuple[float, float]], texts: list[str] | None = None) -> Path:
    doc = fitz.Document()
    try:
        for i, (w, h) in enumerate(pages):
            page = doc.new_page(width=w, height=h)
            if texts and i < len(texts):
                page.insert_text((40, 60), texts[i], fontsize=12, fontname="helv")
        doc.save(str(path))
    finally:
        doc.close()
    return path


def _bump_and_rewrite_pdf(path: Path, pages: list[tuple[float, float]], texts: list[str]) -> None:
    """Rewrite a PDF with changed content and ensure mtime_ns differs on fast filesystems."""
    old_stat = path.stat()
    _make_pdf(path, pages, texts)
    new_stat = path.stat()
    if new_stat.st_mtime_ns == old_stat.st_mtime_ns and new_stat.st_size == old_stat.st_size:
        import os

        os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000))


# ---------------------------------------------------------------------------
# 1. Stdlib CSV edge cases & zero-pandas guarantee
# ---------------------------------------------------------------------------


def test_csv_handler_does_not_import_pandas() -> None:
    csv_handler_path = Path(__file__).resolve().parent.parent / "src" / "csv_handler.py"
    tree = ast.parse(csv_handler_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "pandas" not in imported


def test_csv_empty_list_export_and_import_roundtrip(tmp_path: Path) -> None:
    a_csv = tmp_path / "empty_annots.csv"
    export_annotations_csv([], a_csv)
    with open(a_csv, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        assert list(reader.fieldnames or []) == list(AnnotationRecord.model_fields)
        assert list(reader) == []
    assert import_annotations_csv(a_csv, []) == ([], [])

    f_csv = tmp_path / "empty_fields.csv"
    export_fields_csv([], f_csv)
    with open(f_csv, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        assert list(reader.fieldnames or []) == list(FieldRecord.model_fields)
        assert list(reader) == []
    assert import_fields_csv(f_csv, []) == ([], [])

    m_csv = tmp_path / "empty_matches.csv"
    export_matches_csv([], m_csv)
    with open(m_csv, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        assert list(reader.fieldnames or []) == list(MatchRecord.model_fields)
        assert list(reader) == []
    assert import_matches_csv(m_csv, []) == ([], [])


@pytest.mark.parametrize("literal", ["NA", "N/A", "null", "None"])
def test_csv_preserves_na_and_null_like_literal_strings(tmp_path: Path, literal: str) -> None:
    annot = AnnotationRecord(
        id=f"a-{literal}",
        page=1,
        content=literal,
        domain=literal,
        category="sdtm_mapping",
        matched_rule=literal,
        rect=[10.0, 20.0, 100.0, 40.0],
        anchor_text=literal,
        anchor_rect=None,
        form_name=literal,
        visit=literal,
        style=StyleInfo(),
    )
    a_csv = tmp_path / "annots_literals.csv"
    export_annotations_csv([annot], a_csv)
    a_upd, a_flag = import_annotations_csv(a_csv, [annot])
    assert a_flag == []
    assert a_upd == [annot]

    field = FieldRecord(
        id=f"f-{literal}",
        page=1,
        label=literal,
        form_name=literal,
        visit=literal,
        rect=[10.0, 20.0, 80.0, 35.0],
        field_type="text_field",
    )
    f_csv = tmp_path / "fields_literals.csv"
    export_fields_csv([field], f_csv)
    f_upd, f_flag = import_fields_csv(f_csv, [field])
    assert f_flag == []
    assert f_upd == [field]

    match_none_fid = MatchRecord(
        annotation_id=f"a-{literal}",
        field_id=None,
        match_type=literal,
        confidence=0.5,
        target_rect=[0.0, 0.0, 10.0, 10.0],
        target_page=1,
        status="pending",
        user_notes=literal,
    )
    match_lit_fid = match_none_fid.model_copy(
        update={"annotation_id": f"a2-{literal}", "field_id": literal}
    )
    m_csv = tmp_path / "matches_literals.csv"
    export_matches_csv([match_none_fid, match_lit_fid], m_csv)
    m_upd, m_flag = import_matches_csv(m_csv, [match_none_fid, match_lit_fid])
    assert m_flag == []
    assert m_upd == [match_none_fid, match_lit_fid]


def test_csv_anchor_rect_empty_string_parses_to_none_and_quotes_unicode_roundtrip(tmp_path: Path) -> None:
    tricky = 'Line 1, "quoted"\nLine 2 · 中文字段 · café'
    annot = AnnotationRecord(
        id="a-tricky",
        page=2,
        content=tricky,
        domain="DM",
        category="sdtm_mapping",
        matched_rule='rule, "1"',
        rect=[1.0, 2.0, 3.0, 4.0],
        anchor_text=tricky,
        anchor_rect=None,
        form_name="Form, A",
        visit="V1\nV2",
        style=StyleInfo(),
    )
    a_csv = tmp_path / "tricky.csv"
    export_annotations_csv([annot], a_csv)

    # Rewrite anchor_rect as "" (user cleared cell in spreadsheet) and add a new row with float page
    with open(a_csv, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    rows[0]["anchor_rect"] = ""
    new_row = dict(rows[0])
    new_row["id"] = ""
    new_row["page"] = "3.0"
    new_row["content"] = "NEW_UNICODE_字段"
    rows.append(new_row)
    with open(a_csv, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    updated, flagged = import_annotations_csv(a_csv, [annot])
    assert flagged == []
    assert len(updated) == 2
    assert updated[0] == annot
    assert updated[1].page == 3
    assert updated[1].content == "NEW_UNICODE_字段"


def test_csv_ragged_rows_and_bad_page_fallback(tmp_path: Path) -> None:
    f_csv = tmp_path / "ragged_fields.csv"
    with open(f_csv, "w", encoding="utf-8", newline="") as f:
        f.write("id,page,label,form_name,visit,rect,field_type,page_width,page_height\n")
        # Short ragged row missing trailing columns + non-numeric page + empty id
        f.write(',badpage,Label Only,,,"[0, 0, 10, 10]",text_field\n')
    updated, flagged = import_fields_csv(f_csv, [])
    assert flagged == []
    assert len(updated) == 1
    assert updated[0].page == 1
    assert updated[0].label == "Label Only"
    assert updated[0].form_name == ""

    existing_match = MatchRecord(
        annotation_id="a1",
        field_id="f1",
        match_type="exact",
        confidence=1.0,
        target_rect=[10.0, 20.0, 80.0, 40.0],
        target_page=5,
        status="approved",
        placement_adjusted=True,
    )
    # Truncated MatchRecord row must fail validation loudly instead of resetting approved state
    m_csv = tmp_path / "ragged_matches.csv"
    with open(m_csv, "w", encoding="utf-8", newline="") as f:
        f.write("annotation_id,field_id,match_type,confidence,target_rect,target_page,status,user_notes,placement_adjusted\n")
        f.write('a1,,fuzzy,0.75,"[1.0, 2.0, 30.0, 20.0]"\n')
    with pytest.raises(ValidationError):
        import_matches_csv(m_csv, [existing_match])

    # Legacy 8-column header omitting placement_adjusted preserves target_page/status and defaults False
    legacy_csv = tmp_path / "legacy_matches.csv"
    with open(legacy_csv, "w", encoding="utf-8", newline="") as f:
        f.write("annotation_id,field_id,match_type,confidence,target_rect,target_page,status,user_notes\n")
        f.write('a1,f2,fuzzy,0.9,"[1.0, 2.0, 30.0, 20.0]",7,approved,ok\n')
    m_upd, m_flag = import_matches_csv(legacy_csv, [existing_match])
    assert m_flag == []
    assert m_upd[0].field_id == "f2"
    assert m_upd[0].target_page == 7
    assert m_upd[0].status == "approved"
    assert m_upd[0].placement_adjusted is False


def test_csv_utf8_bom_excel_roundtrip(tmp_path: Path) -> None:
    annot = AnnotationRecord(
        id="a-bom-1",
        page=1,
        content="OLD",
        domain="DM",
        category="sdtm_mapping",
        matched_rule="r1",
        rect=[1.0, 2.0, 30.0, 20.0],
        anchor_text="DOB",
        anchor_rect=None,
        form_name="DM",
        visit="V1",
        style=StyleInfo(),
    )
    a_csv = tmp_path / "annots_bom.csv"
    export_annotations_csv([annot], a_csv)
    a_csv.write_text(a_csv.read_text(encoding="utf-8").replace("OLD", "NEW_BOM", 1), encoding="utf-8-sig")
    a_upd, a_flag = import_annotations_csv(a_csv, [annot])
    assert a_flag == []
    assert len(a_upd) == 1
    assert a_upd[0].id == "a-bom-1"
    assert a_upd[0].content == "NEW_BOM"

    field = FieldRecord(
        id="f-bom-1",
        page=1,
        label="Old Label",
        form_name="DM",
        visit="V1",
        rect=[1.0, 2.0, 30.0, 20.0],
        field_type="text_field",
    )
    f_csv = tmp_path / "fields_bom.csv"
    export_fields_csv([field], f_csv)
    f_csv.write_text(f_csv.read_text(encoding="utf-8").replace("Old Label", "New Label", 1), encoding="utf-8-sig")
    f_upd, f_flag = import_fields_csv(f_csv, [field])
    assert f_flag == []
    assert len(f_upd) == 1
    assert f_upd[0].id == "f-bom-1"
    assert f_upd[0].label == "New Label"

    match = MatchRecord(
        annotation_id="a-bom-1",
        field_id="f-bom-1",
        match_type="exact",
        confidence=1.0,
        target_rect=[1.0, 2.0, 30.0, 20.0],
        target_page=1,
        status="pending",
    )
    m_csv = tmp_path / "matches_bom.csv"
    export_matches_csv([match], m_csv)
    m_csv.write_text(m_csv.read_text(encoding="utf-8").replace(",pending,", ",approved,", 1), encoding="utf-8-sig")
    m_upd, m_flag = import_matches_csv(m_csv, [match])
    assert m_flag == []
    assert len(m_upd) == 1
    assert m_upd[0].status == "approved"


# ---------------------------------------------------------------------------
# 2. UI PDF cache tests (ui/components.py & ui/phase4_review.py)
# ---------------------------------------------------------------------------


def test_get_pdf_page_count_caches_and_invalidates_on_change(tmp_path: Path) -> None:
    pdf_path = _make_pdf(tmp_path / "count.pdf", [(300, 400), (300, 400)], ["p1", "p2"])

    with patch.object(components.fitz, "open", wraps=fitz.open) as spy_open:
        assert components.get_pdf_page_count(pdf_path) == 2
        assert components.get_pdf_page_count(pdf_path) == 2
        assert components.get_pdf_page_count(pdf_path) == 2
        assert spy_open.call_count == 1

        _bump_and_rewrite_pdf(
            pdf_path,
            [(300, 400), (300, 400), (300, 400)],
            ["p1", "p2", "p3"],
        )
        assert components.get_pdf_page_count(pdf_path) == 3
        assert spy_open.call_count == 2


def test_get_page_dims_caches_returns_fresh_dict_and_invalidates(tmp_path: Path) -> None:
    pdf_path = _make_pdf(tmp_path / "dims.pdf", [(400, 500)], ["p1"])

    with patch.object(components.fitz, "open", wraps=fitz.open) as spy_open:
        d1 = components.get_page_dims_from_pdf(pdf_path)
        assert d1 == {1: (400.0, 500.0)}
        d1[1] = (999.0, 999.0)
        d1[99] = (1.0, 1.0)

        d2 = components.get_page_dims_from_pdf(pdf_path)
        assert d2 == {1: (400.0, 500.0)}
        assert spy_open.call_count == 1

        _bump_and_rewrite_pdf(pdf_path, [(612, 792), (595, 842)], ["p1-new", "p2-new"])
        d3 = components.get_page_dims_from_pdf(pdf_path)
        assert d3 == {1: (612.0, 792.0), 2: (595.0, 842.0)}
        assert spy_open.call_count == 2


def test_render_page_with_box_caches_handles_non_finite_and_invalidates(tmp_path: Path) -> None:
    pdf_path = _make_pdf(tmp_path / "box.pdf", [(400, 500)], ["hello"])

    with patch.object(components.fitz, "open", wraps=fitz.open) as spy_open:
        img1 = components.render_page_with_box(pdf_path, 1, [20.0, 20.0, 120.0, 80.0], width_px=240)
        img2 = components.render_page_with_box(pdf_path, 1, [20, 20, 120, 80], width_px=240)
        assert img1 is not None and img1.startswith(b"\x89PNG")
        assert img1 == img2
        assert spy_open.call_count == 1

        # Non-finite / malformed rects normalize to () safely and share cache entry
        nan_img1 = components.render_page_with_box(pdf_path, 1, [math.nan, 0.0, 10.0, 10.0], width_px=240)
        nan_img2 = components.render_page_with_box(pdf_path, 1, [1.0, 2.0], width_px=240)
        assert nan_img1 is not None and nan_img1 == nan_img2
        assert spy_open.call_count == 2

        _bump_and_rewrite_pdf(pdf_path, [(400, 500)], ["COMPLETELY DIFFERENT BIG TEXT"])
        img3 = components.render_page_with_box(pdf_path, 1, [20.0, 20.0, 120.0, 80.0], width_px=240)
        assert img3 is not None and img3 != img1
        assert spy_open.call_count == 3


def test_render_pdf_page_png_caches_invalidates_and_handles_errors(tmp_path: Path) -> None:
    assert components.render_pdf_page_png(tmp_path / "missing.pdf", 1, 400) is None

    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"not a valid pdf")
    assert components.render_pdf_page_png(bad_pdf, 1, 400) is None

    pdf_path = _make_pdf(tmp_path / "render.pdf", [(400, 500)], ["page one"])
    assert components.render_pdf_page_png(pdf_path, 0, 400) is None
    assert components.render_pdf_page_png(pdf_path, 2, 400) is None

    with patch.object(components.fitz, "open", wraps=fitz.open) as spy_open:
        p1 = components.render_pdf_page_png(pdf_path, 1, 500)
        p2 = components.render_pdf_page_png(pdf_path, 1, 500)
        assert p1 is not None and p1.startswith(b"\x89PNG")
        assert p1 == p2
        assert spy_open.call_count == 1

        _bump_and_rewrite_pdf(pdf_path, [(400, 500)], ["UPDATED PAGE ONE CONTENT"])
        p3 = components.render_pdf_page_png(pdf_path, 1, 500)
        assert p3 is not None and p3 != p1
        assert spy_open.call_count == 2


def test_phase4_render_pdf_preview_uses_cached_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf_path = _make_pdf(tmp_path / "p4_out.pdf", [(400, 600)], ["Phase 4 Preview"])

    mock_st = MagicMock()
    mock_st.session_state = {"p4_preview_height": 600}
    mock_st.slider.return_value = 600
    monkeypatch.setattr(phase4_review, "st", mock_st)
    monkeypatch.setattr(phase4_review, "render_page_navigator_windowed", lambda n, key: 1)

    with patch.object(components.fitz, "open", wraps=fitz.open) as spy_open:
        phase4_review._render_pdf_preview(pdf_path)
        phase4_review._render_pdf_preview(pdf_path)
        # Opened once for get_pdf_page_count and once for render_pdf_page_png across both reruns
        assert spy_open.call_count == 2
        assert mock_st.image.call_count == 2


# ---------------------------------------------------------------------------
# 3. Phase 3 _render_drawer_field_picker deduplication & O(F) top-3 ordering
# ---------------------------------------------------------------------------


def test_drawer_field_picker_dedups_scoring_and_preserves_stable_top3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    annot = AnnotationRecord(
        id="a1",
        page=1,
        content="BRTHDTC",
        domain="DM",
        category="sdtm_mapping",
        matched_rule="r1",
        rect=[10.0, 10.0, 90.0, 30.0],
        anchor_text="Date of Birth",
        form_name="DEMOGRAPHICS",
        visit="Screening",
    )
    match = MatchRecord(
        annotation_id="a1",
        field_id=None,
        match_type="unmatched",
        confidence=0.0,
        target_rect=[0.0, 0.0, 0.0, 0.0],
        target_page=0,
        status="re-pairing",
    )
    # 8 fields across 2 unique (label.lower(), visit.lower()) pairs, plus 2 distinct fields
    # Pair A ("Date of Birth", "Screening") -> 4 fields (tied top score -> first 3 in order must win)
    # Pair B ("Sex", "Baseline") -> 4 fields (lower score, varying case)
    fields = [
        FieldRecord(id="dob-1", page=1, label="Date of Birth", form_name="DEMOGRAPHICS", visit="Screening", rect=[10, 10, 50, 20], field_type="date_field"),
        FieldRecord(id="sex-1", page=1, label="Sex", form_name="DEMOGRAPHICS", visit="Baseline", rect=[10, 30, 50, 40], field_type="checkbox"),
        FieldRecord(id="dob-2", page=2, label="date of birth", form_name="DEMOGRAPHICS", visit="SCREENING", rect=[10, 10, 50, 20], field_type="date_field"),
        FieldRecord(id="sex-2", page=2, label="SEX", form_name="DEMOGRAPHICS", visit="baseline", rect=[10, 30, 50, 40], field_type="checkbox"),
        FieldRecord(id="dob-3", page=3, label="DATE OF BIRTH", form_name="VITALS", visit="screening", rect=[10, 10, 50, 20], field_type="date_field"),
        FieldRecord(id="sex-3", page=3, label="sex", form_name="VITALS", visit="Baseline", rect=[10, 30, 50, 40], field_type="checkbox"),
        FieldRecord(id="dob-4", page=4, label="Date of Birth", form_name="VITALS", visit="Screening", rect=[10, 10, 50, 20], field_type="date_field"),
        FieldRecord(id="other-1", page=4, label="Initials", form_name="DEMOGRAPHICS", visit="Screening", rect=[10, 50, 50, 60], field_type="text_field"),
    ]

    visit_boost = 5.0
    uncached_scores = {
        f.id: phase3_review._compute_predicted_confidence(annot, f, visit_boost)
        for f in fields
    }
    expected_top3_ids = [
        f.id
        for _, f in sorted(
            ((uncached_scores[f.id], f) for f in fields),
            key=lambda x: -x[0],
        )[:3]
    ]
    assert expected_top3_ids == ["dob-1", "dob-2", "dob-3"]

    mock_st = MagicMock()
    mock_st.session_state = {"_p3_drawer_selected": {}}
    mock_st.selectbox.return_value = "DEMOGRAPHICS"
    mock_st.text_input.return_value = ""
    mock_st.expander.side_effect = lambda *args, **kwargs: contextlib.nullcontext()
    monkeypatch.setattr(phase3_review, "st", mock_st)

    recorded_rows: list[tuple[str, str, float]] = []

    def _capture_row(annotation_id, score, f, chosen_field_id, section=""):
        recorded_rows.append((section, f.id, score))

    monkeypatch.setattr(phase3_review, "_render_field_row", _capture_row)

    with patch.object(
        phase3_review,
        "_compute_predicted_confidence",
        wraps=phase3_review._compute_predicted_confidence,
    ) as spy_score:
        phase3_review._render_drawer_field_picker(match, annot, fields, visit_boost, 0.5)
        # Only 3 unique (label.lower(), visit.lower()) pairs exist across all 8 fields
        assert spy_score.call_count == 3

    top_rows = [(fid, score) for sec, fid, score in recorded_rows if sec == "top"]
    assert [fid for fid, _ in top_rows] == expected_top3_ids
    for fid, score in top_rows:
        assert score == pytest.approx(uncached_scores[fid])

    browse_rows = [(fid, score) for sec, fid, score in recorded_rows if sec.startswith("browse_p")]
    assert [fid for fid, _ in browse_rows] == [
        f.id for f in fields if f.form_name == "DEMOGRAPHICS"
    ]
    for fid, score in browse_rows:
        assert score == pytest.approx(uncached_scores[fid])
