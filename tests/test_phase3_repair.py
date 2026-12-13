# tests/test_phase3_repair.py
"""Tests for Phase 3 inline re-pair helpers."""
import pytest
from src.matcher import compute_target_rect
from src.models import AnnotationRecord, FieldRecord


def _make_annot(**kwargs) -> AnnotationRecord:
    defaults = dict(
        id="a1", page=1, content="AETERM", domain="AE", category="sdtm_mapping",
        matched_rule="r1", rect=[100.0, 200.0, 200.0, 220.0],
        anchor_text="Adverse Event Term", anchor_rect=[50.0, 200.0, 150.0, 215.0],
        form_name="Adverse Events", visit="",
    )
    defaults.update(kwargs)
    return AnnotationRecord(**defaults)


def _make_field(**kwargs) -> FieldRecord:
    defaults = dict(
        id="f1", page=1, label="Adverse Event Term",
        form_name="Adverse Events", visit="", rect=[60.0, 300.0, 200.0, 315.0],
        field_type="text_field", page_width=595.0, page_height=842.0,
    )
    defaults.update(kwargs)
    return FieldRecord(**defaults)


def test_compute_target_rect_with_anchor():
    """Offset from anchor is replicated onto target field rect."""
    annot = _make_annot()
    field = _make_field()
    result = compute_target_rect(annot, field, [field])
    # dx = 100 - 50 = 50, dy = 200 - 200 = 0, w = 100, h = 20
    # x0 = 60 + 50 = 110, y0 = 300 + 0 = 300
    assert result[0] == pytest.approx(110.0)
    assert result[1] == pytest.approx(300.0)
    assert result[2] == pytest.approx(210.0)
    assert result[3] == pytest.approx(320.0)


def test_compute_target_rect_no_anchor():
    """Falls back to field.rect when annotation has no anchor_rect."""
    annot = _make_annot(anchor_rect=None)
    field = _make_field()
    result = compute_target_rect(annot, field, [field])
    assert result == pytest.approx([60.0, 300.0, 200.0, 315.0])


def test_compute_target_rect_clamped():
    """Out-of-bounds result is shifted onto the page with its size kept."""
    # dx = 550 - 50 = 500, x0 = 60 + 500 = 560, x1 = 660 → shifted left so x1 = 595
    annot = _make_annot(rect=[550.0, 200.0, 650.0, 220.0],
                        anchor_rect=[50.0, 200.0, 150.0, 215.0])
    field = _make_field()
    result = compute_target_rect(annot, field, [field])
    assert result[0] == pytest.approx(495.0)   # x0 shifted left
    assert result[1] == pytest.approx(300.0)   # y0 unchanged
    assert result[2] == pytest.approx(595.0)   # x1 at page_width
    assert result[3] == pytest.approx(320.0)   # y1 unchanged
    assert result[2] >= result[0]              # geometrically valid


def test_compute_target_rect_peer_fallback():
    """When OOB and a same-label peer exists, peer rect is used instead of clamping."""
    # Put the annotation so far right that offset pushes rect out of bounds
    annot = _make_annot(rect=[580.0, 200.0, 680.0, 220.0],
                        anchor_rect=[50.0, 200.0, 150.0, 215.0])
    field = _make_field(id="f1", rect=[60.0, 300.0, 200.0, 315.0])
    # Peer: same page, same label, clearly in bounds
    peer = _make_field(id="f2", rect=[10.0, 400.0, 150.0, 415.0])
    result = compute_target_rect(annot, field, [field, peer])
    # dx = 580 - 50 = 530, x0 = 60 + 530 = 590 → OOB (> page_width 595 after x1=690)
    # peer fallback: leftmost peer (f2 has x0=10 < f1 x0=60 but f1 is the matched field)
    # _apply_placement_guard finds peers with same label on same page (f2), uses leftmost
    # Origin comes from the peer; the source annotation's 100x20 is kept.
    assert result == pytest.approx([10.0, 400.0, 110.0, 420.0])


from ui.phase3_review import _compute_predicted_confidence


def test_predicted_confidence_exact_label():
    """Identical anchor_text and field label → score 1.0."""
    annot = _make_annot(anchor_text="Adverse Event Term", visit="Week 1")
    field = _make_field(label="Adverse Event Term", visit="Week 1")
    score = _compute_predicted_confidence(annot, field, visit_boost=5.0)
    assert score == pytest.approx(1.0)


def test_predicted_confidence_ignores_label_case():
    """UI preview lowercases like the matcher, so case drift alone is still 1.0."""
    annot = _make_annot(anchor_text="Date of Birth")
    field = _make_field(label="DATE OF BIRTH")
    assert _compute_predicted_confidence(annot, field, visit_boost=5.0) == pytest.approx(1.0)


