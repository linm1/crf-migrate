"""Stage 3A speedups: each shortcut must give the same answer as the plain path."""
import random
from pathlib import Path

import fitz
import numpy as np
import pytest

import src.matcher as matcher
from src.extractor import extract_annotations, extract_arrows, extract_source_pdf
from src.field_parser import extract_fields
from src.models import AnnotationRecord, ArrowRecord, ArrowStyle, FieldRecord, MatchRecord, StyleInfo
from src.pdf_utils import get_text_blocks, make_clean_page, open_clean_copy, strip_annotations
from src.profile_loader import load_profile
from src.rule_engine import RuleEngine
from src.writer import write_annotations

PROFILES = Path(__file__).resolve().parent.parent / "profiles"


@pytest.fixture(scope="module")
def profile():
    return load_profile(PROFILES / "cdisc_standard.yaml", PROFILES)


def _annot(i, anchor="", visit="", category="sdtm_mapping", font="Arial", rect=None):
    return AnnotationRecord(
        id=f"a{i}", page=1, content=f"VAR{i}", domain="DM", category=category, matched_rule="t",
        rect=rect or [200, 100, 300, 115], anchor_text=anchor, visit=visit,
        style=StyleInfo(font=font, font_size=10),
    )


def _field(i, label, visit="", page=1, x0=50.0):
    return FieldRecord(
        id=f"f{i}", page=page, label=label, form_name="F", visit=visit,
        rect=[x0, 100.0, x0 + 80.0, 112.0], field_type="text_field",
        page_width=595, page_height=842,
    )


# --- matcher -----------------------------------------------------------------

_LABELS = ["Date of Birth", "date of birth", "Birth Date", "Systolic BP", "BP systolic",
           "Adverse Event", "Adverse Events", "Yes", "Yes, specify", "Weight (kg)", ""]
_VISITS = ["", "Screening", "screening", "Screening 2", "Week 4"]


@pytest.mark.parametrize("use_cdist", [True, False])
@pytest.mark.parametrize("boost, threshold", [
    (0.0, 80.0), (5.0, 80.0), (-5.0, 60.0), (5.0, 0.85 * 100), (90.0, 80.0), (0.0, 0.0), (0.0, 100.0),
])
def test_vectorized_assign_matches_pairwise_scoring(monkeypatch, use_cdist, boost, threshold):
    if not use_cdist:
        monkeypatch.setattr(matcher, "_rf_process", None)
    rng = random.Random(7)
    for _ in range(40):
        annots = [_annot(i, rng.choice(_LABELS), rng.choice(_VISITS)) for i in range(rng.randint(1, 9))]
        fields = [_field(j, rng.choice(_LABELS), rng.choice(_VISITS)) for j in range(rng.randint(1, 9))]
        expected = matcher._bipartite_assign(
            annots, fields, lambda a, f: matcher.compute_fuzzy_score(a, f, boost), threshold
        )
        assert matcher._bipartite_fuzzy_assign(annots, fields, boost, threshold) == expected


def test_vectorized_assign_prunes_before_expanding_full_matrix(monkeypatch):
    no_hit_annots = [_annot(i, f"Alpha {i}") for i in range(5)]
    no_hit_fields = [_field(j, f"Zebra {j}") for j in range(6)]

    def _fail_solve(*_args, **_kwargs):
        raise AssertionError("_solve_scored should not run when no pair can reach threshold")

    monkeypatch.setattr(matcher, "_solve_scored", _fail_solve)
    assert matcher._bipartite_fuzzy_assign(no_hit_annots, no_hit_fields, 5.0, 80.0) == []

    monkeypatch.undo()
    annots = [_annot(0, "Unrelated One"), _annot(1, "Systolic BP"), _annot(2, "Unrelated Two"),
              _annot(3, "Date of Birth"), _annot(4, "Unrelated Three")]
    fields = [_field(0, "Other A"), _field(1, "Date of Birth"), _field(2, "Other B"),
              _field(3, "Other C"), _field(4, "Systolic BP"), _field(5, "Other D")]
    shapes = []
    real_solve = matcher._solve_scored

    def _spy_solve(mat, thresh):
        shapes.append(mat.shape)
        return real_solve(mat, thresh)

    monkeypatch.setattr(matcher, "_solve_scored", _spy_solve)
    got = matcher._bipartite_fuzzy_assign(annots, fields, 5.0, 80.0)
    monkeypatch.undo()
    expected = matcher._bipartite_assign(
        annots, fields, lambda a, f: matcher.compute_fuzzy_score(a, f, 5.0), 80.0
    )
    assert shapes == [(2, 2)]
    assert got == expected


