"""Hypothesis property tests covering all 39 historical bug families from git history."""
from __future__ import annotations

import copy
import html
import re
import tempfile
import warnings
from pathlib import Path
from unittest.mock import MagicMock

import fitz
import pytest
from hypothesis import given, settings, strategies as st

from src.arrow_geometry import is_duplicate_arrow
from src.csv_handler import (
    export_annotations_csv,
    export_fields_csv,
    export_matches_csv,
    import_annotations_csv,
    import_fields_csv,
    import_matches_csv,
)
from src.extractor import (
    _ANCHOR_CHECKBOX_RE,
    _AP_STROKE_RGB_PATTERN,
    _dedup_annotations,
    _nearest_text_block_to_point,
    _parse_richtext_color,
    _parse_richtext_typography,
    _stroke_to_rgb,
    extract_annotations,
    extract_arrows,
)
from src.field_parser import (
    _CHECKBOX_RE,
    _DATE_RE,
    _TEXT_FIELD_RE,
    _collect_section_headers,
    _label_is_inline_stub,
    _text_field_has_inline_label,
    extract_fields,
)
from src.matcher import (
    _apply_anchor_offset,
    _apply_placement_guard,
    _best_fuzzy_block,
    _check_dim_guard,
    _exact_pass,
    _prox_assign,
    _resolve_transformed_proximity,
    _visit_match,
    match_annotations,
    resolve_arrows,
)
from src.models import (
    AnnotationRecord,
    ArrowMatch,
    ArrowRecord,
    ArrowStyle,
    FieldRecord,
    MatchRecord,
    StyleInfo,
)
from src.pdf_utils import _blocks_from_raw, find_nearest_label, span_inside_annotation
from src.preferences import Preferences, load_preferences, save_preferences
from src.profile_loader import _deep_merge, _resolve_inheritance, load_profile
from src.profile_models import (
    ClassificationRule,
    FormNameConfig,
    MatchingConfig,
    Profile,
    ProfileMeta,
    RuleCondition,
    StyleDefaults,
)
from src.rule_engine import RuleEngine, TextBlock
from src.session import Session
from src.writer import write_annotations
from ui.phase3_review import _restore_filter_state
from ui.profile_editor import _rgb_to_hex
from ui.settings import breakable_path

_BASE14 = {
    "Helv",
    *(f"{fam}{sfx}" for fam in ("Helvetica", "Courier") for sfx in ("", "-Bold", "-Oblique", "-BoldOblique")),
    "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic",
}
_PURE = settings(max_examples=50, deadline=None)
_PDF = settings(max_examples=15, deadline=None)


def _profile(**kw) -> Profile:
    rules = kw.pop("classification_rules", [
        ClassificationRule(conditions=RuleCondition(multi_line=True), category="note"),
        ClassificationRule(conditions=RuleCondition(fallback=True), category="sdtm_mapping"),
    ])
    return Profile(
        meta=ProfileMeta(name="prop"),
        domain_codes=kw.pop("domain_codes", ["DM", "AE", "VS"]),
        classification_rules=rules,
        **kw,
    )


def _annot(idx: int = 0, **kw) -> AnnotationRecord:
    defaults = dict(
        id=f"a{idx}", page=1, content=f"VAR{idx}", domain="DM", category="sdtm_mapping",
        matched_rule="r", rect=[200.0, 100.0, 300.0, 120.0], anchor_text="Label",
        anchor_rect=[50.0, 100.0, 150.0, 120.0], form_name="FormA", visit="V1",
    )
    defaults.update(kw)
    return AnnotationRecord(**defaults)


def _field(idx: int = 0, **kw) -> FieldRecord:
    defaults = dict(
        id=f"f{idx}", page=1, label="Label", form_name="FormA", visit="V1",
        rect=[50.0, 100.0, 150.0, 120.0], field_type="text_field",
        page_width=595.0, page_height=842.0,
    )
    defaults.update(kw)
    return FieldRecord(**defaults)


_safe_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    min_size=1, max_size=30,
)
_rect_st = st.tuples(
    st.floats(0, 400, allow_nan=False, allow_infinity=False),
    st.floats(0, 600, allow_nan=False, allow_infinity=False),
    st.floats(1, 150, allow_nan=False, allow_infinity=False),
    st.floats(1, 100, allow_nan=False, allow_infinity=False),
).map(lambda t: [t[0], t[1], t[0] + t[2], t[1] + t[3]])
_unit_rgb = st.lists(st.floats(0.0, 1.0, allow_nan=False, allow_infinity=False), min_size=3, max_size=3)


# --- RuleEngine / ProfileLoader / PDF Utils (Props 1-9) --------------------

@_PURE
@given(body=st.text(alphabet="ABCDEFG 0123456789", min_size=1, max_size=20).filter(str.strip), pad=st.sampled_from(["\n", "\r\n", "\n\n"]))
def test_prop01_stripped_trailing_leading_newlines_not_multiline(body, pad):
    """a5c80f4, 614181b: strip() prevents trailing/leading newlines from triggering multi_line."""
    prof = _profile()
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "s.pdf"
        doc = fitz.open()
        doc.new_page().add_freetext_annot(fitz.Rect(50, 50, 300, 200), pad + body + pad).update()
        doc.save(str(path))
        doc.close()
        (rec,) = extract_annotations(path, prof, RuleEngine(prof))
    assert (rec.category, rec.content) == ("sdtm_mapping", body.strip())


