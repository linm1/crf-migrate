"""Hidden probe for task T1 (note annotations render italic in category-driven mode).

Copied into a replicate's tests/ only at grading time; never visible to the agent.
"""
import fitz
import pytest

from src.models import AnnotationRecord, StyleInfo
from src.writer import write_annotations
from tests.test_writer import _make_profile, make_match, make_target_pdf


def _write(tmp_path, category, use_source=False, style=None):
    annot = AnnotationRecord(
        id="annot-001", page=1, content="Note: see AE", domain="AE", category=category,
        matched_rule="t", rect=[100.0, 90.0, 300.0, 110.0], style=style or StyleInfo(font="Arial", font_size=10.0),
    )
    profile = _make_profile()
    profile = profile.model_copy(update={"style_defaults": profile.style_defaults.model_copy(update={"use_source_style": use_source})})
    out = tmp_path / f"{category}_{use_source}.pdf"
    write_annotations(make_target_pdf(tmp_path), out, [make_match()], [annot], profile)
    doc = fitz.open(str(out))
    a = list(doc[0].annots())[0]
    xref = a.xref
    n_num = int(doc.xref_get_key(xref, "AP/N")[1].split()[0])
    info = {
        "DA": doc.xref_get_key(xref, "DA")[1],
        "RC": doc.xref_get_key(xref, "RC")[1],
        "CL": doc.xref_get_key(xref, "CL")[0],
        "IC": doc.xref_get_key(xref, "IC")[0],
        "fill": a.colors.get("stroke"),
        "ap": doc.xref_stream(n_num),
        "ap_font": doc.xref_get_key(n_num, "Resources/Font/Helvetica-Oblique")[0],
    }
    doc.close()
    return info


def test_note_da_uses_base14_oblique(tmp_path):
    da = _write(tmp_path, "note")["DA"]
    assert "/Helvetica-Oblique " in da and "/heit " not in da


def test_note_ap_stream_renders_oblique(tmp_path):
    info = _write(tmp_path, "note")
    assert b"/Helvetica-Oblique" in info["ap"]
    assert info["ap_font"] != "null"


def test_note_rc_is_italic_not_bold(tmp_path):
    rc = _write(tmp_path, "note")["RC"]
    assert "font-style:italic" in rc and "font-weight:bold" not in rc


def test_note_kofax_and_fill_invariants_hold(tmp_path):
    info = _write(tmp_path, "note")
    assert info["CL"] == "null" and info["IC"] == "null"
    assert info["fill"] is not None and not all(abs(c) < 0.05 for c in info["fill"])


@pytest.mark.parametrize("category,font", [("domain_label", "Helvetica-Bold"), ("sdtm_mapping", None), ("cross_reference", None)])
def test_other_categories_unchanged(tmp_path, category, font):
    info = _write(tmp_path, category)
    assert "Oblique" not in info["DA"] and "font-style:italic" not in info["RC"]
    if font:
        assert font in info["DA"]


def test_use_source_style_mode_not_forced_italic(tmp_path):
    info = _write(tmp_path, "note", use_source=True, style=StyleInfo(font="Arial", font_size=10.0))
    assert "Oblique" not in info["DA"] and "font-style:italic" not in info["RC"]