def test_assignment_reports_original_indices_after_dropping_empty_rows_and_columns():
    matrix = np.zeros((4, 5))
    matrix[1, 4] = 90.0
    matrix[3, 2] = 95.0
    assert matcher._exact_max_weight_assignment(matrix, 50.0) == [(1, 4, 90.0), (3, 2, 95.0)]


def test_peer_index_fallback_skips_the_matched_field_even_when_it_is_leftmost():
    fields = [_field(1, "Yes", x0=10), _field(2, "yes ", x0=40), _field(3, "Yes", x0=30),
              _field(4, "Yes", x0=5, page=2)]
    index = matcher._build_peer_index(fields)
    for matched in fields:
        args = ([700.0, 100.0, 760.0, 112.0], matched, fields)
        assert (matcher._apply_placement_guard(*args, _peer_index=index)
                == matcher._apply_placement_guard(*args))


def test_resolve_arrows_reads_only_pages_an_arrow_can_land_on(tmp_path, monkeypatch, profile):
    target = tmp_path / "target.pdf"
    doc = fitz.open()
    for i in range(5):
        doc.new_page().insert_text((50, 110), f"Label{i}")
    doc.save(str(target))
    doc.close()

    def arrow(i, tail, text="Label2"):
        return ArrowRecord(arrow_id=f"r{i}", source_page=1, tail_vertex=(0, 0), head_vertex=(1, 1),
                           tail_annotation_id=tail, head_text=text,
                           style=ArrowStyle(stroke_color=(0, 0, 0), width=1.0, dashes=[],
                                            tail_line_end=0, head_line_end=4))

    def match(annot_id, page, field_id="f1"):
        return MatchRecord(annotation_id=annot_id, field_id=field_id, match_type="exact",
                           confidence=1.0, target_rect=[50, 100, 150, 115], target_page=page)

    matches = [match("a3", 3), match("a4", 4), match("a9", 9), match("nofield", 2, field_id=None),
               match("dup", 5), match("dup", 5)]
    arrows = [arrow(1, "a3"), arrow(2, "a4", text="  "), arrow(3, "a9"), arrow(4, "nofield"),
              arrow(5, "dup"), arrow(6, None)]
    read_pages = []
    real = matcher.get_text_blocks
    monkeypatch.setattr(matcher, "get_text_blocks",
                        lambda page: read_pages.append(page.number + 1) or real(page))

    results = matcher.resolve_arrows(arrows, matches, [], target, profile)

    assert read_pages == [3]
    assert [r.head_match_method for r in results] == ["fuzzy_in_field"] + ["unresolved"] * 5


# --- extraction --------------------------------------------------------------

def _study_pdf(path: Path) -> None:
    """Three CRF pages: annotations + arrow, nothing at all, hidden layer + annotation."""
    doc = fitz.open()
    hidden = doc.add_ocg("draft", on=False)
    for n in range(3):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 50), "DEMOGRAPHICS", fontsize=18)
        page.insert_text((50, 110), "Date of Birth", fontsize=10)
        page.insert_text((180, 110), "________", fontsize=10)
        if n == 2:
            page.insert_text((50, 160), "HIDDEN DRAFT LABEL", fontsize=10, oc=hidden)
        if n == 1:
            continue
        annot = page.add_freetext_annot(fitz.Rect(300, 98, 450, 114), f"BRTHDTC{n}", fontsize=10)
        annot.set_info(content=f"BRTHDTC{n}", subject="DM")
        annot.update()
        line = page.add_line_annot(fitz.Point(300, 106), fitz.Point(140, 106))
        line.set_line_ends(fitz.PDF_ANNOT_LE_NONE, fitz.PDF_ANNOT_LE_OPEN_ARROW)
        line.update()
    doc.save(str(path))
    doc.close()