@_PURE
@given(base_sz=st.floats(12.0, 20.0), big_sz=st.floats(21.0, 36.0), flag_bold=st.booleans())
def test_prop02_bold_outranks_larger_non_bold_form_name(base_sz, big_sz, flag_bold):
    """cf639d5, f4f5019: bold (via flag-16 or font name) beats larger non-bold in extract_form_name."""
    eng = RuleEngine(_profile(form_name_rules=FormNameConfig(min_font_size=12.0)))
    raw = {
        "blocks": [
            {
                "type": 0,
                "lines": [
                    {
                        "spans": [
                            {
                                "text": "Plain Big",
                                "size": big_sz,
                                "flags": 0,
                                "font": "Helvetica",
                                "bbox": [50.0, 10.0, 200.0, 40.0],
                            }
                        ]
                    },
                    {
                        "spans": [
                            {
                                "text": "Bold Title",
                                "size": base_sz,
                                "flags": 16 if flag_bold else 0,
                                "font": "Helvetica" if flag_bold else "Arial-Bold",
                                "bbox": [50.0, 50.0, 200.0, 70.0],
                            }
                        ]
                    },
                ],
            }
        ]
    }
    blocks = _blocks_from_raw(raw, None)
    assert eng.extract_form_name(blocks, page_height=842.0) == "Bold Title"


@_PURE
@given(frac=st.floats(0.05, 0.5), page_h=st.floats(400.0, 1000.0))
def test_prop03_top_region_fraction_excludes_footers(frac, page_h):
    """72cca73, 95d0f4b: footer blocks below cutoff are never selected."""
    eng = RuleEngine(_profile(form_name_rules=FormNameConfig(top_region_fraction=frac, min_font_size=10.0)))
    cutoff = frac * page_h
    blocks = [
        TextBlock(text="Footer", font_size=30.0, bold=True, rect=[50.0, cutoff + 1.0, 200.0, cutoff + 25.0]),
        TextBlock(text="Header", font_size=12.0, bold=False, rect=[50.0, cutoff * 0.5, 200.0, cutoff * 0.5 + 15.0]),
    ]
    assert eng.extract_form_name(blocks, page_height=page_h) == "Header"


@_PURE
@given(val=st.from_regex(r"[A-Za-z0-9 ]{1,15}", fullmatch=True).filter(lambda s: bool(s.strip())))
def test_prop04_label_prefix_overrides_size_and_position(val):
    """1e99b7c: label_prefix takes priority over font size and y-position."""
    eng = RuleEngine(_profile(form_name_rules=FormNameConfig(label_prefix="Form:", min_font_size=12.0)))
    blocks = [
        TextBlock(text="Huge Header", font_size=48.0, bold=True, rect=[10.0, 5.0, 200.0, 50.0]),
        TextBlock(text=f"Form: {val}", font_size=8.0, bold=False, rect=[10.0, 700.0, 200.0, 710.0]),
    ]
    assert eng.extract_form_name(blocks, page_height=842.0) == val.strip()


@_PURE
@given(noise=st.from_regex(r"Page \d+ of \d+", fullmatch=True))
def test_prop05_exclude_patterns_shared_by_form_name_and_anchor(noise):
    """98e2d1a, c039f28, beaf116: exclude_patterns apply to both form name and anchor."""
    eng = RuleEngine(_profile(form_name_rules=FormNameConfig(exclude_patterns=[r"^Page \d+ of \d+$"], min_font_size=10.0)))
    blocks = [
        TextBlock(text=noise, font_size=24.0, bold=True, rect=[50.0, 10.0, 200.0, 30.0]),
        TextBlock(text="Real Label", font_size=12.0, bold=False, rect=[50.0, 100.0, 200.0, 120.0]),
    ]
    assert eng.extract_form_name(blocks) == "Real Label"
    assert find_nearest_label([210.0, 10.0, 300.0, 30.0], blocks, 50.0, eng.anchor_exclude_patterns)[0] == "Real Label"


@_PURE
@given(my0=st.floats(50.0, 200.0), span_h=st.floats(100.0, 300.0))
def test_prop06_tall_annot_prefers_vertical_overlap_and_ties_by_top(my0, span_h):
    """ea4e5da, 0d692ee, 72cca73: overlap beats gap; ties break by |block_cy - marker_y0|."""
    marker = [200.0, my0, 300.0, my0 + span_h]
    blocks = [
        TextBlock(text="Above", font_size=10.0, bold=False, rect=[50.0, my0 - 30.0, 120.0, my0 - 10.0]),
        TextBlock(text="TopOverlap", font_size=10.0, bold=False, rect=[50.0, my0, 120.0, my0 + 10.0]),
        TextBlock(text="BottomOverlap", font_size=10.0, bold=False, rect=[50.0, my0 + span_h - 10.0, 120.0, my0 + span_h]),
    ]
    assert find_nearest_label(marker, blocks, 50.0)[0] == "TopOverlap"


