"""Property-based regression tests for writer, CSV/Session I/O, profile loader, and UI helpers."""
from __future__ import annotations

import copy
import csv
import html
import re
import tempfile
import unittest.mock
import xml.etree.ElementTree as ET
from pathlib import Path

import fitz
from hypothesis import assume, example, given, settings, strategies as st
import pytest

from src.csv_handler import (
    export_annotations_csv,
    export_fields_csv,
    export_matches_csv,
    import_annotations_csv,
    import_fields_csv,
    import_matches_csv,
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
from src.profile_loader import _deep_merge, _resolve_inheritance
from src.profile_models import (
    ClassificationRule,
    Profile,
    ProfileMeta,
    RuleCondition,
    StyleDefaults,
)
from src.session import Session
from src.extractor import _parse_richtext_typography
from src.writer import (
    _build_rc,
    _clamp_rgb,
    _normalise_font_name,
    build_qc_report,
    write_annotations,
)
from tests.test_guardrails import BASE14_FONTS
import ui.components as components
import ui.phase3_review as phase3_review
import ui.profile_editor as profile_editor


# ---------------------------------------------------------------------------
# Shared Hypothesis strategies
# ---------------------------------------------------------------------------

_XML10_CHARS_ST = st.characters(
    exclude_categories=("Cs",),
    exclude_characters=(
        "".join(chr(c) for c in range(0x00, 0x20) if c not in (0x09, 0x0A, 0x0D))
        + "\ufffe\uffff"
    ),
)

_FAMILY_SPECIAL_CHARS_ST = st.sampled_from(list("<>&\"'\\;()\r\n\f\x00"))

_FINITE_FLOAT_ST = st.floats(
    min_value=-1e4, max_value=1e4, allow_nan=False, allow_infinity=False
)

_UNIT_FLOAT_ST = st.floats(
    min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False
)

# CSV text without standalone CR or NUL line-ending ambiguity
_CSV_TEXT_ST = st.text(
    alphabet=st.characters(
        exclude_categories=("Cs",),
        exclude_characters="\r\x00",
    ),
    min_size=0,
    max_size=40,
)

_CSV_ID_ST = st.from_regex(r"fld-[A-Za-z0-9_-]{1,10}", fullmatch=True)


def _make_profile(use_source_style: bool = False) -> Profile:
    return Profile(
        meta=ProfileMeta(name="prop-writer", version="1.0"),
        domain_codes=["DM", "AE", "VS"],
        classification_rules=[
            ClassificationRule(
                conditions=RuleCondition(fallback=True),
                category="sdtm_mapping",
            )
        ],
        style_defaults=StyleDefaults(use_source_style=use_source_style),
    )


# ---------------------------------------------------------------------------
# 1. _build_rc, _normalise_font_name, _clamp_rgb, build_qc_report
#    Commits: 3e5b762 / 767d14b / ca4f460 / 2f3383c / 1e83683 / d841792 / da85511
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(
    content=st.text(alphabet=_XML10_CHARS_ST, min_size=0, max_size=60),
    family=st.text(
        alphabet=st.one_of(_FAMILY_SPECIAL_CHARS_ST, _XML10_CHARS_ST),
        min_size=0,
        max_size=40,
    ),
    size=st.floats(min_value=1.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    is_bold=st.booleans(),
    is_italic=st.booleans(),
    text_color=st.tuples(_FINITE_FLOAT_ST, _FINITE_FLOAT_ST, _FINITE_FLOAT_ST),
)
def test_prop_build_rc_xml_valid_color_clamped_and_family_roundtrips(
    content: str,
    family: str,
    size: float,
    is_bold: bool,
    is_italic: bool,
    text_color: tuple[float, float, float],
) -> None:
    """Commits 3e5b762..da85511: _build_rc emits valid XML, clamps color, preserves content & family."""
    rc = _build_rc(content, family, size, is_bold, is_italic, text_color)
    root = ET.fromstring(rc)

    span = root.find(".//{http://www.w3.org/1999/xhtml}span")
    assert span is not None

    # XML 1.0 normalizes \r\n and \r to \n
    expected_content = content.replace("\r\n", "\n").replace("\r", "\n")
    assert (span.text or "") == expected_content

    style_attr = span.attrib["style"]
    color_match = re.search(r"color:(#[0-9A-F]{6})\b", style_attr)
    assert color_match is not None
    expected_hex = "#{:02X}{:02X}{:02X}".format(
        *(max(0, min(255, round(c * 255))) for c in text_color)
    )
    assert color_match.group(1) == expected_hex

    sanitized_family = (
        family.replace("\r", "")
        .replace("\n", "")
        .replace("\f", "")
        .replace("\x00", "")
        .strip()
    )
    parsed_family, _, parsed_bold, parsed_italic = _parse_richtext_typography(rc)
    assert parsed_bold is is_bold
    assert parsed_italic is is_italic
    if sanitized_family:
        assert parsed_family == sanitized_family


@settings(max_examples=80, deadline=None)
@given(raw=st.text(min_size=0, max_size=60))
def test_prop_normalise_font_name_always_returns_base14(raw: str) -> None:
    """Commits 3e5b762..da85511: _normalise_font_name always produces a BASE14_FONTS standard name."""
    alias, pdf_name, is_bold, is_italic = _normalise_font_name(raw)
    assert pdf_name in BASE14_FONTS
    assert isinstance(alias, str) and len(alias) == 4
    assert isinstance(is_bold, bool)
    assert isinstance(is_italic, bool)


@settings(max_examples=80, deadline=None)
@given(
    color=st.one_of(
        st.lists(_FINITE_FLOAT_ST, min_size=0, max_size=5),
        st.tuples(_FINITE_FLOAT_ST, _FINITE_FLOAT_ST, _FINITE_FLOAT_ST),
    ),
    fallback=st.tuples(_UNIT_FLOAT_ST, _UNIT_FLOAT_ST, _UNIT_FLOAT_ST),
)
def test_prop_clamp_rgb_always_unit_cube(
    color: list[float] | tuple[float, ...],
    fallback: tuple[float, float, float],
) -> None:
    """Commits 3e5b762..da85511: _clamp_rgb always returns a 3-tuple in [0.0, 1.0]^3."""
    res = _clamp_rgb(color, fallback)
    assert isinstance(res, tuple) and len(res) == 3
    assert all(0.0 <= c <= 1.0 for c in res)


@settings(max_examples=80, deadline=None)
@given(
    entries=st.lists(
        st.tuples(
            st.sampled_from(["exact", "fuzzy", "position_only", "unmatched", "manual"]),
            st.sampled_from(["approved", "pending", "re-pairing"]),
            st.booleans(),
            st.booleans(),
        ),
        min_size=0,
        max_size=20,
    )
)
def test_prop_build_qc_report_partition_and_invalid_rects(
    entries: list[tuple[str, str, bool, bool]],
) -> None:
    """Commits 3e5b762..da85511: build_qc_report obeys written+skipped==total_matches and keeps invalid_rect_ids."""
    matches: list[MatchRecord] = []
    written_ids: list[str] = []
    skipped_ids: list[str] = []
    invalid_rect_ids: list[str] = []

    for idx, (mtype, status, valid_rect, adjusted) in enumerate(entries):
        aid = f"a-{idx}"
        rect = [10.0, 10.0, 100.0, 30.0] if valid_rect else [100.0, 10.0, 10.0, 30.0]
        matches.append(
            MatchRecord(
                annotation_id=aid,
                field_id=None if mtype == "unmatched" else f"f-{idx}",
                match_type=mtype,
                confidence=0.9,
                target_rect=rect,
                target_page=1,
                status=status,
                placement_adjusted=adjusted,
            )
        )
        if status == "approved" and valid_rect:
            written_ids.append(aid)
        else:
            skipped_ids.append(aid)
            if status == "approved" and not valid_rect:
                invalid_rect_ids.append(aid)

    report = build_qc_report(matches, written_ids, skipped_ids, invalid_rect_ids)
    assert report["total_matches"] == len(matches)
    assert report["written"] + report["skipped"] == report["total_matches"]
    assert report["invalid_rect_ids"] == invalid_rect_ids


# ---------------------------------------------------------------------------
# 2. write_annotations bounded PyMuPDF sweep
#    Commits: 5534f41 / 1e83683 / 24838b7 / d841792 / da85511
# ---------------------------------------------------------------------------


@st.composite
def _writer_sweep_case_st(draw: st.DrawFn) -> dict:
    num_pages = draw(st.integers(min_value=2, max_value=3))
    use_source_style = draw(st.booleans())
    n_annots = draw(st.integers(min_value=1, max_value=6))

    annotations: list[AnnotationRecord] = []
    matches: list[MatchRecord] = []
    for i in range(n_annots):
        aid = f"ann-{i}"
        src_page = draw(st.integers(min_value=1, max_value=num_pages))
        # Explicitly exercise target_page != annot.page as well as out-of-page targets
        target_page = draw(st.integers(min_value=0, max_value=num_pages + 1))
        if target_page == src_page and num_pages >= 2:
            target_page = (src_page % num_pages) + 1

        rect_kind = draw(st.sampled_from(["valid", "valid", "inverted", "short"]))
        if rect_kind == "valid":
            x0 = 40.0 + (i % 3) * 140.0
            y0 = 60.0 + i * 45.0
            target_rect = [x0, y0, x0 + 120.0, y0 + 25.0]
        elif rect_kind == "inverted":
            target_rect = [200.0, 200.0, 100.0, 150.0]
        else:
            target_rect = [10.0, 20.0]

        font = draw(st.sampled_from(["Arial,Bold", "Times-Italic", "Courier-BoldOblique", "CustomFont", "Arial"]))
        font_size = draw(st.floats(min_value=7.0, max_value=16.0, allow_nan=False, allow_infinity=False))
        dashes = draw(st.sampled_from([None, [], [3], [4, 2]]))
        fill_color = draw(st.one_of(st.none(), st.lists(_UNIT_FLOAT_ST, min_size=3, max_size=3)))
        text_color = draw(st.lists(_FINITE_FLOAT_ST, min_size=3, max_size=3))
        border_color = draw(st.lists(_FINITE_FLOAT_ST, min_size=3, max_size=3))
        rotation = draw(st.sampled_from([0, 90, 180, 270]))
        category = draw(st.sampled_from(["sdtm_mapping", "domain_label", "cross_reference", "note"]))
        status = draw(st.sampled_from(["approved", "approved", "pending", "re-pairing"]))

        annotations.append(
            AnnotationRecord(
                id=aid,
                page=src_page,
                content=f"VAR_{i} (DM)",
                domain="DM",
                category=category,
                matched_rule="Rule 1",
                rect=[40.0, 60.0, 140.0, 85.0],
                style=StyleInfo(
                    font=font,
                    font_size=font_size,
                    text_color=text_color,
                    border_color=border_color,
                    fill_color=fill_color,
                    border_width=draw(st.sampled_from([-1.0, 1.0, 2.0])),
                    border_dashes=dashes,
                ),
                rotation=rotation,
            )
        )
        matches.append(
            MatchRecord(
                annotation_id=aid,
                field_id=f"fld-{i}",
                match_type="exact",
                confidence=0.95,
                target_rect=target_rect,
                target_page=target_page,
                status=status,
            )
        )

    arrows: list[ArrowRecord] = []
    arrow_matches: list[ArrowMatch] = []
    for j in range(draw(st.integers(min_value=0, max_value=3))):
        arr_id = f"arr-{j}"
        parent_id = f"ann-{j % n_annots}"
        method = draw(st.sampled_from(["fuzzy_in_field", "transformed_proximity", "fuzzy_on_page", "unresolved"]))
        skip_reason = (
            draw(st.sampled_from([None, "duplicate_parent_annotation_id", "no_parent_match"]))
            if method == "unresolved"
            else None
        )
        arrows.append(
            ArrowRecord(
                arrow_id=arr_id,
                source_page=1,
                tail_vertex=(50.0, 70.0),
                head_vertex=(220.0, 70.0),
                head_source_rect=(220.0, 60.0, 300.0, 80.0),
                tail_annotation_id=parent_id,
                head_text="Field",
                style=ArrowStyle(
                    stroke_color=(0.0, 0.0, 0.0),
                    width=1.5,
                    dashes=draw(st.sampled_from([[], [3.0, 2.0]])),
                    tail_line_end=0,
                    head_line_end=4,
                    opacity=1.0,
                ),
            )
        )
        arrow_matches.append(
            ArrowMatch(
                arrow_id=arr_id,
                target_page=draw(st.sampled_from([None, 1, num_pages + 1])),
                target_field_id=f"fld-{j}",
                head_target_rect=None if method == "unresolved" else (220.0, 60.0, 300.0, 80.0),
                head_match_method=method,
                head_confidence=0.0 if method == "unresolved" else 0.9,
                skip_reason=skip_reason,
            )
        )

    return {
        "num_pages": num_pages,
        "use_source_style": use_source_style,
        "annotations": annotations,
        "matches": matches,
        "arrows": arrows,
        "arrow_matches": arrow_matches,
    }


@settings(max_examples=15, deadline=None)
@given(case=_writer_sweep_case_st())
def test_prop_write_annotations_viewer_safe_and_page_targeted(case: dict) -> None:
    """Commits 5534f41..da85511: target_page landing, zero /CL bytes, /RC+/DS present, written+skipped==total."""
    num_pages = case["num_pages"]
    profile = _make_profile(use_source_style=case["use_source_style"])
    matches: list[MatchRecord] = case["matches"]
    annotations: list[AnnotationRecord] = case["annotations"]

    expected_per_page: dict[int, int] = {p: 0 for p in range(1, num_pages + 1)}
    expected_written_annots: set[str] = set()
    for m in matches:
        if (
            m.status == "approved"
            and 1 <= m.target_page <= num_pages
            and len(m.target_rect) == 4
            and m.target_rect[2] > m.target_rect[0]
            and m.target_rect[3] > m.target_rect[1]
        ):
            expected_per_page[m.target_page] += 1
            expected_written_annots.add(m.annotation_id)

    arrow_by_id = {a.arrow_id: a for a in case["arrows"]}
    expected_arrow_skipped: list[dict[str, str]] = []
    for am in case["arrow_matches"]:
        arr = arrow_by_id.get(am.arrow_id)
        if am.head_match_method == "unresolved" or am.head_target_rect is None:
            expected_arrow_skipped.append({"arrow_id": am.arrow_id, "reason": am.skip_reason or "head_unresolved"})
        elif arr is None or arr.tail_annotation_id not in expected_written_annots:
            expected_arrow_skipped.append({"arrow_id": am.arrow_id, "reason": "parent_not_written"})
        elif am.target_page is None or not (1 <= am.target_page <= num_pages):
            expected_arrow_skipped.append({"arrow_id": am.arrow_id, "reason": "invalid_target_page"})

    with tempfile.TemporaryDirectory() as td:
        target_pdf = Path(td) / "target.pdf"
        out_pdf = Path(td) / "output.pdf"

        doc = fitz.open()
        try:
            for _ in range(num_pages):
                doc.new_page(width=595, height=842)
            doc.save(str(target_pdf))
        finally:
            doc.close()

        report = write_annotations(
            target_pdf,
            out_pdf,
            matches,
            annotations,
            profile,
            arrows=case["arrows"],
            arrow_matches=case["arrow_matches"],
        )

        assert report["written"] + report["skipped"] == report["total_matches"]
        assert report["written"] == sum(expected_per_page.values())
        assert report["arrows_written"] + report["arrows_skipped"] == report["arrows_total"]
        assert report["arrow_skipped_ids"] == expected_arrow_skipped
        assert report["arrows_skipped"] == len(expected_arrow_skipped)

        pdf_bytes = out_pdf.read_bytes()
        assert b"/CL" not in pdf_bytes

        out_doc = fitz.open(str(out_pdf))
        try:
            for pno in range(1, num_pages + 1):
                page = out_doc[pno - 1]
                freetexts = [a for a in page.annots() if a.type[1] == "FreeText"]
                assert len(freetexts) == expected_per_page[pno]
                for ft in freetexts:
                    assert out_doc.xref_get_key(ft.xref, "CL")[0] == "null"
                    assert out_doc.xref_get_key(ft.xref, "RC")[0] != "null"
                    assert out_doc.xref_get_key(ft.xref, "DS")[0] != "null"
        finally:
            out_doc.close()


# ---------------------------------------------------------------------------
# 3. CSV & Session invariants
#    Commit: 9f0a420
# ---------------------------------------------------------------------------


@example(items=[("null", "", "", "", "", "")])
@settings(max_examples=25, deadline=None)
@given(
    items=st.lists(
        st.tuples(_CSV_TEXT_ST, _CSV_TEXT_ST, _CSV_TEXT_ST, _CSV_TEXT_ST, _CSV_TEXT_ST, _CSV_TEXT_ST),
        min_size=1,
        max_size=8,
    ),
)
def test_prop_csv_annotations_roundtrip(
    items: list[tuple[str, str, str, str, str, str]],
) -> None:
    """Commit 9f0a420: AnnotationRecord CSV round-trips arbitrary UTF-8 batches."""
    records = [
        AnnotationRecord(
            id=f"ann-{i}",
            page=i + 1,
            content=c,
            domain=d,
            category="sdtm_mapping",
            matched_rule=mr,
            rect=[10.0, 20.0, 100.0, 40.0],
            anchor_text=at,
            anchor_rect=[5.0, 20.0, 9.0, 40.0],
            form_name=fn,
            visit=v,
            style=StyleInfo(),
        )
        for i, (c, d, mr, at, fn, v) in enumerate(items)
    ]

    with tempfile.TemporaryDirectory() as td:
        csv_path = Path(td) / "annots.csv"
        export_annotations_csv(records, csv_path)
        updated, flagged = import_annotations_csv(csv_path, records)
        assert flagged == []
        assert updated == records


@example(items=[("", "", "null")])
@settings(max_examples=25, deadline=None)
@given(
    items=st.lists(
        st.tuples(_CSV_TEXT_ST, _CSV_TEXT_ST, _CSV_TEXT_ST),
        min_size=1,
        max_size=8,
    ),
)
def test_prop_csv_fields_roundtrip(
    items: list[tuple[str, str, str]],
) -> None:
    """Commit 9f0a420: FieldRecord CSV round-trips arbitrary UTF-8 batches."""
    fields = [
        FieldRecord(
            id=f"fld-{i}",
            page=i + 1,
            label=lbl,
            form_name=fn,
            visit=v,
            rect=[10.0, 20.0, 80.0, 35.0],
            field_type="text_field",
            page_width=595.0,
            page_height=842.0,
        )
        for i, (lbl, fn, v) in enumerate(items)
    ]

    with tempfile.TemporaryDirectory() as td:
        csv_path = Path(td) / "fields.csv"
        export_fields_csv(fields, csv_path)
        updated, flagged = import_fields_csv(csv_path, fields)
        assert flagged == []
        assert updated == fields


@example(items=[(None, "exact", 0.0, "pending", "null", False)])
@settings(max_examples=25, deadline=None)
@given(
    items=st.lists(
        st.tuples(
            st.one_of(st.none(), _CSV_ID_ST),
            st.sampled_from(["exact", "fuzzy", "position_only", "manual", "unmatched"]),
            _UNIT_FLOAT_ST,
            st.sampled_from(["pending", "approved", "re-pairing"]),
            _CSV_TEXT_ST,
            st.booleans(),
        ),
        min_size=1,
        max_size=8,
    ),
)
def test_prop_csv_matches_roundtrip(
    items: list[tuple[str | None, str, float, str, str, bool]],
) -> None:
    """Commit 9f0a420: MatchRecord CSV round-trips arbitrary UTF-8 batches."""
    matches = [
        MatchRecord(
            annotation_id=f"m-{i}",
            field_id=fid,
            match_type=mtype,
            confidence=conf,
            target_rect=[10.0, 20.0, 110.0, 40.0],
            target_page=i + 1,
            status=status,
            user_notes=notes,
            placement_adjusted=adj,
        )
        for i, (fid, mtype, conf, status, notes, adj) in enumerate(items)
    ]

    with tempfile.TemporaryDirectory() as td:
        csv_path = Path(td) / "matches.csv"
        export_matches_csv(matches, csv_path)
        updated, flagged = import_matches_csv(csv_path, matches)
        assert flagged == []
        assert updated == matches


@settings(max_examples=25, deadline=None)
@given(
    n=st.integers(min_value=2, max_value=8),
    keep_mask=st.lists(st.booleans(), min_size=2, max_size=8),
    note_raw=st.text(alphabet="abc, \"'中\n", min_size=0, max_size=25),
    legacy_status=st.sampled_from(["rejected", "modified"]),
)
def test_prop_csv_partial_never_deletes_and_migrates_legacy_statuses(
    n: int,
    keep_mask: list[bool],
    note_raw: str,
    legacy_status: str,
) -> None:
    """Commit 9f0a420: partial CSVs never delete omitted records, flag missing IDs, and migrate rejected/modified."""
    annots = [
        AnnotationRecord(
            id=f"ann-{i}",
            page=i + 1,
            content=f"c_{i}_{note_raw}",
            domain="DM",
            category="sdtm_mapping",
            matched_rule="Rule 1",
            rect=[10.0, 20.0, 100.0, 40.0],
            anchor_text=f"a_{i}",
            form_name="Form",
            visit="V1",
            style=StyleInfo(),
        )
        for i in range(n)
    ]
    fields = [
        FieldRecord(
            id=f"fld-{i}",
            page=i + 1,
            label=f"lbl_{i}_{note_raw}",
            form_name="Form",
            visit="V1",
            rect=[10.0, 20.0, 80.0, 35.0],
            field_type="text_field",
        )
        for i in range(n)
    ]
    matches = [
        MatchRecord(
            annotation_id=f"ann-{i}",
            field_id=f"fld-{i}",
            match_type="exact",
            confidence=0.9,
            target_rect=[10.0, 20.0, 110.0, 40.0],
            target_page=i + 1,
            status="pending",
            user_notes=f"u_{i}_{note_raw}",
        )
        for i in range(n)
    ]

    keep_indices = [i for i in range(n) if keep_mask[i % len(keep_mask)]]
    if not keep_indices:
        keep_indices = [0]
    keep_set = set(keep_indices)

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        a_csv = td_path / "a_partial.csv"
        export_annotations_csv([annots[i] for i in keep_indices], a_csv)
        a_upd, a_flag = import_annotations_csv(a_csv, annots)
        assert a_upd == annots
        assert a_flag == [annots[i].id for i in range(n) if i not in keep_set]

        f_csv = td_path / "f_partial.csv"
        export_fields_csv([fields[i] for i in keep_indices], f_csv)
        f_upd, f_flag = import_fields_csv(f_csv, fields)
        assert f_upd == fields
        assert f_flag == [fields[i].id for i in range(n) if i not in keep_set]

        m_csv = td_path / "m_partial.csv"
        export_matches_csv([matches[i] for i in keep_indices], m_csv)
        m_upd, m_flag = import_matches_csv(m_csv, matches)
        assert m_upd == matches
        assert m_flag == [matches[i].annotation_id for i in range(n) if i not in keep_set]

        # Legacy status migration on full MatchRecord CSV
        m_full = td_path / "m_full.csv"
        export_matches_csv(matches, m_full)
        with open(m_full, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            fieldnames = list(reader.fieldnames or [])
            rows = list(reader)
        rows[0]["status"] = legacy_status
        m_legacy = td_path / "m_legacy.csv"
        with open(m_legacy, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        migrated, _ = import_matches_csv(m_legacy, matches)
        expected = "re-pairing" if legacy_status == "rejected" else "approved"
        assert migrated[0].status == expected


@settings(max_examples=25, deadline=None)
@given(
    items=st.lists(
        st.tuples(_CSV_TEXT_ST, _CSV_TEXT_ST, _CSV_TEXT_ST),
        min_size=0,
        max_size=6,
    ),
)
def test_prop_session_json_roundtrip(items: list[tuple[str, str, str]]) -> None:
    """Commit 9f0a420: Session JSON persistence round-trips arbitrary UTF-8 records cleanly."""
    annots = [
        AnnotationRecord(
            id=f"ann-{i}",
            page=i + 1,
            content=a,
            domain="DM",
            category="sdtm_mapping",
            matched_rule="Rule 1",
            rect=[10.0, 20.0, 100.0, 40.0],
            anchor_text=b,
            form_name=c,
        )
        for i, (a, b, c) in enumerate(items)
    ]
    fields = [
        FieldRecord(
            id=f"fld-{i}",
            page=i + 1,
            label=a,
            form_name=b,
            visit=c,
            rect=[10.0, 20.0, 80.0, 35.0],
            field_type="text_field",
        )
        for i, (a, b, c) in enumerate(items)
    ]
    matches = [
        MatchRecord(
            annotation_id=f"ann-{i}",
            field_id=f"fld-{i}",
            match_type="exact",
            confidence=0.9,
            target_rect=[10.0, 20.0, 110.0, 40.0],
            target_page=i + 1,
            status="approved",
            user_notes=c,
        )
        for i, (_, _, c) in enumerate(items)
    ]
    arrows = [
        ArrowRecord(
            arrow_id=f"arr-{i}",
            source_page=i + 1,
            tail_vertex=(50.0, 70.0),
            head_vertex=(220.0, 70.0),
            head_source_rect=(220.0, 60.0, 300.0, 80.0),
            tail_annotation_id=f"ann-{i}",
            head_text=a,
            style=ArrowStyle(
                stroke_color=(0.0, 0.0, 0.0),
                width=1.0,
                dashes=[],
                tail_line_end=0,
                head_line_end=4,
            ),
        )
        for i, (a, _, _) in enumerate(items)
    ]
    arrow_matches = [
        ArrowMatch(
            arrow_id=f"arr-{i}",
            target_page=None,
            target_field_id=None,
            head_target_rect=None,
            head_match_method="unresolved",
            head_confidence=0.0,
            skip_reason=c or None,
        )
        for i, (_, _, c) in enumerate(items)
    ]
    with tempfile.TemporaryDirectory() as td:
        sess = Session(Path(td))
        sess.save_annotations(annots)
        sess.save_fields(fields)
        sess.save_matches(matches)
        sess.save_arrows(arrows)
        sess.save_arrow_matches(arrow_matches)
        assert sess.load_annotations() == annots
        assert sess.load_fields() == fields
        assert sess.load_matches() == matches
        assert sess.load_arrows() == arrows
        assert sess.load_arrow_matches() == arrow_matches

        sess.save_arrows([])
        sess.save_arrow_matches([])
        assert sess.load_arrows() == []
        assert sess.load_arrow_matches() == []


# ---------------------------------------------------------------------------
# 4. _deep_merge, _resolve_inheritance, _rgb_to_hex, _strip_stale_fields
#    Commits: 31880c7 / 30cf076 / 0691f53
# ---------------------------------------------------------------------------


_SMALL_VAL_ST = st.one_of(
    st.integers(min_value=-10, max_value=10),
    st.text(alphabet="abc", max_size=5),
    st.booleans(),
    st.lists(st.integers(min_value=0, max_value=5), max_size=3),
)


@settings(max_examples=80, deadline=None)
@given(
    base_list=st.lists(st.integers(min_value=0, max_value=20), max_size=4),
    extra_list=st.lists(st.integers(min_value=0, max_value=20), max_size=4),
    base_sub=st.dictionaries(st.text(alphabet="abc", min_size=1, max_size=3), _SMALL_VAL_ST, max_size=4),
    over_sub=st.dictionaries(st.text(alphabet="abc", min_size=1, max_size=3), _SMALL_VAL_ST, max_size=4),
    mode=st.sampled_from(["_append", "_replace"]),
)
def test_prop_deep_merge_non_mutating_and_directives(
    base_list: list[int],
    extra_list: list[int],
    base_sub: dict,
    over_sub: dict,
    mode: str,
) -> None:
    """Commits 31880c7 / 30cf076 / 0691f53: _deep_merge does not mutate inputs and handles _append/_replace."""
    base = {"items": list(base_list), "nested": copy.deepcopy(base_sub), "keep": 1}
    override = {"items": {mode: list(extra_list)}, "nested": copy.deepcopy(over_sub)}
    base_snap = copy.deepcopy(base)
    over_snap = copy.deepcopy(override)

    merged = _deep_merge(base, override)

    assert base == base_snap
    assert override == over_snap
    if mode == "_append":
        assert merged["items"] == base_list + extra_list
    else:
        assert merged["items"] == extra_list
    assert merged["keep"] == 1
    for k, v in over_sub.items():
        if not (isinstance(v, dict) and isinstance(base_sub.get(k), dict)):
            assert merged["nested"][k] == v


@settings(max_examples=20, deadline=None)
@given(cycle_len=st.integers(min_value=1, max_value=6))
def test_prop_resolve_inheritance_rejects_cycles_of_any_length(cycle_len: int) -> None:
    """Commits 31880c7 / 30cf076 / 0691f53: _resolve_inheritance raises ValueError for any cycle length >= 1."""
    import yaml

    with tempfile.TemporaryDirectory() as td:
        pdir = Path(td)
        names = [f"p_{i}" for i in range(cycle_len)]
        for i, name in enumerate(names):
            parent_name = names[(i + 1) % cycle_len]
            data = {
                "meta": {"name": name, "version": "1.0", "parent": parent_name},
                "domain_codes": ["DM"],
                "classification_rules": [
                    {"conditions": {"fallback": True}, "category": "sdtm_mapping"}
                ],
            }
            (pdir / f"{name}.yaml").write_text(yaml.dump(data), encoding="utf-8")

        root_raw = yaml.safe_load((pdir / f"{names[0]}.yaml").read_text(encoding="utf-8"))
        with pytest.raises(ValueError, match="Circular"):
            _resolve_inheritance(root_raw, pdir)


@settings(max_examples=80, deadline=None)
@given(r=_UNIT_FLOAT_ST, g=_UNIT_FLOAT_ST, b=_UNIT_FLOAT_ST)
def test_prop_rgb_to_hex_valid_format_and_rounding(r: float, g: float, b: float) -> None:
    """Commits 31880c7 / 30cf076 / 0691f53: _rgb_to_hex returns #rrggbb with proper rounding."""
    res = profile_editor._rgb_to_hex(r, g, b)
    assert re.fullmatch(r"#[0-9a-f]{6}", res) is not None
    expected = "#{:02x}{:02x}{:02x}".format(
        max(0, min(255, round(r * 255))),
        max(0, min(255, round(g * 255))),
        max(0, min(255, round(b * 255))),
    )
    assert res == expected


@settings(max_examples=50, deadline=None)
@given(
    patterns=st.lists(st.text(alphabet="abc", max_size=5), max_size=3),
    radius=st.floats(min_value=10.0, max_value=200.0, allow_nan=False, allow_infinity=False),
)
def test_prop_strip_stale_fields_in_place_idempotent(patterns: list[str], radius: float) -> None:
    """Commits 31880c7 / 30cf076 / 0691f53: _strip_stale_fields pops legacy keys in place, preserves sibling keys, and is idempotent."""
    raw = {
        "anchor_text_config": {
            "radius_px": radius,
            "exclude_patterns": list(patterns),
        },
        "meta": {"name": "custom"},
    }
    assert profile_editor._strip_stale_fields(raw) is None
    assert "exclude_patterns" not in raw["anchor_text_config"]
    assert raw["anchor_text_config"]["radius_px"] == radius
    assert raw["meta"] == {"name": "custom"}
    after_first = copy.deepcopy(raw)
    assert profile_editor._strip_stale_fields(raw) is None
    assert raw == after_first


# ---------------------------------------------------------------------------
# 5. UI helpers: _restore_filter_state, render_page_with_box, badges/labels
#    Commits: 2890dc9 / ce2ed20 / 44582e3 / 91ad86d
# ---------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(
    key=st.sampled_from(["p3_filter_type", "p3_filter_status", "custom_filter"]),
    available=st.lists(st.sampled_from(["exact", "fuzzy", "position_only", "unmatched", "manual", "approved", "pending", "re-pairing"]), unique=True, max_size=6),
    fallback=st.lists(st.sampled_from(["exact", "fuzzy", "stale_val"]), max_size=4),
    stored=st.one_of(
        st.none(),
        st.lists(st.sampled_from(["exact", "fuzzy", "stale_a", "stale_b"]), max_size=5),
    ),
)
def test_prop_restore_filter_state_subset_of_available(
    key: str,
    available: list[str],
    fallback: list[str],
    stored: list[str] | None,
) -> None:
    """Commits 2890dc9 / ce2ed20 / 44582e3 / 91ad86d: _restore_filter_state always returns subset of available."""
    initial_state = {} if stored is None else {key: list(stored)}
    with unittest.mock.patch.object(phase3_review.st, "session_state", initial_state):
        restored = phase3_review._restore_filter_state(key, available, fallback)
        assert set(restored) <= set(available)
        assert all(v in available for v in restored)
        assert initial_state[key] == restored


@settings(max_examples=20, deadline=None)
@given(
    corrupt_bytes=st.binary(min_size=0, max_size=256),
    bad_page=st.one_of(
        st.integers(min_value=-20, max_value=0),
        st.integers(min_value=2, max_value=50),
    ),
    missing_name=st.from_regex(r"missing_[a-z0-9]{3,8}\.pdf", fullmatch=True),
)
def test_prop_render_page_with_box_returns_none_on_missing_corrupt_or_oob(
    corrupt_bytes: bytes,
    bad_page: int,
    missing_name: str,
) -> None:
    """Commits 2890dc9 / ce2ed20 / 44582e3 / 91ad86d: render_page_with_box returns None without raising."""
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        assert components.render_page_with_box(td_path / missing_name, 1, [0.0, 0.0, 10.0, 10.0]) is None

        corrupt_path = td_path / "corrupt.pdf"
        corrupt_path.write_bytes(corrupt_bytes)
        # Note: skip if arbitrary bytes happen to start with %PDF- (exceedingly rare, but guard cleanly)
        if not corrupt_bytes.startswith(b"%PDF-"):
            assert components.render_page_with_box(corrupt_path, 1, [0.0, 0.0, 10.0, 10.0]) is None

        valid_path = td_path / "valid.pdf"
        doc = fitz.open()
        try:
            doc.new_page(width=400, height=400)
            doc.save(str(valid_path))
        finally:
            doc.close()
        assert components.render_page_with_box(valid_path, bad_page, [10.0, 10.0, 50.0, 50.0]) is None


@settings(max_examples=80, deadline=None)
@given(
    confidence=_UNIT_FLOAT_ST,
    badge_text=st.one_of(
        st.text(min_size=0, max_size=50),
        st.sampled_from(["<script>alert(1)</script>", "a & b <c> \"d\""]),
    ),
    label=st.text(min_size=0, max_size=50),
    form_name=st.text(min_size=0, max_size=50),
    page=st.integers(min_value=1, max_value=500),
    is_none=st.booleans(),
)
def test_prop_confidence_badge_and_field_display_label_safe(
    confidence: float,
    badge_text: str,
    label: str,
    form_name: str,
    page: int,
    is_none: bool,
) -> None:
    """Commits 2890dc9 / ce2ed20 / 44582e3 / 91ad86d: badges escape HTML and _field_display_label handles arbitrary inputs."""
    mock_st = unittest.mock.MagicMock()
    with unittest.mock.patch.object(components, "st", mock_st):
        components.render_confidence_badge(confidence)
        components.render_match_type_badge(badge_text)
        components.render_breakdown("By Type", [badge_text], {badge_text: 3})
        assert mock_st.markdown.call_count == 3
        badge_html = mock_st.markdown.call_args_list[1].args[0]
        breakdown_html = mock_st.markdown.call_args_list[2].args[0]
        assert badge_html == f'<span class="ui-badge">{html.escape(badge_text)}</span>'
        assert f'<span class="ui-badge">{html.escape(badge_text)}</span><strong>3</strong>' in breakdown_html
        if "<" in badge_text or ">" in badge_text:
            badge_inner = badge_html.removeprefix('<span class="ui-badge">').removesuffix("</span>")
            assert "<" not in badge_inner and ">" not in badge_inner
            span_start = breakdown_html.index('<span class="ui-badge">') + len('<span class="ui-badge">')
            span_end = breakdown_html.index("</span>", span_start)
            breakdown_inner = breakdown_html[span_start:span_end]
            assert "<" not in breakdown_inner and ">" not in breakdown_inner

    field = (
        None
        if is_none
        else FieldRecord(
            id="f1",
            page=page,
            label=label,
            form_name=form_name,
            rect=[0.0, 0.0, 10.0, 10.0],
            field_type="text_field",
        )
    )
    display = phase3_review._field_display_label(field)
    assert isinstance(display, str)
    if is_none:
        assert display == "—"
    else:
        assert label in display and form_name in display and f"p.{page}" in display
