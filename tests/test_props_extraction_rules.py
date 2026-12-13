"""Property-based regression tests for extraction, PDF utils, field parser, and rule engine."""
from __future__ import annotations

import re
import tempfile
import unittest.mock
import warnings
from pathlib import Path
from types import SimpleNamespace

import fitz
from hypothesis import assume, example, given, settings, strategies as st
import pytest

from src.extractor import (
    _dedup_annotations,
    _parse_ap_border_color,
    _parse_css_color_value,
    _parse_device_rgb,
    _parse_richtext_color,
    _parse_richtext_typography,
    _stroke_to_rgb,
    extract_arrows,
)
from src.field_parser import (
    _CHECKBOX_RE,
    _DATE_RE,
    _label_is_inline_stub,
    _process_page as _parse_page_fields,
    _text_field_has_inline_label,
    extract_fields,
)
from src.models import AnnotationRecord, StyleInfo
from src.pdf_utils import (
    find_nearest_label,
    get_annotation_rects,
    get_text_blocks,
    make_clean_page,
    span_inside_annotation,
)
from src.profile_models import (
    AnchorTextConfig,
    ClassificationRule,
    FormNameConfig,
    Profile,
    ProfileMeta,
    RuleCondition,
)
from src.rule_engine import RuleEngine, TextBlock
from src.writer import _build_rc


# ---------------------------------------------------------------------------
# Shared Hypothesis strategies
# ---------------------------------------------------------------------------

_DEDUP_CATEGORY_PRIORITY = ("sdtm_mapping", "domain_label", "cross_reference", "note")

_SAFE_TOKEN_ST = st.from_regex(r"[A-Z][A-Za-z0-9]{3,10}", fullmatch=True)

_UNIT_FLOAT_ST = st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)

_COORD_ST = st.floats(min_value=10.0, max_value=500.0, allow_nan=False, allow_infinity=False)

# XML 1.0 valid characters: #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD]
_XML10_CHARS_ST = st.characters(
    exclude_categories=("Cs",),
    exclude_characters=(
        "".join(chr(c) for c in range(0x00, 0x20) if c not in (0x09, 0x0A, 0x0D))
        + "\ufffe\uffff"
    ),
)

_SPECIAL_FAMILY_CHARS = st.sampled_from(list("'\"\\<>&;() "))


def _make_profile(
    form_name_rules: FormNameConfig | None = None,
    anchor_text_config: AnchorTextConfig | None = None,
) -> Profile:
    return Profile(
        meta=ProfileMeta(name="prop-test", version="1.0"),
        domain_codes=["DM", "AE", "VS"],
        classification_rules=[
            ClassificationRule(conditions=RuleCondition(fallback=True), category="sdtm_mapping")
        ],
        form_name_rules=form_name_rules or FormNameConfig(),
        anchor_text_config=anchor_text_config or AnchorTextConfig(),
    )


@st.composite
def _positive_rect_st(draw: st.DrawFn) -> list[float]:
    x0 = draw(st.floats(min_value=0.0, max_value=400.0, allow_nan=False, allow_infinity=False))
    y0 = draw(st.floats(min_value=0.0, max_value=600.0, allow_nan=False, allow_infinity=False))
    w = draw(st.floats(min_value=1.0, max_value=200.0, allow_nan=False, allow_infinity=False))
    h = draw(st.floats(min_value=1.0, max_value=200.0, allow_nan=False, allow_infinity=False))
    return [x0, y0, x0 + w, y0 + h]


@st.composite
def _text_block_st(draw: st.DrawFn, min_x: float = 10.0, max_x: float = 400.0) -> TextBlock:
    x0 = draw(st.floats(min_value=min_x, max_value=max_x, allow_nan=False, allow_infinity=False))
    y0 = draw(st.floats(min_value=10.0, max_value=750.0, allow_nan=False, allow_infinity=False))
    w = draw(st.floats(min_value=10.0, max_value=120.0, allow_nan=False, allow_infinity=False))
    h = draw(st.floats(min_value=8.0, max_value=30.0, allow_nan=False, allow_infinity=False))
    text = draw(st.sampled_from(["Subject ID", "Adverse Event", "CDISC", "Page 1 of 5", "Study 01", "Visit Date", "Age", "Sex"]))
    font_size = draw(st.floats(min_value=6.0, max_value=24.0, allow_nan=False, allow_infinity=False))
    bold = draw(st.booleans())
    return TextBlock(text=text, font_size=font_size, bold=bold, rect=[x0, y0, x0 + w, y0 + h])