@_PURE
@given(offset=st.floats(200.0, 500.0), w=st.floats(10.0, 50.0), h=st.floats(10.0, 30.0))
def test_prop07_span_inside_annotation_disjoint_and_contained(offset, w, h):
    """37b3b59, e568ce9: contained span hits True; disjoint span hits False."""
    arect = fitz.Rect(10.0, 10.0, 10.0 + w, 10.0 + h)
    assert span_inside_annotation([10.0, 10.0, 10.0 + w, 10.0 + h], [arect], threshold=0.3) is True
    assert span_inside_annotation([10.0 + offset, 10.0, 10.0 + offset + w, 10.0 + h], [arect], threshold=0.3) is False


@_PURE
@given(base_items=st.lists(st.integers(), max_size=5), extra=st.lists(st.integers(), max_size=5))
def test_prop08_deep_merge_immutable_and_cycle_rejected(base_items, extra):
    """31880c7: _deep_merge doesn't mutate base; _append/_replace work; cycles raise."""
    base = {"items": list(base_items), "nested": {"a": 1}}
    snap = copy.deepcopy(base)
    assert _deep_merge(base, {"items": {"_append": extra}})["items"] == base_items + extra
    assert _deep_merge(base, {"items": {"_replace": extra}})["items"] == extra
    assert base == snap
    with tempfile.TemporaryDirectory() as td:
        pdir = Path(td)
        (pdir / "a.yaml").write_text("meta:\n  name: a\n  parent: b\n", encoding="utf-8")
        (pdir / "b.yaml").write_text("meta:\n  name: b\n  parent: a\n", encoding="utf-8")
        with pytest.raises(ValueError, match="Circular"):
            load_profile(pdir / "a.yaml", pdir)