def test_predicted_confidence_no_visit_boost():
    """Visit mismatch → no boost, but raw=100 still gives 1.0."""
    annot = _make_annot(anchor_text="Adverse Event Term", visit="Week 1")
    field = _make_field(label="Adverse Event Term", visit="Week 2")
    score = _compute_predicted_confidence(annot, field, visit_boost=5.0)
    assert score == pytest.approx(1.0)


def test_predicted_confidence_partial_match():
    """Partial label match returns score < 1.0."""
    annot = _make_annot(anchor_text="Systolic BP", visit="")
    field = _make_field(label="Systolic Blood Pressure", visit="")
    score = _compute_predicted_confidence(annot, field, visit_boost=5.0)
    assert 0.5 < score < 1.0


def test_predicted_confidence_capped_at_1():
    """Score + large visit_boost is capped at 1.0."""
    annot = _make_annot(anchor_text="Systolic BP", visit="Week 1")
    field = _make_field(label="Systolic BP", visit="Week 1")
    score = _compute_predicted_confidence(annot, field, visit_boost=50.0)
    assert score == pytest.approx(1.0)


from ui.phase3_review import _field_display_label


def test_field_display_label_with_field():
    field = FieldRecord(
        id="f1", page=3, label="Systolic BP",
        form_name="Vital Signs", visit="", rect=[0, 0, 1, 1],
        field_type="text_field", page_width=595.0, page_height=842.0,
    )
    assert _field_display_label(field) == "Systolic BP  ·  Vital Signs  ·  p.3"


def test_field_display_label_none():
    assert _field_display_label(None) == "—"


def test_field_type_badge_colors():
    """Each field_type maps to the Phase 2 color system."""
    from ui.phase3_review import _FIELD_TYPE_BADGE
    assert _FIELD_TYPE_BADGE["text_field"]     == ("TF", "#EEF2FF", "#C7D2FE", "#4F46E5")
    assert _FIELD_TYPE_BADGE["checkbox"]       == ("CB", "#FEF9C3", "#FDE047", "#A16207")
    assert _FIELD_TYPE_BADGE["date_field"]     == ("DF", "#F0FDF4", "#BBF7D0", "#16A34A")
    assert _FIELD_TYPE_BADGE["table_row"]      == ("TR", "#F4EFEA", "#D4CEC8", "#6B7280")
    assert _FIELD_TYPE_BADGE["section_header"] == ("SH", "#F4EFEA", "#D4CEC8", "#383838")


# ---------------------------------------------------------------------------
# Integration: confirm sequence — apply_manual_match + confidence layering
# ---------------------------------------------------------------------------

from src.matcher import apply_manual_match
from src.models import MatchRecord


def _make_match(**kwargs) -> MatchRecord:
    defaults = dict(
        annotation_id="a1", field_id="f_old", match_type="fuzzy",
        confidence=0.65, status="pending",
        target_rect=[60.0, 200.0, 160.0, 215.0],
        placement_adjusted=False,
    )
    defaults.update(kwargs)
    return MatchRecord(**defaults)


def test_confirm_sequence_sets_manual_and_confidence():
    """After apply_manual_match + confidence layer, record has correct type/status/field/confidence."""
    annot = _make_annot(anchor_text="Adverse Event Term", visit="Week 1")
    old_field = _make_field(id="f_old")
    new_field = _make_field(id="f_new", label="Adverse Event Term", visit="Week 1",
                            rect=[10.0, 400.0, 150.0, 415.0])
    match = _make_match()
    all_fields = [old_field, new_field]

    new_rect = compute_target_rect(annot, new_field, all_fields)
    new_list = apply_manual_match([match], annot.id, new_field.id, new_rect, new_field.page)

    assert len(new_list) == 1
    result = new_list[0]
    assert result.field_id == "f_new"
    assert result.match_type == "manual"
    assert result.status == "approved"
    assert result.target_rect == pytest.approx(new_rect)

    # Confidence layering (simulates the model_copy step in _render_repair_panel)
    from ui.phase3_review import _compute_predicted_confidence
    predicted = _compute_predicted_confidence(annot, new_field, visit_boost=5.0)
    final = result.model_copy(update={"confidence": predicted})
    assert final.confidence == pytest.approx(predicted)
    assert final.confidence == pytest.approx(1.0)  # exact label match + same visit