# ---------------------------------------------------------------------------
# 1. span_inside_annotation, make_clean_page, get_text_blocks
#    Commits: 37b3b59 / e568ce9 / 72cca73 / 3cb6a2a
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(
    bbox=_positive_rect_st(),
    threshold=st.floats(min_value=0.01, max_value=1.0, allow_nan=False, allow_infinity=False),
    x=_COORD_ST,
    y=_COORD_ST,
    dx=st.floats(min_value=1.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=1.0, max_value=100.0, allow_nan=False, allow_infinity=False),
)
def test_prop_span_inside_annotation_empty_and_zero_area(
    bbox: list[float],
    threshold: float,
    x: float,
    y: float,
    dx: float,
    dy: float,
) -> None:
    """Commits 37b3b59 / e568ce9 / 72cca73 / 3cb6a2a: empty/zero-area inputs return False."""
    assert span_inside_annotation(bbox, [], threshold=threshold) is False
    empty_rects = [fitz.Rect(x, y, x, y), fitz.Rect(x, y, x + dx, y), fitz.Rect(x, y, x, y + dy)]
    assert span_inside_annotation(bbox, empty_rects, threshold=threshold) is False

    non_empty = [fitz.Rect(0, 0, 1000, 1000)]
    assert span_inside_annotation([x, y, x, y + dy], non_empty, threshold=0.0) is False
    assert span_inside_annotation([x, y, x + dx, y], non_empty, threshold=0.0) is False
    assert span_inside_annotation([x + dx, y, x, y + dy], non_empty, threshold=0.0) is False


@settings(max_examples=80, deadline=None)
@given(
    bbox=_positive_rect_st(),
    rects=st.lists(_positive_rect_st(), min_size=1, max_size=5),
    t1=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    t2=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_prop_span_inside_annotation_monotone_in_threshold(
    bbox: list[float],
    rects: list[list[float]],
    t1: float,
    t2: float,
) -> None:
    """Commits 37b3b59 / e568ce9 / 72cca73 / 3cb6a2a: monotone in threshold and True when enclosed."""
    low, high = min(t1, t2), max(t1, t2)
    fitz_rects = [fitz.Rect(*r) for r in rects]
    if span_inside_annotation(bbox, fitz_rects, threshold=high):
        assert span_inside_annotation(bbox, fitz_rects, threshold=low) is True

    enclosing = [fitz.Rect(*bbox)]
    assert span_inside_annotation(bbox, enclosing, threshold=high) is True


@settings(max_examples=20, deadline=None)
@given(
    native_tok=_SAFE_TOKEN_ST,
    annot_tok=_SAFE_TOKEN_ST,
    native_y=st.floats(min_value=80.0, max_value=220.0, allow_nan=False, allow_infinity=False),
    annot_y=st.floats(min_value=320.0, max_value=520.0, allow_nan=False, allow_infinity=False),
)
def test_prop_make_clean_page_and_get_text_blocks_strip_freetext_preserve_native(
    native_tok: str,
    annot_tok: str,
    native_y: float,
    annot_y: float,
) -> None:
    """Commits 37b3b59 / e568ce9 / 72cca73 / 3cb6a2a: FreeText never leaks; Widget-adjacent text survives."""
    assume(native_tok != annot_tok)
    native_label = f"NAT_{native_tok}"
    annot_label = f"ANN_{annot_tok}"
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72.0, native_y), native_label, fontsize=11)

        widget = fitz.Widget()
        widget.rect = fitz.Rect(70.0, native_y - 12.0, 220.0, native_y + 6.0)
        widget.field_name = "f_widget"
        widget.field_type = fitz.PDF_WIDGET_TYPE_TEXT
        page.add_widget(widget)

        page.add_freetext_annot(
            fitz.Rect(72.0, annot_y, 260.0, annot_y + 30.0),
            annot_label,
            fontsize=11,
        )

        # Path 1: make_clean_page removes all annotations on a temporary copy
        temp_doc, clean_page = make_clean_page(page)
        try:
            clean_texts = [b["text"] for b in get_text_blocks(clean_page)]
            assert any(native_label in t for t in clean_texts)
            assert all(annot_label not in t for t in clean_texts)
            # Original page must remain unmutated
            assert len(list(page.annots())) >= 1
        finally:
            temp_doc.close()

        # Path 2: get_annotation_rects(types=["FreeText"]) strips FreeText only, keeping Widget-adjacent text
        ft_rects = get_annotation_rects(page, types=["FreeText"])
        filtered_texts = [b["text"] for b in get_text_blocks(page, annot_rects=ft_rects)]
        assert any(native_label in t for t in filtered_texts)
        assert all(annot_label not in t for t in filtered_texts)
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# 2. find_nearest_label
#    Commits: ea4e5da / 72cca73
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(
    marker_y0=st.floats(min_value=50.0, max_value=500.0, allow_nan=False, allow_infinity=False),
    marker_h=st.floats(min_value=10.0, max_value=220.0, allow_nan=False, allow_infinity=False),
    blocks=st.lists(_text_block_st(), min_size=0, max_size=15),
    left_tol=st.floats(min_value=0.0, max_value=150.0, allow_nan=False, allow_infinity=False),
    max_vert=st.one_of(
        st.none(),
        st.floats(min_value=0.0, max_value=150.0, allow_nan=False, allow_infinity=False),
    ),
    exclude_cdisc=st.booleans(),
)
def test_prop_find_nearest_label_invariants(
    marker_y0: float,
    marker_h: float,
    blocks: list[TextBlock],
    left_tol: float,
    max_vert: float | None,
    exclude_cdisc: bool,
) -> None:
    """Commits ea4e5da / 72cca73: respects excludes, max_vert_distance_px, left column, and min vertical gap."""
    marker_rect = [200.0, marker_y0, 340.0, marker_y0 + marker_h]
    excludes = [re.compile(r"^CDISC$", re.IGNORECASE), re.compile(r"^Page\s+\d+", re.IGNORECASE)] if exclude_cdisc else None

    label, rect = find_nearest_label(
        marker_rect=marker_rect,
        text_blocks=blocks,
        left_column_tolerance_px=left_tol,
        exclude_patterns=excludes,
        max_vert_distance_px=max_vert,
    )

    if not blocks:
        assert label == "" and rect is None
        return

    min_x0 = min(b["rect"][0] for b in blocks)
    left_threshold = min_x0 + left_tol

    eligible: list[tuple[float, float, TextBlock]] = []
    for b in blocks:
        if b["rect"][0] > left_threshold:
            continue
        t = b["text"].strip()
        if not t:
            continue
        if excludes and any(p.search(t) for p in excludes):
            continue
        by0, by1 = b["rect"][1], b["rect"][3]
        vdist = max(0.0, max(marker_rect[1], by0) - min(marker_rect[3], by1))
        if max_vert is not None and vdist > max_vert:
            continue
        cdist = abs(((by0 + by1) / 2.0) - marker_rect[1])
        eligible.append((vdist, cdist, b))

    if not eligible:
        assert label == "" and rect is None
    else:
        best_vdist, best_cdist, _ = min(eligible, key=lambda t: (t[0], t[1]))
        assert rect is not None
        assert rect[0] <= left_threshold
        if excludes:
            assert not any(p.search(label) for p in excludes)
        got_vdist = max(0.0, max(marker_rect[1], rect[1]) - min(marker_rect[3], rect[3]))
        got_cdist = abs(((rect[1] + rect[3]) / 2.0) - marker_rect[1])
        if max_vert is not None:
            assert got_vdist <= max_vert
        assert (got_vdist, got_cdist) == (best_vdist, best_cdist)