@_PURE
@given(txt=st.sampled_from(["備註（中文）", "Æther — µg/dL", "日本語テスト", "Café «ok»"]))
def test_prop09_utf8_roundtrip_across_persistence(txt):
    """9f0a420: CJK/non-ASCII survives CSV, Session, Preferences, and ProfileLoader."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rec = _annot(content=txt, form_name=txt)
        csv_p = root / "a.csv"
        export_annotations_csv([rec], csv_p)
        updated, flagged = import_annotations_csv(csv_p, [rec])
        assert flagged == [] and updated[0].content == txt
        sess = Session(root)
        sess.save_annotations([rec])
        assert sess.load_annotations()[0].content == txt
        prefs_p = root / "prefs.json"
        save_preferences(Preferences(theme="dark"), prefs_p)
        assert load_preferences(prefs_p).theme == "dark"
        prof_p = root / "p.yaml"
        prof_p.write_text(
            f"meta:\n  name: '{txt}'\ndomain_codes: [DM]\nclassification_rules: []\n",
            encoding="utf-8",
        )
        assert load_profile(prof_p, root).meta.name == txt


# --- Extractor (Props 10-18) -----------------------------------------------

@_PURE
@given(
    cats=st.lists(st.sampled_from(["sdtm_mapping", "domain_label", "cross_reference", "note"]), min_size=2, max_size=5),
    contents=st.lists(st.from_regex(r"[A-Z]{1,8}", fullmatch=True), min_size=2, max_size=5),
)
def test_prop10_exact_rect_dedup_priority_and_warning(cats, contents):
    """9ff9a38, 08c601a, e111464: exact-rect dedup keeps longest content then category rank."""
    n = min(len(cats), len(contents))
    recs = [_annot(i, category=cats[i], content=contents[i]) for i in range(n)]
    order = ("sdtm_mapping", "domain_label", "cross_reference", "note")
    expected = min(range(n), key=lambda i: (-len(recs[i].content), order.index(recs[i].category), i))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = _dedup_annotations(recs)
    assert len(out) == 1 and out[0].id == recs[expected].id
    assert any(f"group_size={n}" in str(w.message) for w in caught)


@_PURE
@given(shift=st.floats(0.0, 1.0), gap=st.floats(50.0, 200.0))
def test_prop11_high_overlap_dedup_collapses_near_dup_not_disjoint(shift, gap):
    """150f667, 18817be: overlapping duplicates collapse; disjoint rects stay."""
    r1 = _annot(0, content="VAR", rect=[10.0, 10.0, 110.0, 30.0])
    r2 = _annot(1, content="VAR", rect=[10.0 + shift, 10.0, 110.0 + shift, 30.0])
    r3 = _annot(2, content="VAR", rect=[200.0 + gap, 10.0, 300.0 + gap, 30.0])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        out = _dedup_annotations([r1, r2, r3])
    assert len(out) == 2 and {r.id for r in out} == {r1.id, r3.id}


@_PURE
@given(cb=st.sampled_from(["Yes", "No", "yes / no", "Y/N", "□", "☐", "☑", "✓", "✗"]))
def test_prop12_checkbox_text_excluded_from_anchor_matching(cb):
    """c78867b: checkbox tokens are never selected as anchor text."""
    blocks = [
        TextBlock(text=cb, font_size=10.0, bold=False, rect=[50.0, 100.0, 80.0, 112.0]),
        TextBlock(text="Question Text", font_size=10.0, bold=False, rect=[50.0, 130.0, 160.0, 142.0]),
    ]
    assert find_nearest_label([200.0, 100.0, 300.0, 120.0], blocks, 50.0, [_ANCHOR_CHECKBOX_RE])[0] == "Question Text"


@_PURE
@given(r=st.integers(0, 255), g=st.integers(0, 255), b=st.integers(0, 255), sz=st.floats(6.0, 36.0))
def test_prop13_rc_color_and_typography_cascade(r, g, b, sz):
    """462ca32, 3a54306: RC CSS cascade uses last declaration and normalizes to [0, 1]."""
    rc = f'<body style="color:#000000;font-family:Courier"><span style="color:rgb({r},{g},{b});font-family:\'Times\';font-size:{sz:.1f}pt;font-weight:700;font-style:italic">X</span></body>'
    parsed = _parse_richtext_color(rc)
    assert parsed is not None and all(0.0 <= c <= 1.0 for c in parsed)
    assert parsed == pytest.approx([r / 255.0, g / 255.0, b / 255.0])
    fam, fsz, bold, ital = _parse_richtext_typography(rc)
    assert fam == "Times" and fsz == pytest.approx(round(sz, 1)) and bold is True and ital is True


@_PURE
@given(r=st.floats(0.0, 1.0), g=st.floats(0.0, 1.0), b=st.floats(0.0, 1.0))
def test_prop14_ap_border_rg_regex_word_boundary_and_last(r, g, b):
    """5e60ab8, dcebb1e: RG regex requires word boundary and matches valid triplets."""
    stream = f"0.1 0.2 0.3 RGcolorspace\n{r:.3f} {g:.3f} {b:.3f} RG\n"
    matches = _AP_STROKE_RGB_PATTERN.findall(stream)
    assert len(matches) == 1
    assert [float(x) for x in matches[-1]] == pytest.approx([round(r, 3), round(g, 3), round(b, 3)])


@_PURE
@given(le0=st.integers(0, 9), le1=st.integers(0, 9), swap=st.booleans())
def test_prop15_duplicate_arrow_checks_line_ends_in_lockstep(le0, le1, swap):
    """e0a3513: reversed vertices match only when line_ends also reverse."""
    a = {"page": 1, "vertices": ((10.0, 10.0), (50.0, 50.0)), "color": (0.0, 0.0, 0.0), "line_ends": (le0, le1)}
    b_verts = ((50.0, 50.0), (10.0, 10.0)) if swap else ((10.0, 10.0), (50.0, 50.0))
    b_same = {"page": 1, "vertices": b_verts, "color": (0.0, 0.0, 0.0), "line_ends": (le1, le0) if swap else (le0, le1)}
    assert is_duplicate_arrow(a, b_same) is True
    if le0 != le1:
        b_bad = {"page": 1, "vertices": b_verts, "color": (0.0, 0.0, 0.0), "line_ends": (le0, le1) if swap else (le1, le0)}
        assert is_duplicate_arrow(a, b_bad) is False


def test_prop16_arrow_id_distinct_across_xrefs():
    """2814b48: identical-geometry connectors with different xrefs produce distinct arrow_ids."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "dup.pdf"
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 100), "Target", fontsize=10)
        fa = page.add_freetext_annot(fitz.Rect(200, 90, 300, 110), "VAR", fontsize=10)
        fa.set_info(content="VAR", subject="DM")
        fa.update()
        l1 = page.add_line_annot(fitz.Point(200, 100), fitz.Point(100, 100))
        l1.set_colors(stroke=[0, 0, 0])
        l1.set_line_ends(0, 4)
        l1.update()
        l2 = page.add_line_annot(fitz.Point(200, 100), fitz.Point(100, 100))
        l2.set_colors(stroke=[1, 0, 0])
        l2.set_line_ends(0, 4)
        l2.update()
        doc.save(str(p))
        doc.close()
        arrows, _ = extract_arrows(p, [_annot(rect=[200.0, 90.0, 300.0, 110.0])], _profile())
        assert len(arrows) == 2 and len({a.arrow_id for a in arrows}) == 2


@_PURE
@given(gap_x=st.floats(1.0, 15.0))
def test_prop17_head_snap_prefers_same_row_and_skips_whitespace(gap_x):
    """24838b7 + CE-8: same-row short label beats closer off-row block; whitespace ignored."""
    blocks = [
        TextBlock(text="   ", font_size=10.0, bold=False, rect=[100.0, 95.0, 105.0, 105.0]),
        TextBlock(text="No", font_size=10.0, bold=False, rect=[50.0, 95.0, 70.0, 105.0]),
        TextBlock(text="Longer Neighbour Row Below", font_size=10.0, bold=False, rect=[50.0, 107.0, 200.0, 117.0]),
    ]
    txt, rect = _nearest_text_block_to_point((70.0 + gap_x, 100.0), blocks, 20.0)
    assert txt == "No" and rect is not None
    assert _nearest_text_block_to_point((500.0, 500.0), blocks, 20.0) == ("", None)


@_PURE
@given(cmyk=st.lists(st.floats(0.0, 1.0, allow_nan=False, allow_infinity=False), min_size=4, max_size=4))
def test_prop18_stroke_to_rgb_cmyk_and_gray_unit_cube(cmyk):
    """24838b7: _stroke_to_rgb maps gray/RGB/CMYK into [0, 1]^3."""
    rgb = _stroke_to_rgb(cmyk)
    assert len(rgb) == 3 and all(0.0 <= c <= 1.0 for c in rgb)
    assert _stroke_to_rgb([cmyk[0]]) == (cmyk[0], cmyk[0], cmyk[0])