def test_confirm_repair_matches_the_step_by_step_result():
    from ui.phase3_review import _compute_predicted_confidence, _confirm_repair

    annot = _make_annot(anchor_text="Adverse Event Term", visit="Week 1")
    chosen = _make_field(id="f_new", label="AE Term", visit="Week 1", page=2,
                         rect=[10.0, 400.0, 150.0, 415.0])
    fields = [_make_field(id="f_old"), chosen]
    matches = [_make_match(), _make_match(annotation_id="a2")]

    expected = apply_manual_match(
        matches, annot.id, chosen.id, compute_target_rect(annot, chosen, fields), chosen.page,
    )
    expected[0] = expected[0].model_copy(
        update={"confidence": _compute_predicted_confidence(annot, chosen, 5.0)}
    )

    assert _confirm_repair(matches, annot, chosen, fields, 5.0) == expected
    assert matches[0].field_id == "f_old"  # input list untouched


def test_confirm_repair_sets_placement_adjusted_on_clamp_and_peer_fallback():
    from ui.phase3_review import _confirm_repair

    annot = _make_annot(
        anchor_text="Edge",
        rect=[100.0, 200.0, 200.0, 220.0],
        anchor_rect=[50.0, 200.0, 150.0, 215.0],
    )
    chosen = _make_field(
        id="f_edge",
        label="Edge",
        page=1,
        rect=[520.0, 300.0, 580.0, 315.0],
        page_width=595.0,
        page_height=842.0,
    )
    clamped = _confirm_repair([_make_match()], annot, chosen, [chosen], 5.0)
    assert clamped[0].target_rect == pytest.approx([495.0, 300.0, 595.0, 320.0])
    assert clamped[0].placement_adjusted is True

    peer = _make_field(
        id="f_peer",
        label="Edge",
        page=1,
        rect=[40.0, 300.0, 120.0, 315.0],
        page_width=595.0,
        page_height=842.0,
    )
    peered = _confirm_repair([_make_match()], annot, chosen, [chosen, peer], 5.0)
    assert peered[0].target_rect == pytest.approx([40.0, 300.0, 140.0, 320.0])
    assert peered[0].placement_adjusted is True


def test_confirm_repair_resets_placement_adjusted_when_clean_placement():
    from ui.phase3_review import _confirm_repair

    annot = _make_annot(
        anchor_text="Adverse Event Term",
        rect=[100.0, 200.0, 200.0, 220.0],
        anchor_rect=[50.0, 200.0, 150.0, 215.0],
    )
    chosen = _make_field(id="f_clean", rect=[60.0, 300.0, 200.0, 315.0])
    prior = _make_match(placement_adjusted=True)

    repaired = _confirm_repair([prior], annot, chosen, [chosen], 5.0)
    assert repaired[0].target_rect == pytest.approx([110.0, 300.0, 210.0, 320.0])
    assert repaired[0].placement_adjusted is False


def test_repair_handles_three_coord_source_rect_without_anchor():
    from src.matcher import place_annotation
    from ui.phase3_review import _confirm_repair

    annot = _make_annot(
        anchor_text="",
        anchor_rect=None,
        rect=[100.0, 200.0, 200.0],  # malformed 3-coordinate CSV rect
    )
    in_bounds = _make_field(
        id="f_in",
        label="Field A",
        page=1,
        rect=[60.0, 300.0, 200.0, 315.0],
        page_width=595.0,
        page_height=842.0,
    )
    assert compute_target_rect(annot, in_bounds, [in_bounds]) == pytest.approx([60.0, 300.0, 200.0, 315.0])
    assert place_annotation(annot, in_bounds, [in_bounds]) == ([60.0, 300.0, 200.0, 315.0], False)
    confirmed_in = _confirm_repair([_make_match()], annot, in_bounds, [in_bounds], 5.0)
    assert confirmed_in[0].target_rect == pytest.approx([60.0, 300.0, 200.0, 315.0])
    assert confirmed_in[0].placement_adjusted is False

    oob_field = _make_field(
        id="f_oob",
        label="Field A",
        page=1,
        rect=[620.0, 300.0, 680.0, 315.0],
        page_width=595.0,
        page_height=842.0,
    )
    peer = _make_field(
        id="f_peer",
        label="Field A",
        page=1,
        rect=[40.0, 300.0, 120.0, 315.0],
        page_width=595.0,
        page_height=842.0,
    )
    assert place_annotation(annot, oob_field, [oob_field, peer]) == ([40.0, 300.0, 120.0, 315.0], True)
    confirmed_oob = _confirm_repair([_make_match()], annot, oob_field, [oob_field, peer], 5.0)
    assert confirmed_oob[0].target_rect == pytest.approx([40.0, 300.0, 120.0, 315.0])
    assert confirmed_oob[0].placement_adjusted is True