# ---------------------------------------------------------------------------
# 3. RuleEngine.extract_form_name & bold font-name detection
#    Commits: cf639d5 / f4f5019 / 72cca73 / 98e2d1a
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(
    blocks=st.lists(_text_block_st(), min_size=0, max_size=12),
    page_height=st.floats(min_value=400.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
    top_frac=st.floats(min_value=0.1, max_value=1.0, allow_nan=False, allow_infinity=False),
    min_fs=st.floats(min_value=6.0, max_value=20.0, allow_nan=False, allow_infinity=False),
    alt_radius=st.floats(min_value=10.0, max_value=300.0, allow_nan=False, allow_infinity=False),
    alt_left_tol=st.floats(min_value=5.0, max_value=200.0, allow_nan=False, allow_infinity=False),
)
def test_prop_extract_form_name_excludes_top_region_and_priority(
    blocks: list[TextBlock],
    page_height: float,
    top_frac: float,
    min_fs: float,
    alt_radius: float,
    alt_left_tol: float,
) -> None:
    """Commits cf639d5 / f4f5019 / 72cca73 / 98e2d1a: largest_bold_text excludes, top region, priority, shared form/anchor exclude list, and independence from anchor radius/left_tol."""
    excludes = [r"^CDISC$", r"^Page\s+\d+", r"^Study\b"]
    fn_rules = FormNameConfig(
        strategy="largest_bold_text",
        min_font_size=min_fs,
        exclude_patterns=excludes,
        top_region_fraction=top_frac,
        label_prefix=None,
    )
    eng_a = RuleEngine(_make_profile(fn_rules, AnchorTextConfig(radius_px=50.0, left_column_tolerance_px=20.0)))
    eng_b = RuleEngine(_make_profile(fn_rules, AnchorTextConfig(radius_px=alt_radius, left_column_tolerance_px=alt_left_tol)))
    assert eng_a.form_name_exclude_patterns is eng_a.anchor_exclude_patterns
    assert eng_b.form_name_exclude_patterns is eng_b.anchor_exclude_patterns

    name_a = eng_a.extract_form_name(blocks, page_height=page_height)
    name_b = eng_b.extract_form_name(blocks, page_height=page_height)
    assert name_a == name_b

    cutoff = top_frac * page_height
    compiled_ex = [re.compile(p, re.IGNORECASE) for p in excludes]
    eligible = [
        b for b in blocks
        if b["rect"][1] <= cutoff
        and b["font_size"] >= min_fs
        and b["text"].strip()
        and not any(p.search(b["text"].strip()) for p in compiled_ex)
    ]
    if not eligible:
        assert name_a == ""
    else:
        expected = min(eligible, key=lambda b: (0 if b["bold"] else 1, -b["font_size"], b["rect"][1]))
        assert name_a == expected["text"].strip()
        assert not any(p.search(name_a) for p in compiled_ex)


@settings(max_examples=15, deadline=None)
@given(
    bold_tok=_SAFE_TOKEN_ST,
    plain_tok=_SAFE_TOKEN_ST,
)
def test_prop_bold_font_name_detection_priority(bold_tok: str, plain_tok: str) -> None:
    """Commits cf639d5 / f4f5019 / 72cca73 / 98e2d1a: bold font name sets bold=True and beats larger plain text."""
    assume(bold_tok != plain_tok)
    bold_label = f"BLD_{bold_tok}"
    plain_label = f"PLN_{plain_tok}"
    doc = fitz.open()
    try:
        page = doc.new_page(width=595, height=842)
        # Larger non-bold text higher up, smaller bold font-name text lower (still in top 35%)
        page.insert_text((72.0, 40.0), plain_label, fontsize=18, fontname="helv")
        page.insert_text((72.0, 90.0), bold_label, fontsize=13, fontname="hebo")
        blocks = get_text_blocks(page)
    finally:
        doc.close()

    bold_blocks = [b for b in blocks if b["text"].strip() == bold_label]
    plain_blocks = [b for b in blocks if b["text"].strip() == plain_label]
    assert bold_blocks and bold_blocks[0]["bold"] is True
    assert plain_blocks and plain_blocks[0]["bold"] is False

    engine = RuleEngine(_make_profile(FormNameConfig(min_font_size=10.0, top_region_fraction=0.35)))
    assert engine.extract_form_name(blocks, page_height=842.0) == bold_label


# ---------------------------------------------------------------------------
# 4. _CHECKBOX_RE, _DATE_RE, inline label helpers, codelist pages
#    Commits: 5630e2a / 77320dc / 1ad01b9 / 0409638 / e0fb1f1
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(
    lead_ws=st.text(alphabet=" \t", max_size=3),
    trail_ws=st.text(alphabet=" \t", max_size=3),
    token=st.sampled_from(["Yes", "NO", "yes", "no", "Y/N", "y / n", "Yes / No", "YES/NO"]),
    glyph=st.sampled_from(["□", "☐", "☑", "✓", "✗"]),
    word1=st.from_regex(r"[A-Za-z]{2,8}", fullmatch=True),
    word2=st.from_regex(r"[A-Za-z]{2,8}", fullmatch=True),
)
def test_prop_checkbox_re_matches_standalone_not_sentences(
    lead_ws: str,
    trail_ws: str,
    token: str,
    glyph: str,
    word1: str,
    word2: str,
) -> None:
    """Commits 5630e2a / 77320dc / 1ad01b9 / 0409638 / e0fb1f1: _CHECKBOX_RE matches standalone/glyphs, not prose."""
    assert _CHECKBOX_RE.search(f"{lead_ws}{token}{trail_ws}") is not None
    assert _CHECKBOX_RE.search(f"{word1} {glyph} {word2}") is not None
    assert _CHECKBOX_RE.search(f"No {word1} {word2}") is None
    assert _CHECKBOX_RE.search(f"{word1} Yes {word2}") is None


@settings(max_examples=80, deadline=None)
@given(
    lead_ws=st.text(alphabet=" \t", max_size=3),
    trail_ws=st.text(alphabet=" \t", max_size=3),
    date_tok=st.sampled_from(["MM/DD/YYYY", "DD-MON-YYYY", "YY/MM/DD", "DD MON YYYY", "01/15/2024"]),
    label_words=st.lists(st.from_regex(r"[A-Za-z]{2,10}", fullmatch=True), min_size=1, max_size=4),
    fmt=st.sampled_from(["DD/MON/YYYY", "MM/DD/YYYY", "DD-MON-YYYY", "YYYY/MM/DD"]),
)
def test_prop_date_re_matches_standalone_not_parenthesized_labels(
    lead_ws: str,
    trail_ws: str,
    date_tok: str,
    label_words: list[str],
    fmt: str,
) -> None:
    """Commits 5630e2a / 77320dc / 1ad01b9 / 0409638 / e0fb1f1: _DATE_RE matches date tokens, not '<label> (fmt)'."""
    assert _DATE_RE.search(f"{lead_ws}{date_tok}{trail_ws}") is not None
    label = " ".join(label_words)
    assert _DATE_RE.search(f"{label} ({fmt})") is None


@settings(max_examples=80, deadline=None)
@given(
    w1=st.from_regex(r"[A-Za-z]{2,8}", fullmatch=True),
    w2=st.from_regex(r"[A-Za-z]{2,8}", fullmatch=True),
    w3=st.from_regex(r"[A-Za-z]{2,8}", fullmatch=True),
    underscores=st.from_regex(r"_{3,10}", fullmatch=True),
)
def test_prop_inline_label_and_stub_invariants(
    w1: str,
    w2: str,
    w3: str,
    underscores: str,
) -> None:
    """Commits 5630e2a / 77320dc / 1ad01b9 / 0409638 / e0fb1f1: inline prompt & stub invariants."""
    # No underscores -> always False
    assert _text_field_has_inline_label(f"{w1} {w2} {w3}") is False
    assert _label_is_inline_stub(w1, f"{w1} {w2}") is False

    # Leading blank with no prefix words -> False
    assert _text_field_has_inline_label(f"{underscores} {w1} {w2}") is False

    # Single-word prefix with no suffix -> False; with suffix -> True; two-word prefix -> True
    assert _text_field_has_inline_label(f"{w1} {underscores}") is False
    assert _text_field_has_inline_label(f"{w1} {underscores} {w2}") is True
    assert _text_field_has_inline_label(f"{w1} {w2} {underscores}") is True

    # Stub check: strict word prefix of marker prefix is a stub; full prefix is NOT a stub
    marker = f"{w1} {w2} {underscores}"
    assert _label_is_inline_stub(w1, marker) is True
    assert _label_is_inline_stub(f"{w1} {w2}", marker) is False
    assert _label_is_inline_stub("", marker) is False


@settings(max_examples=15, deadline=None)
@given(
    codelist_suffix=_SAFE_TOKEN_ST,
    field_label=_SAFE_TOKEN_ST,
    y_top=st.floats(min_value=30.0, max_value=200.0, allow_nan=False, allow_infinity=False),
)
def test_prop_codelist_page_yields_empty_in_extract_fields(
    codelist_suffix: str,
    field_label: str,
    y_top: float,
) -> None:
    """Commits 5630e2a / 77320dc / 1ad01b9 / 0409638 / e0fb1f1: codelist page yields [] in extract_fields."""
    profile = _make_profile(FormNameConfig(top_region_fraction=0.35))
    engine = RuleEngine(profile)
    with tempfile.TemporaryDirectory() as td:
        pdf_path = Path(td) / "codelist.pdf"
        doc = fitz.open()
        try:
            page = doc.new_page(width=595, height=842)
            page.insert_text((50.0, y_top), f"Codelist: {codelist_suffix}", fontsize=12, fontname="hebo")
            page.insert_text((50.0, 360.0), f"{field_label} _____", fontsize=11)
            page.insert_text((50.0, 400.0), "Yes", fontsize=11)
            page.insert_text((50.0, 440.0), "MM/DD/YYYY", fontsize=11)
            doc.save(str(pdf_path))
        finally:
            doc.close()

        assert extract_fields(pdf_path, profile, engine) == []


@settings(max_examples=50, deadline=None)
@given(
    day=st.integers(min_value=1, max_value=28),
    month=st.integers(min_value=1, max_value=12),
    year=st.integers(min_value=1990, max_value=2030),
    glyph=st.sampled_from(["□", "☐", "☑", "✓", "✗"]),
    underscores=st.from_regex(r"_{3,10}", fullmatch=True),
)
def test_prop_field_marker_priority_date_over_checkbox_over_text(
    day: int,
    month: int,
    year: int,
    glyph: str,
    underscores: str,
) -> None:
    """Priority order date_field > checkbox > text_field when a block matches multiple markers."""
    profile = _make_profile(FormNameConfig(min_font_size=12.0))
    engine = RuleEngine(profile)
    blocks: list[TextBlock] = [
        {"text": "LblDate", "font_size": 10.0, "bold": False, "rect": [50.0, 100.0, 110.0, 112.0]},
        {"text": f"{day:02d}/{month:02d}/{year:04d} {glyph} {underscores}", "font_size": 10.0, "bold": False, "rect": [220.0, 100.0, 360.0, 112.0]},
        {"text": "LblCheck", "font_size": 10.0, "bold": False, "rect": [50.0, 200.0, 110.0, 212.0]},
        {"text": f"{glyph} {underscores}", "font_size": 10.0, "bold": False, "rect": [220.0, 200.0, 320.0, 212.0]},
        {"text": "LblText", "font_size": 10.0, "bold": False, "rect": [50.0, 300.0, 110.0, 312.0]},
        {"text": underscores, "font_size": 10.0, "bold": False, "rect": [220.0, 300.0, 300.0, 312.0]},
    ]
    fake_page = SimpleNamespace(rect=fitz.Rect(0.0, 0.0, 595.0, 842.0))
    with unittest.mock.patch("src.field_parser._get_text_blocks", return_value=blocks):
        records = _parse_page_fields(fake_page, 1, profile, engine)

    by_label = {r.label: r.field_type for r in records}
    assert by_label == {
        "LblDate": "date_field",
        "LblCheck": "checkbox",
        "LblText": "text_field",
    }


# ---------------------------------------------------------------------------
# 5. _dedup_annotations
#    Commits: 9ff9a38 / 08c601a / e111464 / 150f667 / 18817be
# ---------------------------------------------------------------------------


@st.composite
def _annot_batch_st(draw: st.DrawFn) -> list[AnnotationRecord]:
    n = draw(st.integers(min_value=0, max_value=14))
    rect_pool = draw(
        st.lists(
            st.tuples(
                st.floats(min_value=10.0, max_value=300.0, allow_nan=False, allow_infinity=False),
                st.floats(min_value=10.0, max_value=300.0, allow_nan=False, allow_infinity=False),
                st.floats(min_value=20.0, max_value=100.0, allow_nan=False, allow_infinity=False),
                st.floats(min_value=15.0, max_value=60.0, allow_nan=False, allow_infinity=False),
            ),
            min_size=1,
            max_size=4,
        )
    )
    records: list[AnnotationRecord] = []
    for i in range(n):
        rx, ry, rw, rh = draw(st.sampled_from(rect_pool))
        jitter = draw(st.floats(min_value=0.0, max_value=1.5, allow_nan=False, allow_infinity=False))
        cat = draw(st.sampled_from(["sdtm_mapping", "domain_label", "cross_reference", "note", "not_submitted"]))
        content = draw(st.sampled_from(["DM", "AETERM", "AE=Adverse Events", "See page 1", "Note: check"]))
        records.append(
            AnnotationRecord(
                id=f"ann-{i}",
                page=draw(st.integers(min_value=1, max_value=2)),
                content=content,
                domain="AE",
                category=cat,
                matched_rule="Rule 1",
                rect=[rx + jitter, ry, rx + jitter + rw, ry + rh],
                anchor_text="Anchor",
                form_name="FormA",
                visit="V1",
                style=StyleInfo(),
            )
        )
    return records


@settings(max_examples=80, deadline=None)
@given(records=_annot_batch_st())
def test_prop_dedup_annotations_idempotent_order_preserving_and_non_expanding(
    records: list[AnnotationRecord],
) -> None:
    """Commits 9ff9a38 / 08c601a / e111464 / 150f667 / 18817be: idempotence, order, length."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        once = _dedup_annotations(records)
        twice = _dedup_annotations(once)

    assert twice == once
    assert len(once) <= len(records)

    orig_pos = {r.id: idx for idx, r in enumerate(records)}
    kept_positions = [orig_pos[r.id] for r in once]
    assert kept_positions == sorted(kept_positions)


@settings(max_examples=80, deadline=None)
@given(
    specs=st.lists(
        st.tuples(
            st.text(alphabet="ABCD1234", min_size=1, max_size=12),
            st.sampled_from(["sdtm_mapping", "domain_label", "cross_reference", "note", "not_submitted"]),
        ),
        min_size=2,
        max_size=8,
    )
)
def test_prop_dedup_annotations_exact_rect_winner_key(
    specs: list[tuple[str, str]],
) -> None:
    """Commits 9ff9a38 / 08c601a / e111464 / 150f667 / 18817be: exact-rect winner minimizes (-len, priority, idx)."""
    records = [
        AnnotationRecord(
            id=f"exact-{idx}",
            page=1,
            content=content,
            domain="DM",
            category=category,
            matched_rule="Rule",
            rect=[50.0, 50.0, 150.0, 80.0],
        )
        for idx, (content, category) in enumerate(specs)
    ]

    def _priority(cat: str) -> int:
        return _DEDUP_CATEGORY_PRIORITY.index(cat) if cat in _DEDUP_CATEGORY_PRIORITY else len(_DEDUP_CATEGORY_PRIORITY)

    expected_idx = min(
        range(len(records)),
        key=lambda i: (-len(records[i].content), _priority(records[i].category), i),
    )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        out = _dedup_annotations(records)

    assert len(out) == 1
    assert out[0].id == records[expected_idx].id


@settings(max_examples=80, deadline=None)
@given(
    x0=st.floats(min_value=20.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    y0=st.floats(min_value=20.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    w=st.floats(min_value=40.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    h=st.floats(min_value=20.0, max_value=60.0, allow_nan=False, allow_infinity=False),
    dx=st.floats(min_value=0.05, max_value=0.35, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=0.05, max_value=0.35, allow_nan=False, allow_infinity=False),
    cat_pair=st.sampled_from([("sdtm_mapping", "sdtm_mapping"), ("domain_label", "domain_label")]),
)
def test_prop_dedup_annotations_collapses_high_overlap_same_signature(
    x0: float,
    y0: float,
    w: float,
    h: float,
    dx: float,
    dy: float,
    cat_pair: tuple[str, str],
) -> None:
    """Commits 9ff9a38 / 08c601a / e111464: non-exact high-overlap same-signature records collapse with warning."""
    r1 = [x0, y0, x0 + w, y0 + h]
    r2 = [x0 + dx, y0 + dy, x0 + dx + w, y0 + dy + h]
    assert [round(v, 2) for v in r1] != [round(v, 2) for v in r2]

    first = AnnotationRecord(
        id="ho-0",
        page=1,
        content="CO (Comments)",
        domain="CO",
        category=cat_pair[0],
        matched_rule="Rule 1",
        rect=r1,
        anchor_text="Anchor",
        form_name="FormA",
        visit="V1",
    )
    near_overlay = AnnotationRecord(
        id="ho-1",
        page=1,
        content="CO (Comments)",
        domain="CO",
        category=cat_pair[1],
        matched_rule="Rule 2",
        rect=r2,
        anchor_text="Anchor",
        form_name="FormA",
        visit="V1",
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        deduped = _dedup_annotations([first, near_overlay])

    assert [r.id for r in deduped] == ["ho-0"]
    assert any(
        issubclass(w_item.category, UserWarning) and "high_overlap" in str(w_item.message)
        for w_item in caught
    )

    # Distinct signature or disjoint rect must NOT collapse
    different_sig = near_overlay.model_copy(update={"content": "OTHER_VAR"})
    disjoint = near_overlay.model_copy(update={"rect": [x0 + w + 20.0, y0, x0 + 2 * w + 20.0, y0 + h]})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        assert len(_dedup_annotations([first, different_sig])) == 2
        assert len(_dedup_annotations([first, disjoint])) == 2


# ---------------------------------------------------------------------------
# 6. Color parsing, AP border color, RC cascade & typography round-trip
#    Commits: 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(r=_UNIT_FLOAT_ST, g=_UNIT_FLOAT_ST, b=_UNIT_FLOAT_ST)
def test_prop_parse_device_rgb_valid_inputs(r: float, g: float, b: float) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: valid rg -> [0, 1]^3."""
    parsed = _parse_device_rgb(f"BT /Helv 10 Tf {r:.4f} {g:.4f} {b:.4f} rg ET")
    assert parsed is not None
    assert len(parsed) == 3
    assert all(0.0 <= c <= 1.0 for c in parsed)


@example(raw="-0.5 0.25 0.75 rg")
@settings(max_examples=80, deadline=None)
@given(
    raw=st.one_of(
        st.tuples(
            st.floats(min_value=1.01, max_value=100.0, allow_nan=False, allow_infinity=False),
            _UNIT_FLOAT_ST,
            _UNIT_FLOAT_ST,
        ).map(lambda t: f"{t[0]} {t[1]} {t[2]} rg"),
        st.tuples(
            st.floats(min_value=-100.0, max_value=-0.01, allow_nan=False, allow_infinity=False),
            _UNIT_FLOAT_ST,
            _UNIT_FLOAT_ST,
        ).map(lambda t: f"{t[0]} {t[1]} {t[2]} rg"),
        st.tuples(
            _UNIT_FLOAT_ST,
            st.floats(min_value=-100.0, max_value=-0.01, allow_nan=False, allow_infinity=False),
            _UNIT_FLOAT_ST,
        ).map(lambda t: f"{t[0]} {t[1]} {t[2]} rg"),
        st.sampled_from([
            ". 0 0 rg",
            "1.2.3 0.5 0.5 rg",
            "0.5 . 0.5 rg",
            "-0.5 0.25 0.75 rg",
            "0.5 -0.25 0.75 rg",
            "foo0.5 0.25 0.75 rg",
            "--0.5 0.25 0.75 rg",
        ]),
    )
)
def test_prop_parse_device_rgb_rejects_out_of_range_or_malformed(raw: str) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: invalid/out-of-range rg -> None."""
    assert _parse_device_rgb(raw) is None


@settings(max_examples=80, deadline=None)
@given(
    r=st.integers(min_value=0, max_value=255),
    g=st.integers(min_value=0, max_value=255),
    b=st.integers(min_value=0, max_value=255),
    mode=st.sampled_from(["hex6", "hex3", "rgb"]),
)
def test_prop_parse_css_color_value_valid_inputs(r: int, g: int, b: int, mode: str) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: valid CSS colors -> [0, 1]^3; rgb(>255) clamps."""
    if mode == "hex6":
        raw = f"#{r:02x}{g:02X}{b:02x}"
    elif mode == "hex3":
        raw = f"#{r % 16:x}{g % 16:X}{b % 16:x}"
    else:
        raw = f"rgb({r}, {g}, {b})"
    parsed = _parse_css_color_value(raw)
    assert parsed is not None
    assert len(parsed) == 3
    assert all(0.0 <= c <= 1.0 for c in parsed)

    clamped = _parse_css_color_value(f"rgb({r + 256}, {g}, {b})")
    assert clamped == pytest.approx([1.0, g / 255.0, b / 255.0])


@settings(max_examples=80, deadline=None)
@given(
    raw=st.one_of(
        st.sampled_from(["#", "#1", "#12", "#1234", "#12345", "#1234567", "#xyz", "#gggggg", "rgb(-1, 0, 0)", "rgb(1, 2)", "notacolor"]),
        st.text(min_size=1, max_size=12).filter(lambda s: s.strip().startswith("#") and not re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", s.strip())),
    )
)
def test_prop_parse_css_color_value_rejects_malformed_or_out_of_range(raw: str) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: malformed CSS -> None."""
    assert _parse_css_color_value(raw) is None


@settings(max_examples=80, deadline=None)
@given(
    stroke=st.one_of(
        st.tuples(_UNIT_FLOAT_ST),
        st.tuples(_UNIT_FLOAT_ST, _UNIT_FLOAT_ST, _UNIT_FLOAT_ST),
        st.tuples(_UNIT_FLOAT_ST, _UNIT_FLOAT_ST, _UNIT_FLOAT_ST, _UNIT_FLOAT_ST),
    )
)
def test_prop_stroke_to_rgb_maps_channels_to_unit_cube(stroke: tuple[float, ...]) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: Gray/RGB/CMYK -> [0, 1]^3."""
    rgb = _stroke_to_rgb(stroke)
    assert isinstance(rgb, tuple) and len(rgb) == 3
    assert all(0.0 <= c <= 1.0 for c in rgb)


@settings(max_examples=20, deadline=None)
@given(
    first_rgb=st.tuples(_UNIT_FLOAT_ST, _UNIT_FLOAT_ST, _UNIT_FLOAT_ST),
    last_rgb=st.tuples(_UNIT_FLOAT_ST, _UNIT_FLOAT_ST, _UNIT_FLOAT_ST),
    include_rg=st.booleans(),
)
def test_prop_parse_ap_border_color_last_rg_ignores_rgbcolorspace(
    first_rgb: tuple[float, float, float],
    last_rgb: tuple[float, float, float],
    include_rg: bool,
) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: last RG\\b wins; RGBcolorspace ignored."""
    doc = fitz.open()
    try:
        page = doc.new_page(width=400, height=400)
        annot = page.add_freetext_annot(fitz.Rect(20, 20, 150, 50), "TEST")
        annot.update()
        ap_ref = doc.xref_get_key(annot.xref, "AP/N")
        n_num = int(ap_ref[1].split()[0])
        if include_rg:
            stream_bytes = (
                f"/RGBcolorspace cs\n"
                f"{first_rgb[0]:.4f} {first_rgb[1]:.4f} {first_rgb[2]:.4f} RG\n"
                f"{last_rgb[0]:.4f} {last_rgb[1]:.4f} {last_rgb[2]:.4f} RG\n"
            ).encode("latin-1")
            doc.update_stream(n_num, stream_bytes)
            got = _parse_ap_border_color(doc, annot)
            assert got is not None
            for g_val, exp_val in zip(got, last_rgb):
                assert abs(g_val - round(exp_val, 4)) < 1e-6
        else:
            doc.update_stream(n_num, b"/RGBcolorspace cs\n0 0 100 30 re S\n")
            assert _parse_ap_border_color(doc, annot) is None
            doc.update_stream(n_num, b"0.1 0.2 0.3 RG\n-0.5 0.25 0.75 RG\n")
            assert _parse_ap_border_color(doc, annot) is None
    finally:
        doc.close()


@example(colors=[(0x11, 0x22, 0x33)], bad_tail="#abc-def")
@settings(max_examples=80, deadline=None)
@given(
    colors=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=255),
            st.integers(min_value=0, max_value=255),
            st.integers(min_value=0, max_value=255),
        ),
        min_size=1,
        max_size=5,
    ),
    bad_tail=st.sampled_from(["#abc-def", "#12345", "#1234567", "#xyz", "rgb(-1, 0, 0)", "#abc extra"]),
)
def test_prop_parse_richtext_color_last_declaration_cascade(
    colors: list[tuple[int, int, int]],
    bad_tail: str,
) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: last valid color declaration wins and trailing invalid color is ignored."""
    spans = "".join(
        f'<span style="background-color:#FFFFFF;color:#{r:02X}{g:02X}{b:02X}">x</span>'
        for r, g, b in colors
    )
    rc = f'<body><p>{spans}<span style="color:{bad_tail}">bad</span></p></body>'
    got = _parse_richtext_color(rc)
    assert got is not None
    lr, lg, lb = colors[-1]
    assert got == [lr / 255.0, lg / 255.0, lb / 255.0]


@settings(max_examples=80, deadline=None)
@given(
    family=st.text(
        alphabet=st.one_of(_SPECIAL_FAMILY_CHARS, _XML10_CHARS_ST),
        min_size=1,
        max_size=30,
    ).filter(lambda s: s.replace("\r", "").replace("\n", "").strip() != ""),
    content=st.text(alphabet=_XML10_CHARS_ST, min_size=0, max_size=40),
    size=st.floats(min_value=4.0, max_value=72.0, allow_nan=False, allow_infinity=False),
)
def test_prop_parse_richtext_typography_roundtrips_xml_family(
    family: str,
    content: str,
    size: float,
) -> None:
    """Commits 5e60ab8 / dcebb1e / 462ca32 / 3a54306 / 24838b7 / da85511: round-trips arbitrary XML-1.0 family."""
    rc = _build_rc(content, family, size, is_bold=True, is_italic=False, text_color=(0.1, 0.2, 0.3))
    parsed_family, parsed_size, parsed_bold, parsed_italic = _parse_richtext_typography(rc)
    expected_family = family.replace("\r", "").replace("\n", "").replace("\f", "").replace("\x00", "").strip()
    assert parsed_family == expected_family
    assert parsed_size == pytest.approx(round(size, 2), abs=0.01)
    assert parsed_bold is True
    assert parsed_italic is False


# ---------------------------------------------------------------------------
# 7. extract_arrows distinct xref -> distinct arrow_id
#    Commit: 2814b48
# ---------------------------------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(
    vx0=st.floats(min_value=80.0, max_value=140.0, allow_nan=False, allow_infinity=False),
    vy0=st.floats(min_value=100.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    vx1=st.floats(min_value=220.0, max_value=320.0, allow_nan=False, allow_infinity=False),
    vy1=st.floats(min_value=100.0, max_value=200.0, allow_nan=False, allow_infinity=False),
)
def test_prop_extract_arrows_distinct_xref_distinct_arrow_id(
    vx0: float,
    vy0: float,
    vx1: float,
    vy1: float,
) -> None:
    """Commit 2814b48: distinct xrefs on identical-geometry connectors yield distinct arrow_ids."""
    profile = _make_profile()
    with tempfile.TemporaryDirectory() as td:
        pdf_path = Path(td) / "arrows.pdf"
        doc = fitz.open()
        try:
            page = doc.new_page(width=595, height=842)
            page.insert_text((vx1 + 4.0, vy1), "TARGET_FIELD", fontsize=11)

            a1 = page.add_line_annot(fitz.Point(vx0, vy0), fitz.Point(vx1, vy1))
            a1.set_colors(stroke=[1.0, 0.0, 0.0])
            a1.set_line_ends(0, 4)
            a1.update()

            a2 = page.add_line_annot(fitz.Point(vx0, vy0), fitz.Point(vx1, vy1))
            a2.set_colors(stroke=[0.0, 0.0, 1.0])
            a2.set_line_ends(0, 4)
            a2.update()

            assert a1.xref != a2.xref
            doc.save(str(pdf_path))
        finally:
            doc.close()

        annot = AnnotationRecord(
            id="parent-1",
            page=1,
            content="AETERM",
            domain="AE",
            category="sdtm_mapping",
            matched_rule="Rule 1",
            rect=[vx0 - 40.0, vy0 - 10.0, vx0, vy0 + 10.0],
        )
        arrow_records, _ = extract_arrows(pdf_path, [annot], profile)
        assert len(arrow_records) == 2
        assert arrow_records[0].arrow_id != arrow_records[1].arrow_id