# --- Field Parser (Props 19-22) --------------------------------------------

@_PURE
@given(tail=st.from_regex(r"[a-z ]{1,20}", fullmatch=True))
def test_prop19_checkbox_regex_rejects_sentences_and_date_precedes(tail):
    """5630e2a: sentences with yes/no don't trigger _CHECKBOX_RE; _DATE_RE beats others."""
    assert _CHECKBOX_RE.search(f"If No, {tail}") is None
    assert _DATE_RE.search("MM/DD/YYYY") is not None


@_PURE
@given(bold=st.booleans(), fsz=st.floats(8.0, 24.0))
def test_prop20_section_headers_bold_or_large_and_exclude(bold, fsz):
    """1ad01b9: _collect_section_headers selects bold or >= min_font_size, honoring excludes."""
    blocks = [
        TextBlock(text="Item", font_size=fsz, bold=bold, rect=[50.0, 50.0, 150.0, 65.0]),
        TextBlock(text="SkipMe", font_size=30.0, bold=True, rect=[50.0, 80.0, 150.0, 95.0]),
    ]
    out = _collect_section_headers(blocks, 1, "", "", 14.0, [re.compile("^SkipMe$")], 595.0, 842.0)
    assert [f.label for f in out] == (["Item"] if (bold or fsz >= 14.0) else [])


@_PURE
@given(w1=st.from_regex(r"[A-Za-z]{2,8}", fullmatch=True), w2=st.from_regex(r"[A-Za-z]{2,8}", fullmatch=True))
def test_prop21_inline_label_and_stub_detection(w1, w2):
    """e0fb1f1: inline prompt detected with 2+ prefix words; prefix stub recognized."""
    marker = f"{w1} {w2}: ______"
    assert _text_field_has_inline_label(marker) is True
    assert _label_is_inline_stub(w1, marker) is True
    assert _label_is_inline_stub(f"{w1} {w2}", marker) is False