def _without_ids(records, annots=()):
    anchor = {a.id: (a.page, a.content) for a in annots}
    rows = []
    for r in records:
        row = r.model_dump(exclude={"id"})
        if row.get("tail_annotation_id"):
            row["tail_annotation_id"] = anchor[row["tail_annotation_id"]]
        rows.append(row)
    return rows


def test_single_pass_extraction_equals_the_three_separate_calls(tmp_path, monkeypatch, profile):
    pdf = tmp_path / "source.pdf"
    _study_pdf(pdf)
    engine = RuleEngine(profile)
    annots = extract_annotations(pdf, profile, engine)
    fields = extract_fields(pdf, profile, engine)
    arrows, qc = extract_arrows(pdf, annots, profile)
    assert annots and fields and arrows, "fixture must exercise all three extractors"

    opened_docs = []
    real_open = fitz.open
    real_annots = fitz.Page.annots
    primary_annot_pages = []

    def _spy_open(*a, **k):
        doc = real_open(*a, **k)
        opened_docs.append(doc)
        return doc

    def _spy_annots(page, *a, **k):
        if opened_docs and page.parent is opened_docs[0]:
            primary_annot_pages.append(page.number)
        return real_annots(page, *a, **k)

    monkeypatch.setattr(fitz, "open", _spy_open)
    monkeypatch.setattr(fitz.Page, "annots", _spy_annots)
    s_annots, s_fields, s_arrows, s_qc = extract_source_pdf(pdf, profile, engine)

    assert len(opened_docs) == 2  # the PDF itself plus one throwaway clean copy
    assert primary_annot_pages == [0, 1, 2]  # single pass: each page's annotations scanned once
    assert _without_ids(s_annots) == _without_ids(annots)
    assert _without_ids(s_fields) == _without_ids(fields)
    assert _without_ids(s_arrows, s_annots) == _without_ids(arrows, annots)
    assert s_qc == qc


def test_clean_copy_text_equals_make_clean_page_text(tmp_path):
    pdf = tmp_path / "source.pdf"
    _study_pdf(pdf)
    doc = fitz.open(str(pdf))
    clean_doc = open_clean_copy(pdf)
    for i in range(doc.page_count):
        temp_doc, copied = make_clean_page(doc[i])
        page = clean_doc[i]
        strip_annotations(page)
        assert get_text_blocks(page) == get_text_blocks(copied)
        temp_doc.close()
    assert len(list(doc[0].annots())) == 2  # original untouched
    clean_doc.close()
    doc.close()


# --- writer ------------------------------------------------------------------

def test_font_is_registered_once_per_page_and_font(tmp_path, monkeypatch, profile):
    target = tmp_path / "target.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.new_page()
    doc.save(str(target))
    doc.close()

    annots = [_annot(i, category="domain_label", font="Arial,Bold") for i in range(4)]  # all Helvetica-Bold
    matches = [MatchRecord(annotation_id=a.id, field_id=None, match_type="exact", confidence=1.0,
                           target_rect=[50, 50 + 40 * i, 250, 70 + 40 * i],
                           target_page=1 if i < 3 else 2, status="approved")
               for i, a in enumerate(annots)]
    calls = []
    real = fitz.Page.insert_font
    monkeypatch.setattr(fitz.Page, "insert_font",
                        lambda page, *a, **k: calls.append((page.number, k.get("fontname"))) or real(page, *a, **k))

    out = tmp_path / "out.pdf"
    write_annotations(target, out, matches, annots, profile)

    assert [c for c in calls if c[1] == "Helvetica-Bold"] == [(0, "Helvetica-Bold"), (1, "Helvetica-Bold")]
    with fitz.open(str(out)) as written:
        for page in written:
            for annot in page.annots():
                ap = int(written.xref_get_key(annot.xref, "AP/N")[1].split()[0])
                kind, ref = written.xref_get_key(ap, "Resources/Font/Helvetica-Bold")
                assert kind == "xref"
                assert written.xref_get_key(int(ref.split()[0]), "BaseFont")[1] == "/Helvetica-Bold"
