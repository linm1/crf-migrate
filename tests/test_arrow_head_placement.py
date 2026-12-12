"""End-to-end + unit tests for the arrow-migration defect fixes.

Synthetic PDFs only (CI has no access to the real sample CRFs). The main
fixture mirrors the real-sample failure mode: radio options stacked vertically
with unequal label widths, each preceded by a "○" glyph on the same line, with
arrowheads dropped into blank space to the right of each short label, aligned
with the longest label's right edge.
"""
import re
from pathlib import Path

import fitz
import pytest

from src.extractor import extract_annotations, extract_arrows
from src.field_parser import extract_fields
from src.matcher import (
    _resolve_transformed_proximity,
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
from src.profile_loader import load_profile
from src.rule_engine import RuleEngine
from src.writer import _write_arrows, _write_single_arrow, write_annotations

PROFILES_DIR = Path(__file__).resolve().parent.parent / "profiles"
LABELS = ["Normal", "Abnormal, not CS", "Abnormal, CS", "No"]
ROW_Y = [300.0 + 16 * i for i in range(len(LABELS))]  # text baselines
LE_NONE, LE_OPEN_ARROW = 0, 4
_BLANK_HEAD = (170.0, 372.0)  # blank space below the last option, nothing on its row


def _profile():
    return load_profile(PROFILES_DIR / "cdisc_standard.yaml")


def _build_pdf(
    path: Path, *, annotate: bool, dashed_first: bool = False, head_dy: float = -4.0
) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((100, 280), "Overall assessment", fontsize=12, fontname="helv")
    for label, y in zip(LABELS, ROW_Y):
        page.insert_text((100, y), "○", fontsize=10, fontname="china-s")
        page.insert_text((115, y), label, fontsize=10, fontname="helv")
    if annotate:
        longest_right = max(
            fitz.Rect(r).x1 for label in LABELS for r in page.search_for(label)
        )
        head_x = longest_right + 3.0
        contents = ["AEOUT", "AEREL", "AESEV", "AESER", "AEACN"]
        for i, content in enumerate(contents):
            y = 296.0 + 16 * i
            box = page.add_freetext_annot(
                fitz.Rect(400, y, 470, y + 14), content, fontsize=9, fontname="helv"
            )
            box.set_info(subject="AE")
            box.update()
            head = (head_x, ROW_Y[i] + head_dy) if i < len(LABELS) else _BLANK_HEAD
            line = page.add_line_annot(fitz.Point(400, y + 7.0), fitz.Point(*head))
            line.set_colors(stroke=(1, 0, 0))
            dashes = [3, 2] if (dashed_first and i == 0) else []
            line.set_border(width=1.0, dashes=dashes)
            line.set_line_ends(LE_NONE, LE_OPEN_ARROW)
            line.update()
    doc.save(str(path))
    doc.close()
    return path


def _run_pipeline(tmp_path: Path, **build_kwargs):
    profile = _profile()
    engine = RuleEngine(profile)
    source = _build_pdf(tmp_path / "source.pdf", annotate=True, **build_kwargs)
    target = _build_pdf(tmp_path / "target.pdf", annotate=False)
    annotations = extract_annotations(source, profile, engine)
    fields = extract_fields(target, profile, engine)
    matches = match_annotations(annotations, fields, profile, {1: (595, 842)}, {1: (595, 842)})
    arrows, qc_issues = extract_arrows(source, annotations, profile)
    arrow_matches = resolve_arrows(
        arrows, matches, fields, target, profile, annotations=annotations
    )
    out = tmp_path / "out.pdf"
    qc = write_annotations(
        target, out, matches, annotations, profile, arrows=arrows, arrow_matches=arrow_matches
    )
    return annotations, arrows, arrow_matches, qc, out, qc_issues


def _label_rect(page: fitz.Page, label: str) -> fitz.Rect:
    # Exact span match (search_for("No") would also hit the "No" in "Normal").
    spans = [
        fitz.Rect(sp["bbox"])
        for blk in page.get_text("dict")["blocks"] if blk["type"] == 0
        for ln in blk["lines"] for sp in ln["spans"] if sp["text"].strip() == label
    ]
    return spans[0]


def _rect_dist(pt, rect: fitz.Rect) -> float:
    dx = max(rect.x0 - pt[0], 0.0, pt[0] - rect.x1)
    dy = max(rect.y0 - pt[1], 0.0, pt[1] - rect.y1)
    return (dx * dx + dy * dy) ** 0.5


def _head_point(line: fitz.Annot) -> tuple[float, float]:
    verts = line.vertices
    return (float(verts[1][0]), float(verts[1][1]))


# Head y relative to the text baseline: span top, center, baseline, and the
# bottom edge where the +/-4pt row bands of adjacent options overlap.
@pytest.fixture(params=[-10.0, -4.0, 0.0, 2.9], ids=["top", "center", "baseline", "bottom"])
def pipeline(tmp_path, request):
    return _run_pipeline(tmp_path, dashed_first=True, head_dy=request.param)


class TestStackedOptionPlacement:
    def test_head_text_is_the_row_label_not_the_neighbour(self, pipeline):
        annotations, arrows, *_ = pipeline
        by_parent = {a.tail_annotation_id: a for a in arrows}
        order = {a.content: a.id for a in annotations}
        texts = [by_parent[order[c]].head_text for c in ["AEOUT", "AEREL", "AESEV", "AESER"]]
        assert texts == LABELS

    def test_output_line_heads_land_on_intended_label(self, pipeline):
        *_, qc, out, _ = pipeline
        assert qc["arrows_written"] == 4, qc["arrow_skipped_ids"]
        doc = fitz.open(str(out))
        try:
            page = doc[0]
            lines = [a for a in page.annots() if a.type[0] == 3]
            assert len(lines) == 4
            rects = {label: _label_rect(page, label) for label in LABELS}
            # Line order follows arrow order == option order (top to bottom).
            lines.sort(key=lambda a: _head_point(a)[1])
            for line, label in zip(lines, LABELS):
                head = _head_point(line)
                assert _rect_dist(head, rects[label]) <= 1.0, (label, head, rects[label])
                for other, rect in rects.items():
                    if other != label:
                        assert _rect_dist(head, rect) > _rect_dist(head, rects[label])
                assert tuple(line.line_ends) == (LE_NONE, LE_OPEN_ARROW)
        finally:
            doc.close()

    def test_dashed_arrow_appearance_stream_has_dash_operator(self, pipeline):
        *_, out, _ = pipeline
        doc = fitz.open(str(out))
        try:
            dashed = [a for a in doc[0].annots() if a.type[0] == 3 and a.border.get("dashes")]
            assert len(dashed) == 1
            ap = doc.xref_stream(int(doc.xref_get_key(dashed[0].xref, "AP/N")[1].split()[0]))
            assert re.search(rb"\[\s*\d[^\]]*\]\s*\d+(\.\d+)?\s+d\b", ap), ap
        finally:
            doc.close()

    def test_arrow_into_blank_space_is_unresolved_and_flagged(self, pipeline):
        annotations, arrows, arrow_matches, qc, _, qc_issues = pipeline
        aeacn = next(a.id for a in annotations if a.content == "AEACN")
        arrow = next(a for a in arrows if a.tail_annotation_id == aeacn)
        assert arrow.head_text == ""
        assert arrow.head_source_rect is None
        match = next(m for m in arrow_matches if m.arrow_id == arrow.arrow_id)
        assert match.head_match_method == "unresolved"
        assert any(s["arrow_id"] == arrow.arrow_id for s in qc["arrow_skipped_ids"])
        assert any("no text" in issue.lower() for issue in qc_issues)


class TestGrayscaleStroke:
    @pytest.mark.parametrize(
        "stroke, expected",
        [
            ((0.5,), (0.5, 0.5, 0.5)),
            ((1.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
            ((0.0, 0.0, 0.0, 1.0), (0.0, 0.0, 0.0)),
            ((0.0, 0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            ((), (0.0, 0.0, 0.0)),
            (None, (0.0, 0.0, 0.0)),
        ],
    )
    def test_stroke_to_rgb(self, stroke, expected):
        from src.extractor import _stroke_to_rgb

        assert _stroke_to_rgb(stroke) == pytest.approx(expected)

    def test_extract_arrows_survives_gray_stroke_line(self, tmp_path):
        profile = _profile()
        source = _build_pdf(tmp_path / "s.pdf", annotate=True)
        doc = fitz.open(str(source))
        for annot in doc[0].annots():
            if annot.type[0] == 3:
                doc.xref_set_key(annot.xref, "C", "[0.5]")
        gray = tmp_path / "gray.pdf"
        doc.save(str(gray))
        doc.close()
        annotations = extract_annotations(gray, profile, RuleEngine(profile))
        arrows, _ = extract_arrows(gray, annotations, profile)
        assert arrows
        assert all(a.style.stroke_color == pytest.approx((0.5, 0.5, 0.5)) for a in arrows)


# ---------------------------------------------------------------------------
# Defect 3: Pass C margin guard
# ---------------------------------------------------------------------------

def _annot(rect):
    return AnnotationRecord(
        id="a1", page=1, content="X", domain="AE", category="sdtm_mapping",
        matched_rule="t", rect=list(rect), style=StyleInfo(),
    )


def _arrow(head, text):
    return ArrowRecord(
        arrow_id="arr", source_page=1, tail_vertex=(100.0, 110.0), head_vertex=head,
        head_source_rect=None, tail_annotation_id="a1", head_text=text,
        style=ArrowStyle(stroke_color=(0, 0, 0), width=1.0, dashes=[],
                         tail_line_end=0, head_line_end=4, opacity=1.0),
    )


def _field(rect, label):
    return FieldRecord(
        id="f1", page=1, label=label, form_name="F", visit="", rect=list(rect),
        field_type="checkbox",
    )


def _match(rect):
    return MatchRecord(
        annotation_id="a1", field_id="f1", match_type="exact", confidence=1.0,
        target_rect=list(rect), target_page=1,
    )


class TestPassCMarginGuard:
    PARENT = (100.0, 100.0, 200.0, 120.0)

    def test_field_and_its_own_overlapping_block_do_not_collide(self):
        field = _field((280, 100, 310, 120), "Normal")
        blocks = [(281.0, 101.0, 311.0, 121.0, "Normal")]
        got = _resolve_transformed_proximity(
            _arrow((300.0, 110.0), "Normal"), _match(self.PARENT), _annot(self.PARENT),
            [field], blocks,
        )
        assert got is not None and got.head_match_method == "transformed_proximity"

    def test_text_incompatible_neighbour_does_not_block_compatible_winner(self):
        blocks = [
            (296.0, 106.0, 304.0, 114.0, "Visit date"),  # nearer, incompatible
            (300.0, 140.0, 340.0, 150.0, "Normal"),      # farther, compatible
        ]
        got = _resolve_transformed_proximity(
            _arrow((300.0, 110.0), "Normal"), _match(self.PARENT), _annot(self.PARENT),
            [], blocks,
        )
        assert got is not None and got.head_target_rect == (300.0, 140.0, 340.0, 150.0)

    def test_two_distinct_compatible_candidates_still_defer(self):
        blocks = [
            (300.0, 106.0, 330.0, 114.0, "Normal"),
            (300.0, 115.0, 330.0, 123.0, "Normal"),
        ]
        got = _resolve_transformed_proximity(
            _arrow((300.0, 110.0), "Normal"), _match(self.PARENT), _annot(self.PARENT),
            [], blocks,
        )
        assert got is None


    def test_nearer_reworded_label_defers_instead_of_jumping_columns(self):
        # Target reworded the option at the mapped point; another column keeps
        # the exact source text. Ambiguous -> defer to B (flagged), not C.
        blocks = [
            (296.0, 106.0, 330.0, 114.0, "Abnormal CS"),    # nearer, near-identical
            (330.0, 100.0, 370.0, 108.0, "Abnormal, CS"),   # farther, exact text
        ]
        got = _resolve_transformed_proximity(
            _arrow((300.0, 110.0), "Abnormal, CS"), _match(self.PARENT), _annot(self.PARENT),
            [], blocks,
        )
        assert got is None


    def test_nearer_edited_short_label_defers_even_when_text_gap_is_large(self):
        blocks = [
            (296.0, 106.0, 310.0, 114.0, "No."),          # nearer, scores ~80
            (330.0, 100.0, 345.0, 108.0, "No"),           # farther, exact
        ]
        got = _resolve_transformed_proximity(
            _arrow((300.0, 110.0), "No"), _match(self.PARENT), _annot(self.PARENT),
            [], blocks,
        )
        assert got is None

    def test_after_pass_a_tie_c_rejects_weaker_labels(self):
        blocks = [(296.0, 106.0, 320.0, 114.0, "None")]   # ~67 vs "No"
        args = (_arrow((300.0, 110.0), "No"), _match(self.PARENT), _annot(self.PARENT), [], blocks)
        assert _resolve_transformed_proximity(*args) is not None   # default floor 60
        assert _resolve_transformed_proximity(*args, min_sim=99.0) is None

class TestPassATie:
    def test_duplicate_labels_in_search_area_are_not_picked_by_text_order(self):
        from src.matcher import _best_fuzzy_block
        blocks = [(10.0, 10.0, 30.0, 20.0, "Yes"), (10.0, 40.0, 30.0, 50.0, "Yes")]
        assert _best_fuzzy_block("Yes", blocks, 85.0) is None
        assert _best_fuzzy_block("Yes", blocks[:1], 85.0) == (100.0, (10.0, 10.0, 30.0, 20.0))


class TestHeadRowRadius:
    def test_far_same_row_text_does_not_hide_a_valid_label_within_radius(self):
        from src.extractor import _nearest_text_block_to_point
        blocks = [
            {"rect": (300.0, 100.0, 320.0, 112.0), "text": "Far"},     # on the row, 200pt away
            {"rect": (60.0, 97.0, 80.0, 108.0), "text": "Normal"},     # 1pt gap, 20pt away
        ]
        text, rect = _nearest_text_block_to_point((100.0, 109.0), blocks, 80.0)
        assert text == "Normal"


# ---------------------------------------------------------------------------
# Defect 4: other_endpoint must be target-space
# ---------------------------------------------------------------------------

class TestTargetSpaceOtherEndpoint:
    def test_tail_and_head_orient_toward_target_space_points(self, tmp_path):
        doc = fitz.open()
        doc.new_page()
        profile = _profile()
        # Source geometry (raw coordinates) deliberately unrelated to target.
        annot = _annot((400.0, 100.0, 500.0, 120.0))
        placed = {"a1": [100.0, 500.0, 140.0, 520.0]}  # size differs -> edge-midpoint branch
        arrow = ArrowRecord(
            arrow_id="arr", source_page=1, tail_vertex=(400.0, 110.0),
            head_vertex=(50.0, 110.0), head_source_rect=None, tail_annotation_id="a1",
            head_text="Normal",
            style=ArrowStyle(stroke_color=(0, 0, 0), width=1.0, dashes=[],
                             tail_line_end=0, head_line_end=4, opacity=1.0),
        )
        head_rect = (300.0, 500.0, 340.0, 520.0)  # directly right of the placed tail box
        match = ArrowMatch(
            arrow_id="arr", target_page=1, target_field_id="f1",
            head_target_rect=head_rect, head_match_method="fuzzy_in_field",
            head_confidence=1.0,
        )
        ok, reason = _write_single_arrow(doc, arrow, match, {"a1": annot}, placed, profile)
        assert ok, reason
        page = doc[0]
        tail, head = page.first_annot.vertices
        assert tail[0] == pytest.approx(141.0)   # right edge of tail box (+1 outward)
        assert head[0] == pytest.approx(299.0)   # left edge of head rect (-1 outward)


# ---------------------------------------------------------------------------
# Defect 7: review-recommended ids only list written arrows
# ---------------------------------------------------------------------------

class TestReviewRecommendedOnlyWritten:
    def test_unwritten_fuzzy_on_page_arrow_not_listed(self):
        doc = fitz.open()
        doc.new_page()
        arrow = _arrow((300.0, 110.0), "Normal")
        match = ArrowMatch(
            arrow_id="arr", target_page=1, target_field_id="f1",
            head_target_rect=(300.0, 100.0, 340.0, 112.0),
            head_match_method="fuzzy_on_page", head_confidence=0.9,
        )
        # Parent was never written (placed_rects empty) -> arrow is skipped.
        qc = _write_arrows(doc, [arrow], [match], {"a1": _annot((0, 0, 10, 10))}, {}, _profile())
        assert qc["arrows_written"] == 0
        assert qc["arrow_review_recommended_ids"] == []