def test_prop22_codelist_page_skipped_and_form_name_from_top_left():
    """77320dc, 3cb6a2a: codelist pages yield zero fields; non-codelist uses top-left non-excluded."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "cl.pdf"
        doc = fitz.open()
        p1 = doc.new_page(width=595, height=842)
        p1.insert_text((50, 50), "Codelist: YESNO", fontsize=14)
        p1.insert_text((50, 120), "Item _______", fontsize=10)
        p2 = doc.new_page(width=595, height=842)
        p2.insert_text((50, 40), "Header Form", fontsize=14, fontname="hebo")
        p2.insert_text((50, 120), "Name _______", fontsize=10)
        doc.save(str(p))
        doc.close()
        fields = extract_fields(p, _profile(), RuleEngine(_profile()))
        assert all(f.page != 1 for f in fields)
        assert any(f.page == 2 and f.form_name == "Header Form" for f in fields)


# --- Matcher (Props 23-32) -------------------------------------------------

@_PURE
@given(n_a=st.integers(0, 8), n_f=st.integers(0, 8))
def test_prop23_match_annotations_conservation(n_a, n_f):
    """match_annotations preserves length, annotation_id order, confidence in [0,1], target_page>=0."""
    annots = [_annot(i, rect=[200.0, 50.0 + i * 25, 300.0, 70.0 + i * 25], anchor_rect=[50.0, 50.0 + i * 25, 150.0, 70.0 + i * 25]) for i in range(n_a)]
    fields = [_field(j, rect=[50.0, 50.0 + j * 25, 150.0, 70.0 + j * 25]) for j in range(n_f)]
    matches = match_annotations(annots, fields, _profile(), {1: (595.0, 842.0)}, {1: (595.0, 842.0)})
    assert [m.annotation_id for m in matches] == [a.id for a in annots]
    assert all(0.0 <= m.confidence <= 1.0 and m.target_page >= 0 for m in matches)


@_PURE
@given(n=st.integers(1, 5))
def test_prop24_checkbox_fields_never_matched(n):
    """c78867b: checkbox fields are excluded from exact and fuzzy passes."""
    annots = [_annot(i) for i in range(n)]
    fields = [_field(j, field_type="checkbox") for j in range(n)]
    matches = match_annotations(annots, fields, _profile(), {1: (595.0, 842.0)}, {1: (595.0, 842.0)})
    assert all(m.field_id is None for m in matches)


@_PURE
@given(word=st.from_regex(r"[A-Z][a-z]{3,10}", fullmatch=True))
def test_prop25_exact_pass_case_sensitive_fuzzy_absorbs_case(word):
    """ddaf743: exact pass is case-sensitive; fuzzy falls back case-insensitively."""
    a = _annot(anchor_text=word.upper())
    f = _field(label=word.lower())
    assert _exact_pass([a], [f], {a.id}, 1.0) == []
    m = match_annotations([a], [f], _profile(), {1: (595.0, 842.0)}, {1: (595.0, 842.0)})
    assert m[0].match_type == "fuzzy" and m[0].field_id == f.id


@_PURE
@given(dy=st.floats(0.0, 4.9))
def test_prop26_same_row_fields_deduped_in_exact_pass(dy):
    """200618a: duplicate same-row fields within 5px collapse to one slot."""
    a1, a2 = _annot(0, anchor_rect=[50.0, 100.0, 150.0, 120.0]), _annot(1, anchor_rect=[50.0, 200.0, 150.0, 220.0])
    f1 = _field(0, rect=[50.0, 100.0, 150.0, 120.0], field_type="section_header")
    f2 = _field(1, rect=[50.0, 100.0 + dy, 150.0, 120.0 + dy], field_type="text_field")
    matches = _exact_pass([a1, a2], [f1, f2], {a1.id, a2.id}, 1.0)
    assert len(matches) == 2 and all(m.field_id == f1.id for m in matches)


@_PURE
@given(sib_dy=st.floats(0.0, 4.9))
def test_prop27_sibling_annotations_stay_paired_even_when_fields_outnumber_rows(sib_dy):
    """c51935a, 432f845, CE-2: siblings within 5px anchor Y share the same field."""
    a1 = _annot(0, anchor_rect=[50.0, 200.0, 150.0, 220.0])
    a2 = _annot(1, anchor_rect=[50.0, 200.0 + sib_dy, 150.0, 220.0 + sib_dy])
    a3 = _annot(2, anchor_rect=[50.0, 400.0, 150.0, 420.0])
    fields = [_field(i, rect=[50.0, y, 150.0, y + 20.0]) for i, y in enumerate((50.0, 200.0, 400.0, 600.0))]
    matches = _exact_pass([a1, a2, a3], fields, {a1.id, a2.id, a3.id}, 1.0)
    by_id = {m.annotation_id: m.field_id for m in matches}
    assert by_id[a1.id] == by_id[a2.id] == "f1"
    assert by_id[a3.id] == "f2"


@_PURE
@given(n_rows=st.integers(2, 5))
def test_prop28_prox_assign_preserves_monotonic_nearest_rows(n_rows):
    """82004f0, bb2037b, 5dd8789: distinct rows map to distinct nearest fields."""
    annots = [_annot(i, anchor_rect=[50.0, 150.0 + i * 80.0, 150.0, 170.0 + i * 80.0]) for i in range(n_rows)]
    fields = [_field(j, rect=[50.0, 70.0 + j * 80.0, 150.0, 90.0 + j * 80.0]) for j in range(n_rows + 2)]
    out, unm = [], {a.id for a in annots}
    _prox_assign(annots, fields, out, unm, lambda a, f: MatchRecord(annotation_id=a.id, field_id=f.id, match_type="exact", confidence=1.0, target_rect=f.rect, target_page=1), lambda a: a.anchor_rect[1])
    assert [m.field_id for m in out] == [f"f{i + 1}" for i in range(n_rows)]


@_PURE
@given(shift=st.integers(1, 20))
def test_prop29_equal_length_cluster_relative_page_mapping(shift):
    """333e919, 63d5879, b6428f3, fe4040d: equal-size clusters map by cluster-relative index."""
    annots = [_annot(0, page=2), _annot(1, page=3)]
    fields = [_field(0, page=2 + shift), _field(1, page=3 + shift)]
    matches = _exact_pass(annots, fields, {a.id for a in annots}, 1.0)
    by_id = {m.annotation_id: m.target_page for m in matches}
    assert by_id["a0"] == 2 + shift and by_id["a1"] == 3 + shift


@_PURE
@given(dx=st.floats(-500.0, 900.0), dy=st.floats(-500.0, 1200.0))
def test_prop30_placement_guard_clamps_and_dim_guard(dx, dy):
    """1276563, 7a67d10, 0006424, 526ce53: placement stays in page bounds; offset preserves dims."""
    f = _field(rect=[100.0, 100.0, 200.0, 120.0], page_width=595.0, page_height=842.0)
    ar = [100.0 + dx, 100.0 + dy, 200.0 + dx, 120.0 + dy]
    moved = _apply_anchor_offset(ar, [100.0, 100.0, 200.0, 120.0], f.rect)
    assert moved[2] - moved[0] == pytest.approx(100.0)
    final, _ = _apply_placement_guard(moved, f, [f], annot_rect=ar)
    assert 0.0 <= final[0] <= final[2] <= 595.0 and 0.0 <= final[1] <= final[3] <= 842.0
    assert _check_dim_guard(ar, ar) is False


@_PURE
@given(a=st.text(max_size=15), b=st.text(max_size=15))
def test_prop31_visit_match_symmetric_and_bounded(a, b):
    """9cdded2: _visit_match is symmetric and returns only {0.0, 0.5, 1.0}."""
    s1, s2 = _visit_match(a, b), _visit_match(b, a)
    assert s1 == s2 and s1 in {0.0, 0.5, 1.0}


@_PURE
@given(src_pg=st.integers(1, 5), tgt_pg=st.integers(6, 15))
def test_prop32_target_page_uses_field_page_not_source(src_pg, tgt_pg):
    """5534f41: matched target_page is always the matched field's page."""
    a, f = _annot(page=src_pg), _field(page=tgt_pg)
    m = match_annotations([a], [f], _profile(), {src_pg: (595.0, 842.0)}, {tgt_pg: (595.0, 842.0)})[0]
    assert m.target_page == tgt_pg


