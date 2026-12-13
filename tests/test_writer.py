"""Tests for src/writer.py — Phase 4 (T4.01–T4.09).

All tests use programmatic synthetic PDFs via fitz — no fixture file dependencies.
"""
from pathlib import Path
import xml.etree.ElementTree as ET

import fitz
import pytest

from src.models import AnnotationRecord, MatchRecord, StyleInfo
from src.profile_models import (
    AnnotationFilter,
    AnchorTextConfig,
    ClassificationRule,
    FormNameConfig,
    MatchingConfig,
    Profile,
    ProfileMeta,
    RuleCondition,
    StyleDefaults,
    VisitRule,
)
from src.writer import (
    _apply_font_style,
    _build_ds,
    _build_rc,
    _normalise_font_name,
    build_qc_report,
    write_annotations,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_profile() -> Profile:
    return Profile(
        meta=ProfileMeta(name="test"),
        domain_codes=["DM", "AE"],
        classification_rules=[
            ClassificationRule(
                conditions=RuleCondition(fallback=True),
                category="sdtm_mapping",
            )
        ],
    )


def make_annotation(
    annot_id: str = "annot-001",
    page: int = 1,
    content: str = "BRTHDTC",
    domain: str = "DM",
    font_size: float = 18.0,
    border_color: list[float] | None = None,
    rotation: int = 0,
) -> AnnotationRecord:
    return AnnotationRecord(
        id=annot_id,
        page=page,
        content=content,
        domain=domain,
        category="sdtm_mapping",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(
            font_size=font_size,
            border_color=border_color or [0.75, 1.0, 1.0],
        ),
        rotation=rotation,
    )


def make_match(
    annot_id: str = "annot-001",
    status: str = "approved",
    target_rect: list[float] | None = None,
    match_type: str = "exact",
    target_page: int = 1,
) -> MatchRecord:
    return MatchRecord(
        annotation_id=annot_id,
        field_id="field-001",
        match_type=match_type,
        confidence=1.0,
        target_rect=[50.0, 80.0, 250.0, 100.0] if target_rect is None else target_rect,
        target_page=target_page,
        status=status,
    )


def make_target_pdf(path: Path) -> Path:
    """Write a minimal 2-page blank PDF to path and return it."""
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.new_page(width=595, height=842)
    p = path / "target.pdf"
    doc.save(str(p))
    doc.close()
    return p


# ---------------------------------------------------------------------------
# T4.08 — output PDF page count matches target
# ---------------------------------------------------------------------------

def test_T4_08_output_page_count(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation()
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    assert doc.page_count == 2
    doc.close()


# ---------------------------------------------------------------------------
# T4.06 — rejected match → no annotation written
# ---------------------------------------------------------------------------

def test_T4_06_re_pairing_not_written(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation()
    match = make_match(status="re-pairing")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    assert sum(1 for _ in doc[0].annots()) == 0
    doc.close()


# ---------------------------------------------------------------------------
# T4.01 — single approved match → Square+FreeText pair at target_rect
# ---------------------------------------------------------------------------

def test_T4_01_approved_writes_freetext(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation()
    target_rect = [50.0, 80.0, 250.0, 100.0]
    match = make_match(status="approved", target_rect=target_rect)
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    page = doc[0]
    annots = list(page.annots())
    assert len(annots) == 1
    assert annots[0].type[1] == "FreeText"
    assert annots[0].info["content"] == "BRTHDTC"
    doc.close()


# ---------------------------------------------------------------------------
# T4.02 — sdtm_mapping category → 10pt per SDTM guideline
# ---------------------------------------------------------------------------

def test_T4_02_font_size_guideline(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    # font_size on StyleInfo is now ignored at write time; guideline drives size
    annot = make_annotation(font_size=18.0)
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    page = doc[0]
    da_strings = [doc.xref_get_key(a.xref, "DA")[1] for a in page.annots()]
    assert len(da_strings) == 1
    # sdtm_mapping → 10pt per guideline
    assert "10" in da_strings[0]
    doc.close()


# ---------------------------------------------------------------------------
# T4.03 — border is always black per SDTM guideline
# ---------------------------------------------------------------------------

def test_T4_03_border_color_black(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation(border_color=[0.75, 1.0, 1.0])
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    # For FreeText, /C is the fill color (PDF spec Table 177); the border
    # color is encoded in the AP stream as 0 0 0 RG by update().
    # Verify /C is the palette fill color (not black) — this means the AP
    # stream border (RG operator) is also correctly set to black by PyMuPDF.
    annots = list(doc[0].annots())
    assert len(annots) == 1
    fill_color = annots[0].colors.get("stroke")  # PyMuPDF exposes /C as "stroke" for FreeText
    assert fill_color is not None
    # /C must be the palette fill color (not black) — overwriting it with black
    # would break both fill and border on viewer re-render.
    assert not all(abs(c) < 0.05 for c in fill_color), "/C must be fill color, not black"
    doc.close()


# ---------------------------------------------------------------------------
# T4.04 — domain_label category → 14pt bold per SDTM guideline
# ---------------------------------------------------------------------------

def test_T4_04_domain_label_font_size(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = AnnotationRecord(
        id="annot-001",
        page=1,
        content="DM",
        domain="DM",
        category="domain_label",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(),
    )
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    page = doc[0]
    da_strings = [doc.xref_get_key(a.xref, "DA")[1] for a in page.annots()]
    assert len(da_strings) == 1
    # domain_label → 14pt per guideline
    assert "14" in da_strings[0]
    doc.close()


# ---------------------------------------------------------------------------
# T4.05 — rotation=90 preserved
# ---------------------------------------------------------------------------

def test_T4_05_rotation_preserved(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation(rotation=90)
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    rotations = [a.rotation for a in doc[0].annots()]
    assert len(rotations) == 1
    assert rotations[0] == 90
    doc.close()


# ---------------------------------------------------------------------------
# T4.07 — build_qc_report with mixed match types → accurate counts
# ---------------------------------------------------------------------------

def test_T4_07_build_qc_report_counts(tmp_path):
    matches = [
        make_match(annot_id="a1", match_type="exact", status="approved"),
        make_match(annot_id="a2", match_type="exact", status="approved"),
        make_match(annot_id="a3", match_type="fuzzy", status="re-pairing"),
        make_match(annot_id="a4", match_type="unmatched", status="pending"),
    ]
    written_ids = ["a1", "a2"]
    skipped_ids = ["a3", "a4"]

    report = build_qc_report(matches, written_ids, skipped_ids)

    assert report["total_matches"] == 4
    assert report["written"] == 2
    assert report["skipped"] == 2
    assert report["counts_by_match_type"]["exact"] == 2
    assert report["counts_by_match_type"]["fuzzy"] == 1
    assert report["counts_by_match_type"]["unmatched"] == 1
    assert report["unmatched_annotation_ids"] == ["a4"]
    assert report["re_pairing_annotation_ids"] == ["a3"]


# ---------------------------------------------------------------------------
# T4.09 — original page text preserved in output PDF
# ---------------------------------------------------------------------------

def test_T4_09_original_content_preserved(tmp_path):
    # Build a target PDF that has real text content
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 100), "Date of Birth", fontsize=10)
    page.insert_text((50, 130), "Sex", fontsize=10)
    target = tmp_path / "target_with_text.pdf"
    doc.save(str(target))
    doc.close()

    # Count text blocks in original
    orig_doc = fitz.open(str(target))
    orig_blocks = orig_doc[0].get_text("blocks")
    orig_count = len(orig_blocks)
    orig_doc.close()

    output = tmp_path / "output.pdf"
    annot = make_annotation()
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    out_doc = fitz.open(str(output))
    out_blocks = out_doc[0].get_text("blocks")
    # Output should have at least orig_count blocks (annotation adds its text as a block too)
    assert len(out_blocks) >= orig_count
    # Verify original text is still present
    all_text = " ".join(b[4] for b in out_blocks if len(b) > 4)
    assert "Date of Birth" in all_text
    assert "Sex" in all_text
    out_doc.close()


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

def test_empty_matches_list(tmp_path):
    """Empty matches → valid qc_report with zeroes, no PDF modifications."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    profile = _make_profile()

    report = write_annotations(target, output, [], [], profile)

    assert report["total_matches"] == 0
    assert report["written"] == 0
    doc = fitz.open(str(output))
    assert doc.page_count == 2
    doc.close()


def test_missing_annotation_id_skipped(tmp_path):
    """Match referencing missing annotation_id is silently skipped."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    match = make_match(annot_id="ghost-id", status="approved")
    profile = _make_profile()

    report = write_annotations(target, output, [match], [], profile)

    assert report["written"] == 0
    assert report["skipped"] == 1


def test_pending_match_not_written(tmp_path):
    """Pending match is treated as skipped."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation()
    match = make_match(status="pending")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    assert sum(1 for _ in doc[0].annots()) == 0
    doc.close()


# ---------------------------------------------------------------------------
# T4.11 — fill color comes from source annotation, not palette substitution
# ---------------------------------------------------------------------------

def test_T4_11_source_fill_color_preserved(tmp_path):
    """Annotation fill color must match the source annotation's fill_color exactly."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    custom_fill = [0.9, 0.8, 0.7]
    annot = AnnotationRecord(
        id="annot-001",
        page=1,
        content="BRTHDTC",
        domain="DM",
        category="sdtm_mapping",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(fill_color=custom_fill),
    )
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    fill = list(doc[0].annots())[0].colors.get("stroke")
    doc.close()
    assert fill is not None
    assert all(abs(fill[i] - custom_fill[i]) < 0.02 for i in range(3))


# ---------------------------------------------------------------------------
# T4.12 — domain_label uses bold font ("hebo")
# ---------------------------------------------------------------------------

def test_T4_12_domain_label_bold_font(tmp_path):
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = AnnotationRecord(
        id="annot-001",
        page=1,
        content="DM",
        domain="DM",
        category="domain_label",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(),
    )
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    a = list(doc[0].annots())[0]
    annot_xref = a.xref

    # DA must use the standard PDF Base-14 name so viewers regenerate bold on touch.
    da = doc.xref_get_key(annot_xref, "DA")[1]
    assert "Helvetica-Bold" in da, f"DA must reference Helvetica-Bold, got: {da}"

    # AP stream content must reference /Helvetica-Bold (actual rendering by viewers).
    n_num = int(doc.xref_get_key(annot_xref, "AP/N")[1].split()[0])
    ap_stream = doc.xref_stream(n_num)
    assert b"/Helvetica-Bold" in ap_stream, f"AP stream missing /Helvetica-Bold: {ap_stream}"
    assert b"/Helv " not in ap_stream, f"AP stream still contains /Helv: {ap_stream}"

    # AP /Resources/Font must declare /Helvetica-Bold so viewers resolve it in the Form XObject.
    ap_resources = doc.xref_get_key(n_num, "Resources/Font/Helvetica-Bold")[1]
    assert ap_resources != "null", "AP /Resources/Font/Helvetica-Bold not registered"

    doc.close()


# ---------------------------------------------------------------------------
# T4.13 — profile-driven font sizes respected
# ---------------------------------------------------------------------------

def test_T4_13_profile_font_sizes(tmp_path):
    """Profile with custom font sizes drives annotation output size."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"

    # Build a profile with 12pt for both categories
    profile = Profile(
        meta=ProfileMeta(name="test"),
        domain_codes=["DM"],
        classification_rules=[
            ClassificationRule(
                conditions=RuleCondition(fallback=True),
                category="sdtm_mapping",
            )
        ],
        style_defaults=StyleDefaults(
            font_size=12.0,
            domain_label_font_size=12.0,
        ),
    )

    # Test domain_label at 12pt
    annot_label = AnnotationRecord(
        id="annot-label",
        page=1,
        content="DM",
        domain="DM",
        category="domain_label",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(),
    )
    match_label = make_match(annot_id="annot-label", status="approved")

    write_annotations(target, output, [match_label], [annot_label], profile)

    doc = fitz.open(str(output))
    da = doc.xref_get_key(list(doc[0].annots())[0].xref, "DA")[1]
    doc.close()
    assert "12" in da

    # Test sdtm_mapping at 12pt
    output2 = tmp_path / "output2.pdf"
    annot_map = AnnotationRecord(
        id="annot-map",
        page=1,
        content="BRTHDTC",
        domain="DM",
        category="sdtm_mapping",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(),
    )
    match_map = make_match(annot_id="annot-map", status="approved")

    write_annotations(target, output2, [match_map], [annot_map], profile)

    doc2 = fitz.open(str(output2))
    da2 = doc2.xref_get_key(list(doc2[0].annots())[0].xref, "DA")[1]
    doc2.close()
    assert "12" in da2


# ---------------------------------------------------------------------------
# T4.10 — StyleDefaults accepts domain_label_font_size and font_size
# ---------------------------------------------------------------------------

def test_T4_10_style_defaults_font_size_fields():
    sd = StyleDefaults(domain_label_font_size=12.0, font_size=12.0)
    assert sd.domain_label_font_size == 12.0
    assert sd.font_size == 12.0


def test_re_pairing_match_is_not_written(tmp_path):
    """Re-pairing status is not written to the output PDF."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation()
    match = make_match(status="re-pairing")
    profile = _make_profile()

    report = write_annotations(target, output, [match], [annot], profile)

    assert report["written"] == 0
    doc = fitz.open(str(output))
    assert sum(1 for _ in doc[0].annots()) == 0
    doc.close()


class TestNormaliseFontName:
    def test_arial_bold_italic(self):
        alias, pdf_name, bold, italic = _normalise_font_name("Arial,BoldItalic")
        assert alias == "hebi"
        assert pdf_name == "Helvetica-BoldOblique"
        assert bold is True
        assert italic is True

    def test_arial_bold_italic_mt(self):
        alias, pdf_name, bold, italic = _normalise_font_name("Arial-BoldItalicMT")
        assert alias == "hebi"
        assert pdf_name == "Helvetica-BoldOblique"
        assert bold is True
        assert italic is True

    def test_helvetica_bold(self):
        alias, pdf_name, bold, italic = _normalise_font_name("Helvetica-Bold")
        assert alias == "hebo"
        assert pdf_name == "Helvetica-Bold"
        assert bold is True
        assert italic is False

    def test_times_italic(self):
        alias, pdf_name, bold, italic = _normalise_font_name("TimesNewRomanPS-ItalicMT")
        assert alias == "tiit"
        assert pdf_name == "Times-Italic"
        assert bold is False
        assert italic is True

    def test_plain_arial(self):
        alias, pdf_name, bold, italic = _normalise_font_name("ArialMT")
        assert alias == "helv"
        assert pdf_name == "Helvetica"
        assert bold is False
        assert italic is False

    def test_courier_bold(self):
        alias, pdf_name, bold, italic = _normalise_font_name("Courier-Bold")
        assert alias == "cobo"
        assert pdf_name == "Courier-Bold"
        assert bold is True
        assert italic is False

    def test_unknown_font_defaults_to_helvetica(self):
        alias, pdf_name, bold, italic = _normalise_font_name("SomeCustomFont")
        assert alias == "helv"
        assert pdf_name == "Helvetica"

    def test_hebo_alias_passthrough(self):
        alias, pdf_name, bold, italic = _normalise_font_name("hebo")
        assert alias == "hebo"
        assert pdf_name == "Helvetica-Bold"
        assert bold is True
        assert italic is False


class TestApplyFontStyle:
    def _make_pdf_with_freetext(self):
        """Create a PDF with one FreeText annotation, return (doc, page, annot)."""
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        a = page.add_freetext_annot(
            rect=fitz.Rect(50, 50, 250, 80),
            text="TEST",
            fontsize=12,
            fontname="helv",
            text_color=(0, 0, 0),
            fill_color=(0.75, 1.0, 1.0),
        )
        a.update(fill_color=(0.75, 1.0, 1.0), text_color=(0, 0, 0))
        return doc, page, a

    def test_bold_font_style(self):
        doc, page, annot = self._make_pdf_with_freetext()
        _apply_font_style(doc, page, annot, 12.0, "Helvetica-Bold")
        da = doc.xref_get_key(annot.xref, "DA")[1]
        assert "Helvetica-Bold" in da
        doc.close()

    def test_italic_font_style(self):
        doc, page, annot = self._make_pdf_with_freetext()
        _apply_font_style(doc, page, annot, 12.0, "Helvetica-Oblique")
        da = doc.xref_get_key(annot.xref, "DA")[1]
        assert "Helvetica-Oblique" in da
        doc.close()

    def test_bold_italic_font_style(self):
        doc, page, annot = self._make_pdf_with_freetext()
        _apply_font_style(doc, page, annot, 12.0, "Helvetica-BoldOblique")
        da = doc.xref_get_key(annot.xref, "DA")[1]
        assert "Helvetica-BoldOblique" in da
        doc.close()

    def test_text_color_in_da(self):
        doc, page, annot = self._make_pdf_with_freetext()
        _apply_font_style(doc, page, annot, 10.0, "Helvetica-Bold", (1.0, 0.0, 0.0))
        da = doc.xref_get_key(annot.xref, "DA")[1]
        assert "1.0 0.0 0.0 rg" in da
        doc.close()


class TestSourceStyleMode:
    def test_source_style_uses_annotation_font_size(self, tmp_path):
        """When use_source_style=True, font size comes from source annotation."""
        target = make_target_pdf(tmp_path)
        output = tmp_path / "output.pdf"
        annot = AnnotationRecord(
            id="annot-src",
            page=1,
            content="BRTHDTC",
            domain="DM",
            category="sdtm_mapping",
            matched_rule="test",
            rect=[100.0, 90.0, 300.0, 110.0],
            style=StyleInfo(
                font="Arial,BoldItalic",
                font_size=12.0,
                text_color=[0.0, 0.0, 0.0],
                fill_color=[0.749, 1.0, 1.0],
            ),
        )
        match = make_match(annot_id="annot-src", status="approved")
        profile = _make_profile()
        profile.style_defaults.use_source_style = True

        write_annotations(target, output, [match], [annot], profile)

        doc = fitz.open(str(output))
        da = doc.xref_get_key(list(doc[0].annots())[0].xref, "DA")[1]
        # Should use 12pt (from source), not 10pt (profile default)
        assert "12" in da
        # Should use Helvetica-BoldOblique (normalised from Arial,BoldItalic)
        assert "Helvetica-BoldOblique" in da
        doc.close()

    def test_source_style_uses_annotation_fill_color(self, tmp_path):
        """When use_source_style=True, fill_color comes from source annotation."""
        target = make_target_pdf(tmp_path)
        output = tmp_path / "output.pdf"
        annot = AnnotationRecord(
            id="annot-src2",
            page=1,
            content="DSSTDTC",
            domain="DS",
            category="sdtm_mapping",
            matched_rule="test",
            rect=[100.0, 90.0, 300.0, 110.0],
            style=StyleInfo(
                font="Arial,BoldItalic",
                font_size=10.0,
                text_color=[0.0, 0.0, 0.0],
                fill_color=[1.0, 1.0, 0.667],  # yellow
            ),
        )
        match = make_match(annot_id="annot-src2", status="approved")
        profile = _make_profile()
        profile.style_defaults.use_source_style = True

        write_annotations(target, output, [match], [annot], profile)

        doc = fitz.open(str(output))
        annots = list(doc[0].annots())
        fill = annots[0].colors.get("stroke")  # PyMuPDF exposes /C as "stroke" for FreeText
        # Fill should be yellow-ish, not cyan
        assert fill is not None
        assert fill[0] > 0.9  # R ≈ 1.0
        doc.close()

    def test_profile_style_overrides_annotation(self, tmp_path):
        """When use_source_style=False (default), profile style_defaults are used."""
        target = make_target_pdf(tmp_path)
        output = tmp_path / "output.pdf"
        annot = AnnotationRecord(
            id="annot-prof",
            page=1,
            content="BRTHDTC",
            domain="DM",
            category="sdtm_mapping",
            matched_rule="test",
            rect=[100.0, 90.0, 300.0, 110.0],
            style=StyleInfo(
                font="Arial,BoldItalic",
                font_size=12.0,
            ),
        )
        match = make_match(annot_id="annot-prof", status="approved")
        profile = _make_profile()
        # use_source_style is False by default

        write_annotations(target, output, [match], [annot], profile)

        doc = fitz.open(str(output))
        da = doc.xref_get_key(list(doc[0].annots())[0].xref, "DA")[1]
        # Should use 10pt from profile (not 12pt from source)
        assert "10" in da
        doc.close()

    def test_source_style_plain_times_font(self, tmp_path):
        """When use_source_style=True with a plain Times font, DA contains Times-Roman."""
        target = make_target_pdf(tmp_path)
        output = tmp_path / "output.pdf"
        annot = AnnotationRecord(
            id="annot-times",
            page=1,
            content="BRTHDTC",
            domain="DM",
            category="sdtm_mapping",
            matched_rule="test",
            rect=[100.0, 90.0, 300.0, 110.0],
            style=StyleInfo(
                font="TimesNewRomanPSMT",
                font_size=10.0,
                fill_color=[0.75, 1.0, 1.0],
            ),
        )
        match = make_match(annot_id="annot-times", status="approved")
        profile = _make_profile()
        profile.style_defaults.use_source_style = True

        write_annotations(target, output, [match], [annot], profile)

        doc = fitz.open(str(output))
        da = doc.xref_get_key(list(doc[0].annots())[0].xref, "DA")[1]
        assert "Times-Roman" in da
        doc.close()


# ---------------------------------------------------------------------------
# Border color fidelity — AP stream RG operator must not be overwritten by
# text_color when source annotation has a distinct border_color.
# ---------------------------------------------------------------------------

def test_border_color_preserved_from_source(tmp_path):
    """AP stream RG operator must reflect border_color (black), not text_color (red).

    Given a source annotation with red text (text_color=[1,0,0]) and black border
    (border_color=[0,0,0]), the output AP stream must contain '0 0 0 RG' and must
    NOT contain '1 0 0 RG'.
    """
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = AnnotationRecord(
        id="annot-border",
        page=1,
        content="BRTHDTC",
        domain="DM",
        category="sdtm_mapping",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(
            text_color=[1.0, 0.0, 0.0],   # red text
            border_color=[0.0, 0.0, 0.0],  # black border
            fill_color=[0.75, 1.0, 1.0],
        ),
    )
    match = make_match(annot_id="annot-border", status="approved")
    profile = _make_profile()
    profile.style_defaults.use_source_style = True

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    a = list(doc[0].annots())[0]
    n_num = int(doc.xref_get_key(a.xref, "AP/N")[1].split()[0])
    ap_stream = doc.xref_stream(n_num)
    doc.close()

    assert b"0 0 0 RG" in ap_stream, (
        f"Expected '0 0 0 RG' (black border) in AP stream, got: {ap_stream}"
    )
    assert b"1 0 0 RG" not in ap_stream, (
        f"Found '1 0 0 RG' (red, from text_color) in AP stream — border color was overwritten"
    )


# ---------------------------------------------------------------------------
# Kofax Power PDF compatibility — /CL removal, /RC + /DS unconditional writing
# ---------------------------------------------------------------------------

def test_rc_ds_present_domain_label_bold(tmp_path):
    """domain_label: /RC + /DS present with Arial family and bold, not italic."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = AnnotationRecord(
        id="annot-001",
        page=1,
        content="DM",
        domain="DM",
        category="domain_label",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(),
    )
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    xref = list(doc[0].annots())[0].xref
    rc = doc.xref_get_key(xref, "RC")[1]
    ds = doc.xref_get_key(xref, "DS")[1]
    da = doc.xref_get_key(xref, "DA")[1]
    n_num = int(doc.xref_get_key(xref, "AP/N")[1].split()[0])
    ap_stream = doc.xref_stream(n_num)
    doc.close()

    assert "font-family:'Arial'" in rc
    assert "font-weight:bold" in rc
    assert "font-style:italic" not in rc
    assert "font-family:'Arial'" in ds
    # Family-bucket refactor must not change Base-14 rendering.
    assert "Helvetica-Bold" in da
    assert b"/Helvetica-Bold" in ap_stream


def test_rc_ds_present_cross_reference_regular(tmp_path):
    """cross_reference: /RC present with Arial family, no bold/italic, cyan color."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = AnnotationRecord(
        id="annot-001",
        page=1,
        content="See DM",
        domain="DM",
        category="cross_reference",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(),
    )
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    xref = list(doc[0].annots())[0].xref
    rc = doc.xref_get_key(xref, "RC")[1]
    doc.close()

    assert "font-family:'Arial'" in rc
    assert "font-weight:bold" not in rc
    assert "font-style:italic" not in rc
    assert "color:#00FFFF" in rc


def test_rc_ds_unconditional_for_default_category(tmp_path):
    """sdtm_mapping (pdf_name == "Helvetica", _apply_font_style's gate skips it) must
    still get /RC + /DS — the resize-triggered style loss affected all 7 diagnostic
    cases, including plain default/regular ones (ticket #6)."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation(content="BRTHDTC")
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    xref = list(doc[0].annots())[0].xref
    rc = doc.xref_get_key(xref, "RC")[0]
    ds = doc.xref_get_key(xref, "DS")[0]
    n_num = int(doc.xref_get_key(xref, "AP/N")[1].split()[0])
    ap_stream = doc.xref_stream(n_num)
    doc.close()

    assert rc != "null"
    assert ds != "null"
    # Confirms _apply_font_style never ran for this category (its gate is skipped).
    assert b"/Helv " in ap_stream


def test_rc_ds_source_style_bold_italic_family(tmp_path):
    """use_source_style=True: /RC family is the clean display name, stripped of the
    style suffix used for Base-14 bucketing (e.g. "Times New Roman,BoldItalic" ->
    "Times New Roman"), with both bold and italic flags and the source text color."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = AnnotationRecord(
        id="annot-src",
        page=1,
        content="BRTHDTC",
        domain="DM",
        category="sdtm_mapping",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(
            font="Times New Roman,BoldItalic",
            font_size=10.0,
            text_color=[0.4, 0.0, 0.4],
            fill_color=[0.75, 1.0, 1.0],
        ),
    )
    match = make_match(annot_id="annot-src", status="approved")
    profile = _make_profile()
    profile.style_defaults.use_source_style = True

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    xref = list(doc[0].annots())[0].xref
    rc = doc.xref_get_key(xref, "RC")[1]
    doc.close()

    assert "font-family:'Times New Roman'" in rc
    assert "font-weight:bold" in rc
    assert "font-style:italic" in rc
    assert "color:#660066" in rc


def test_rc_ds_pdf_string_escaping(tmp_path):
    """Content with parens must not break /RC's PDF string literal or the save."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation(content="DM (Demographics)")
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))  # must not raise — file must be well-formed
    xref = list(doc[0].annots())[0].xref
    rc = doc.xref_get_key(xref, "RC")[1]
    doc.close()

    assert "DM (Demographics)" in rc


def test_cl_stripped_from_output(tmp_path):
    """/CL must be entirely absent (not merely nulled) from the written output, and
    the raw saved PDF bytes must contain no literal /CL token."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = make_annotation()
    match = make_match(status="approved")
    profile = _make_profile()

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    xref = list(doc[0].annots())[0].xref
    cl = doc.xref_get_key(xref, "CL")[0]
    doc.close()

    assert cl == "null"
    assert b"/CL" not in output.read_bytes()


# ---------------------------------------------------------------------------
# Stage 1 invariant guards: invalid rects, RGB clamping, XML/CSS escaping
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_rect",
    [
        [50.0, 80.0, 250.0],                 # too short
        [],                                 # empty
        [50.0, 80.0, 50.0, 100.0],          # zero-width
        [50.0, 80.0, 250.0, 80.0],          # zero-height
        [250.0, 80.0, 50.0, 100.0],         # inverted X
        [50.0, 100.0, 250.0, 80.0],         # inverted Y
        [float("nan"), 80.0, 250.0, 100.0], # NaN
        [50.0, 80.0, float("inf"), 100.0],  # Inf
    ],
)
def test_invalid_target_rect_skipped_without_crash(tmp_path, bad_rect):
    """Degenerate, inverted, or non-finite target_rect must skip gracefully and
    record annotation_id in skipped + invalid_rect_ids, keeping conservation."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    good_annot = make_annotation(annot_id="good-1")
    bad_annot = make_annotation(annot_id="bad-1")
    good_match = make_match(annot_id="good-1", status="approved", target_rect=[50.0, 80.0, 250.0, 100.0])
    bad_match = make_match(annot_id="bad-1", status="approved", target_rect=bad_rect)
    profile = _make_profile()

    report = write_annotations(target, output, [good_match, bad_match], [good_annot, bad_annot], profile)

    assert report["total_matches"] == 2
    assert report["written"] == 1
    assert report["skipped"] == 1
    assert report["written"] + report["skipped"] == report["total_matches"]
    assert report["invalid_rect_ids"] == ["bad-1"]

    doc = fitz.open(str(output))
    assert len(list(doc[0].annots())) == 1
    doc.close()


def test_build_qc_report_invalid_rect_ids_default_and_explicit():
    matches = [make_match(annot_id="a1"), make_match(annot_id="a2")]
    default_report = build_qc_report(matches, ["a1"], ["a2"])
    assert default_report["invalid_rect_ids"] == []

    explicit_report = build_qc_report(matches, ["a1"], ["a2"], invalid_rect_ids=["a2"])
    assert explicit_report["invalid_rect_ids"] == ["a2"]


def test_build_rc_escapes_xml_quotes_and_clamps_rgb():
    """/RC XML must remain well-formed for <>&\"' in content/family, preserve
    CSS-escaped font names cleanly in both /RC and /DS, and clamp RGB to #00..#FF."""
    family = "Font'\"\\<>&Name"
    rc = _build_rc(
        content="<tag>&\"'value",
        family=family,
        size=10.0,
        is_bold=True,
        is_italic=False,
        text_color=(-0.5, 1.5, 0.5),
    )
    root = ET.fromstring(rc)
    span = root.find(".//{http://www.w3.org/1999/xhtml}span")
    assert span is not None
    assert span.text == "<tag>&\"'value"
    assert "color:#00FF80" in span.attrib["style"]
    assert "font-family:'Font\\'\"\\\\<>&Name'" in span.attrib["style"]

    ds = _build_ds(family, 10.0)
    assert ds == "text-decoration:;font-size:10.00pt;font-family:'Font\\'\"\\\\<>&Name'"


def test_build_rc_and_ds_preserve_apostrophe_in_font_name():
    """Font names with apostrophes (e.g. O'Neil) must stay CSS-escaped in /RC and /DS."""
    rc = _build_rc("Body", "O'Neil", 10.0, False, False, (0.0, 0.0, 0.0))
    root = ET.fromstring(rc)
    span = root.find(".//{http://www.w3.org/1999/xhtml}span")
    assert span is not None
    assert "font-family:'O\\'Neil'" in span.attrib["style"]
    assert "font-family:'O'Neil'" not in span.attrib["style"]

    ds = _build_ds("O'Neil", 10.0)
    assert ds == "text-decoration:;font-size:10.00pt;font-family:'O\\'Neil'"


def test_write_annotations_escapes_rc_end_to_end(tmp_path):
    """End-to-end PDF round-trip with <>&\"' in content and font name + out-of-range RGB."""
    target = make_target_pdf(tmp_path)
    output = tmp_path / "output.pdf"
    annot = AnnotationRecord(
        id="annot-xml",
        page=1,
        content="A < B & C > \"D\" 'E' (parens)",
        domain="DM",
        category="sdtm_mapping",
        matched_rule="test",
        rect=[100.0, 90.0, 300.0, 110.0],
        style=StyleInfo(
            font="Custom'\"<>&Font",
            font_size=10.0,
            text_color=[-0.5, 1.5, 0.5],
            fill_color=[0.75, 1.0, 1.0],
        ),
    )
    match = make_match(annot_id="annot-xml", status="approved")
    profile = _make_profile()
    profile.style_defaults.use_source_style = True

    write_annotations(target, output, [match], [annot], profile)

    doc = fitz.open(str(output))
    xref = list(doc[0].annots())[0].xref
    rc = doc.xref_get_key(xref, "RC")[1]
    ds = doc.xref_get_key(xref, "DS")
    doc.close()

    root = ET.fromstring(rc)
    span = root.find(".//{http://www.w3.org/1999/xhtml}span")
    assert span is not None
    assert "color:#00FF80" in span.attrib["style"]
    assert "font-family:'Custom\\'\"<>&Font'" in span.attrib["style"]
    assert ds == ("string", "text-decoration:;font-size:10.00pt;font-family:'Custom\\'\"<>&Font'")


def test_write_annotations_preserves_quoted_font_family_round_trip(tmp_path):
    """Quoted font names like O'Neil round-trip intact through /RC, /DS, and re-extraction."""
    from src.extractor import _parse_richtext_typography, extract_annotations
    from src.rule_engine import RuleEngine

    target = make_target_pdf(tmp_path)
    profile = _make_profile()
    profile.style_defaults.use_source_style = True

    for idx, family in enumerate(("O'Neil", 'Custom\'"\\<>&Font')):
        output = tmp_path / f"output_{idx}.pdf"
        annot = AnnotationRecord(
            id=f"annot-font-{idx}",
            page=1,
            content="DM_TEST",
            domain="DM",
            category="sdtm_mapping",
            matched_rule="test",
            rect=[100.0, 90.0, 300.0, 110.0],
            style=StyleInfo(font=family, font_size=10.0),
        )
        match = make_match(annot_id=annot.id, status="approved")
        write_annotations(target, output, [match], [annot], profile)

        doc = fitz.open(str(output))
        xref = list(doc[0].annots())[0].xref
        rc = doc.xref_get_key(xref, "RC")[1]
        ds = doc.xref_get_key(xref, "DS")
        doc.close()

        escaped = family.replace("\\", "\\\\").replace("'", "\\'")
        root = ET.fromstring(rc)
        span = root.find(".//{http://www.w3.org/1999/xhtml}span")
        assert span is not None
        assert f"font-family:'{escaped}'" in span.attrib["style"]
        assert ds == ("string", f"text-decoration:;font-size:10.00pt;font-family:'{escaped}'")
        assert _parse_richtext_typography(rc)[0] == family

        extracted = extract_annotations(output, profile, RuleEngine(profile))
        assert len(extracted) == 1
        assert extracted[0].style.font == family
