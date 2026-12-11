"""Hidden probes for T1 (not_submitted italic). Run from the repo root of a replicate."""
import re
from pathlib import Path

import fitz
import pytest

from src.models import AnnotationRecord, MatchRecord, StyleInfo
from src.profile_loader import load_profile
from src.profile_models import StyleDefaults
from src.writer import write_annotations

WEIGHTS = {"test_da_is_base14_oblique": 2, "test_rc_marks_italic": 2, "test_ap_stream_uses_oblique": 2}
PROFILES = Path("profiles")


def _profile(**sd):
    p = load_profile(PROFILES / "cdisc_standard.yaml", PROFILES)
    return p.model_copy(update={"style_defaults": p.style_defaults.model_copy(
        update={"use_source_style": False, **sd})})


def _write(tmp_path, profile, category="not_submitted", font="Arial"):
    target = tmp_path / "t.pdf"
    d = fitz.open(); d.new_page(width=595, height=842); d.save(str(target))
    a = AnnotationRecord(id="a", page=1, content="[NOT SUBMITTED]", domain="DM", category=category,
                         matched_rule="t", rect=[0, 0, 100, 20],
                         style=StyleInfo(font=font, font_size=10, border_color=[1, 0, 0], fill_color=[0.75, 1, 1]))
    m = MatchRecord(annotation_id="a", field_id=None, match_type="exact", confidence=1.0,
                    target_rect=[50, 50, 250, 70], target_page=1, status="approved")
    out = tmp_path / "o.pdf"
    write_annotations(target, out, [m], [a], profile)
    doc = fitz.open(str(out))
    page = doc[0]
    annot = next(iter(page.annots()))
    x = annot.xref
    ap = doc.xref_get_key(x, "AP/N")[1]
    ap_xref = int(ap.split()[0]) if ap != "null" else 0
    return {"da": doc.xref_get_key(x, "DA")[1], "rc": doc.xref_get_key(x, "RC")[1],
            "ap": doc.xref_stream(ap_xref) if ap_xref else b"",
            "ap_font": doc.xref_get_key(ap_xref, "Resources/Font/Helvetica-Oblique")[1] if ap_xref else "null",
            "cl": doc.xref_get_key(x, "CL")[0]}


def test_schema_default_true():
    assert StyleDefaults().not_submitted_italic is True


def test_yaml_key_loads(tmp_path):
    (tmp_path / "x.yaml").write_text(
        "meta: {name: x, parent: cdisc_standard}\nstyle_defaults: {not_submitted_italic: false}\n", encoding="utf-8")
    import shutil; shutil.copy(PROFILES / "cdisc_standard.yaml", tmp_path)
    assert load_profile(tmp_path / "x.yaml", tmp_path).style_defaults.not_submitted_italic is False


def test_da_is_base14_oblique(tmp_path):
    da = _write(tmp_path, _profile())["da"]
    assert "/Helvetica-Oblique " in da and not re.search(r"/(heit|hebi|hebo)\b", da)


def test_ap_stream_uses_oblique(tmp_path):
    r = _write(tmp_path, _profile())
    assert b"/Helvetica-Oblique" in r["ap"] and r["ap_font"] != "null"


def test_rc_marks_italic(tmp_path):
    assert "font-style:italic" in _write(tmp_path, _profile())["rc"]


def test_flag_false_is_regular(tmp_path):
    r = _write(tmp_path, _profile(not_submitted_italic=False))
    assert "Oblique" not in r["da"] and "italic" not in r["rc"]


def test_family_follows_profile_font(tmp_path):
    assert "/Courier-Oblique " in _write(tmp_path, _profile(font="Courier"))["da"]


def test_other_categories_unchanged(tmp_path):
    assert "Oblique" not in _write(tmp_path, _profile(), category="sdtm_mapping")["da"]
    assert "/Helvetica-Bold " in _write(tmp_path, _profile(), category="domain_label")["da"]


def test_source_style_mode_unchanged(tmp_path):
    r = _write(tmp_path, _profile(use_source_style=True), font="Arial")
    assert "Oblique" not in r["da"] and "italic" not in r["rc"]


def test_cl_still_stripped(tmp_path):
    assert _write(tmp_path, _profile())["cl"] == "null"