# --- Arrow Resolution & Writer (Props 33-37) -------------------------------

def test_prop33_duplicate_parent_id_preserves_skip_reason():
    """f2c7e34, d841792: duplicate parent annotation_id surfaces distinct QC skip_reason."""
    with tempfile.TemporaryDirectory() as td:
        p, out = Path(td) / "t.pdf", Path(td) / "o.pdf"
        doc = fitz.open()
        doc.new_page(width=595, height=842)
        doc.save(str(p))
        doc.close()
        ar = ArrowRecord(arrow_id="ar1", source_page=1, tail_vertex=(10, 10), head_vertex=(50, 10),
                         tail_annotation_id="dup", head_text="Yes",
                         style=ArrowStyle(stroke_color=(0, 0, 0), width=1.0, dashes=[], tail_line_end=0, head_line_end=4))
        ms = [
            MatchRecord(annotation_id="dup", field_id="f1", match_type="exact", confidence=1.0, target_rect=[0, 0, 10, 10], target_page=1),
            MatchRecord(annotation_id="dup", field_id="f2", match_type="exact", confidence=1.0, target_rect=[20, 0, 30, 10], target_page=1),
        ]
        ams = resolve_arrows([ar], ms, [_field()], p, _profile())
        assert ams[0].head_match_method == "unresolved" and ams[0].skip_reason == "duplicate_parent_annotation_id"
        qc = write_annotations(p, out, [], [], _profile(), arrows=[ar], arrow_matches=ams)
        assert qc["arrow_skipped_ids"] == [{"arrow_id": "ar1", "reason": "duplicate_parent_annotation_id"}]


def test_prop34_pass_a_defers_on_tied_blocks():
    """904a05e, d3566d8: _best_fuzzy_block returns None on tied equal-scoring blocks."""
    blocks = [(0.0, 0.0, 20.0, 10.0, "Yes"), (0.0, 20.0, 20.0, 30.0, "Yes")]
    assert _best_fuzzy_block("Yes", blocks, 85.0) is None


def test_prop35_pass_c_scale_margin_nearer_label_and_empty_page():
    """15f290f, 0036750, 4d176e2, 904a05e, 2112ab0: Pass C guards & empty-page skip_reason."""
    pa = _annot(rect=[100.0, 100.0, 200.0, 120.0])
    pm_bad_scale = MatchRecord(annotation_id=pa.id, field_id="f0", match_type="exact", confidence=1.0, target_rect=[100.0, 100.0, 300.0, 120.0], target_page=1)
    ar = ArrowRecord(arrow_id="ar", source_page=1, tail_vertex=(100, 100), head_vertex=(110, 110),
                     tail_annotation_id=pa.id, head_text="Yes",
                     style=ArrowStyle(stroke_color=(0, 0, 0), width=1.0, dashes=[], tail_line_end=0, head_line_end=4))
    assert _resolve_transformed_proximity(ar, pm_bad_scale, pa, [_field(label="Yes")], []) is None
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "empty.pdf"
        doc = fitz.open()
        doc.new_page(width=595, height=842)
        doc.save(str(p))
        doc.close()
        pm_ok = MatchRecord(annotation_id=pa.id, field_id="f0", match_type="exact", confidence=1.0, target_rect=[100.0, 100.0, 200.0, 120.0], target_page=1)
        assert resolve_arrows([ar], [pm_ok], [], p, _profile(), annotations=[pa])[0].skip_reason is None
        fld = _field(label="Yes", rect=[105.0, 105.0, 125.0, 120.0])
        assert resolve_arrows([ar], [pm_ok], [fld], p, _profile(), annotations=[pa])[0].head_match_method == "transformed_proximity"


def test_prop36_position_only_parent_retains_arrow():
    """d3566d8: position_only parent matches qualify for arrow resolution."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "po.pdf"
        doc = fitz.open()
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((100, 110), "OptionA", fontsize=10)
        doc.save(str(p))
        doc.close()
        ar = ArrowRecord(arrow_id="ar", source_page=1, tail_vertex=(200, 110), head_vertex=(110, 110),
                         tail_annotation_id="a0", head_text="OptionA",
                         style=ArrowStyle(stroke_color=(0, 0, 0), width=1.0, dashes=[], tail_line_end=0, head_line_end=4))
        pm = MatchRecord(annotation_id="a0", field_id=None, match_type="position_only", confidence=0.5, target_rect=[90, 90, 180, 130], target_page=1, status="approved")
        ams = resolve_arrows([ar], [pm], [], p, _profile())
        assert ams[0].head_match_method == "fuzzy_in_field"


@_PDF
@given(
    font=st.sampled_from(["Arial", "Arial,Bold", "Times-Italic", "Courier,BoldOblique"]),
    text_color=_unit_rgb,
    special=st.sampled_from(["A & B <C>", "X(1)\\Y", "DM's 'quote'", "VAR1"]),
)
def test_prop37_writer_viewer_safety_arbitrary_styles_and_escapes(font, text_color, special):
    """3e5b762, 767d14b, ca4f460, 2f3383c, 1e83683, 6ee9160, 24838b7: writer stays viewer-safe."""
    with tempfile.TemporaryDirectory() as td:
        t, o = Path(td) / "t.pdf", Path(td) / "o.pdf"
        doc = fitz.open()
        doc.new_page(width=595, height=842)
        doc.save(str(t))
        doc.close()
        prof = _profile(style_defaults=StyleDefaults(use_source_style=True))
        a = _annot(content=special, style=StyleInfo(font=font, font_size=10, text_color=text_color, border_color=[1, 0, 0], fill_color=[0.8, 1, 1]))
        m = MatchRecord(annotation_id=a.id, field_id=None, match_type="exact", confidence=1.0, target_rect=[50, 50, 200, 80], target_page=1, status="approved")
        ar = ArrowRecord(arrow_id="d1", source_page=1, tail_vertex=(50, 60), head_vertex=(20, 60), tail_annotation_id=a.id, head_text="X",
                         style=ArrowStyle(stroke_color=(0, 0, 0), width=1.5, dashes=[4.0, 2.0], tail_line_end=0, head_line_end=4))
        am = ArrowMatch(arrow_id="d1", target_page=1, target_field_id=None, head_target_rect=(10, 55, 30, 65), head_match_method="fuzzy_in_field", head_confidence=1.0)
        qc = write_annotations(t, o, [m], [a], prof, arrows=[ar], arrow_matches=[am])
        assert (qc["written"], qc["arrows_written"]) == (1, 1)
        out = fitz.open(str(o))
        try:
            assert sorted(an.type[1] for an in out[0].annots()) == ["FreeText", "Line"]
            for an in out[0].annots():
                if an.type[1] == "FreeText":
                    da = out.xref_get_key(an.xref, "DA")[1]
                    fonts = set(re.findall(r"/([\w,-]+) [\d.]+ Tf", da))
                    assert fonts and fonts <= _BASE14
                    assert out.xref_get_key(an.xref, "CL")[0] == "null"
                    assert out.xref_get_key(an.xref, "IC")[0] == "null"
                    assert html.escape(special, quote=False).replace("'", "&#39;") in out.xref_get_key(an.xref, "RC")[1]
                    assert out.xref_get_key(an.xref, "DS")[0] != "null"
                elif an.type[1] == "Line":
                    assert re.search(r"/D\s*\[\s*4 2\s*\]", out.xref_get_key(an.xref, "BS")[1])
        finally:
            out.close()


# --- CSV / Session / Preferences / UI Pure Logic (Props 38-39) -------------

@_PURE
@given(vals=st.lists(st.sampled_from(["NA", "N/A", "null", "True", "123", "hello, world"]), max_size=4))
def test_prop38_csv_roundtrip_preserves_strings_and_empty(vals):
    """csv_handler: stdlib CSV handles empty lists and 'NA'/'N/A'/'null' without NaN corruption."""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "rt.csv"
        annots = [_annot(i, content=v, domain=v) for i, v in enumerate(vals)]
        export_annotations_csv(annots, p)
        got, flagged = import_annotations_csv(p, annots)
        assert flagged == [] and [r.content for r in got] == vals
        fields = [_field(i, label=v) for i, v in enumerate(vals)]
        export_fields_csv(fields, p)
        got_f, flagged_f = import_fields_csv(p, fields)
        assert flagged_f == [] and [r.label for r in got_f] == vals
        matches = [MatchRecord(annotation_id=f"a{i}", field_id=None, match_type="unmatched", confidence=0.0, target_rect=[0, 0, 1, 1], status="re-pairing") for i in range(len(vals))]
        export_matches_csv(matches, p)
        got_m, flagged_m = import_matches_csv(p, matches)
        assert flagged_m == [] and len(got_m) == len(matches)


@_PURE
@given(
    r=st.floats(-1.0, 2.0, allow_nan=False, allow_infinity=False),
    g=st.floats(-1.0, 2.0, allow_nan=False, allow_infinity=False),
    b=st.floats(-1.0, 2.0, allow_nan=False, allow_infinity=False),
    path_s=st.text(alphabet="abc\\_/<>&'123 ", min_size=1, max_size=25),
    selected=st.lists(st.sampled_from(["exact", "fuzzy", "stale"]), max_size=4),
)
def test_prop39_ui_pure_helpers_hex_filter_and_path_escaping(r, g, b, path_s, selected):
    """0691f53, 2890dc9, bf1154d: _rgb_to_hex, _restore_filter_state, breakable_path."""
    assert re.fullmatch(r"#[0-9a-f]{6}", _rgb_to_hex(r, g, b))
    escaped = breakable_path(Path(path_s))
    assert re.fullmatch(r"(?:[A-Za-z0-9 .\-]|&#\d+;|<wbr>)*", escaped)
    assert html.unescape(escaped.replace("<wbr>", "")) == str(Path(path_s))
    import ui.phase3_review as p3
    orig = p3.st
    fake = MagicMock()
    fake.session_state = {"k": selected}
    p3.st = fake
    try:
        res = p3._restore_filter_state("k", ["exact", "fuzzy"], ["fuzzy"])
        assert set(res) <= {"exact", "fuzzy"}
        if selected == []:
            assert res == []
    finally:
        p3.st = orig
