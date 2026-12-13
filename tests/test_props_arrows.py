"""Hypothesis regression properties for every historical arrow bug fix."""
from __future__ import annotations

import math
import string
import tempfile
from pathlib import Path

import fitz
import pytest
from hypothesis import assume, example, given, settings, strategies as st
from rapidfuzz import fuzz

from src.arrow_geometry import (
    apply_offset_to_box,
    clamp_to_page,
    classify_endpoints,
    edge_midpoint_from_direction,
    hybrid_endpoint_placement,
    is_duplicate_arrow,
    nearest_annotation_to_point,
    relative_offset_on_box,
    snap_to_nearest_box_edge,
)
from src.extractor import _nearest_text_block_to_point, extract_arrows
from src.matcher import (
    _ARROW_FUZZY_TIE_EPSILON,
    _best_fuzzy_block,
    _rect_scale_mismatch,
    _resolve_transformed_proximity,
    _transform_head_point,
    resolve_arrows,
)
from src.models import (
    AnnotationRecord,
    ArrowMatch,
    ArrowRecord,
    ArrowStyle,
    FieldRecord,
    MatchRecord,
)
from src.profile_models import ArrowsConfig, Profile, ProfileMeta

PURE = settings(max_examples=75, deadline=None)
PDF = settings(max_examples=20, deadline=None)
PROFILE = Profile(meta=ProfileMeta(name="t"), domain_codes=[], classification_rules=[])

# Quarter-point coordinates are exact in binary, so equality checks are safe.
coord = st.integers(-8000, 8000).map(lambda i: i / 4)
point = st.tuples(coord, coord)
labels = st.sampled_from(["Yes", "No", "Normal", "Abnormal", "Other"])


@st.composite
def _ordered_box(draw: st.DrawFn, min_size: int = 0) -> tuple[float, float, float, float]:
    """A non-inverted box; min_size=0 includes zero-width/height boxes."""
    x, y = draw(coord), draw(coord)
    w = draw(st.integers(min_size, 4000)) / 4
    h = draw(st.integers(min_size, 4000)) / 4
    return (x, y, x + w, y + h)


any_box = st.tuples(coord, coord, coord, coord)  # includes inverted boxes


# ---------------------------------------------------------------------------
# 1. Duplicate-arrow identity
# ---------------------------------------------------------------------------

line_ends = st.tuples(st.integers(0, 9), st.integers(0, 9))


@st.composite
def _arrow_dict(draw: st.DrawFn) -> dict:
    return {
        "page": draw(st.integers(1, 3)),
        "vertices": (draw(point), draw(point)),
        "color": draw(st.sampled_from([(1.0, 0.0, 0.0), (0.0, 0.0, 1.0)])),
        "line_ends": draw(line_ends),
    }


def _reverse(arrow: dict) -> dict:
    v0, v1 = arrow["vertices"]
    le0, le1 = arrow["line_ends"]
    return {**arrow, "vertices": (v1, v0), "line_ends": (le1, le0)}


@st.composite
def _arrow_pair(draw: st.DrawFn) -> tuple[dict, dict]:
    """A second arrow near the first, so both True and False verdicts occur."""
    a = draw(_arrow_dict())
    jitter = st.integers(-6, 6).map(lambda i: i / 4)
    moved = tuple((x + draw(jitter), y + draw(jitter)) for x, y in a["vertices"])
    b = {**a, "vertices": moved}
    if draw(st.booleans()):
        b = _reverse(b)
    if draw(st.booleans()):
        b = {**b, "line_ends": draw(line_ends)}
    return a, b


@PURE
@given(a=_arrow_dict())
def test_duplicate_is_reflexive(a) -> None:
    """e0a3513 (D7): every arrow duplicates itself and its reversed drawing."""
    assert is_duplicate_arrow(a, a)
    assert is_duplicate_arrow(a, _reverse(a))


@PURE
@given(pair=_arrow_pair())
def test_duplicate_is_symmetric_and_reversal_invariant(pair) -> None:
    """e0a3513 (D7): symmetric; reversing vertices with line_ends changes nothing."""
    a, b = pair
    verdict = is_duplicate_arrow(a, b)
    assert is_duplicate_arrow(b, a) == verdict
    assert is_duplicate_arrow(_reverse(a), b) == verdict
    assert is_duplicate_arrow(a, _reverse(b)) == verdict


@PURE
@given(a=_arrow_dict(), other=line_ends)
def test_different_line_ends_never_alias_on_real_length_arrows(a, other) -> None:
    """e0a3513 (D7): same coordinates, different line_ends, longer than tolerance."""
    (x0, y0), (x1, y1) = a["vertices"]
    assume(max(abs(x0 - x1), abs(y0 - y1)) > 0.75)
    assume(other != a["line_ends"])
    assert not is_duplicate_arrow(a, {**a, "line_ends": other})


@PURE
@given(a=_arrow_dict(), other=line_ends)
def test_unrelated_line_ends_never_alias_at_any_length(a, other) -> None:
    """e0a3513 (D7): codes that are neither equal nor swapped never match."""
    assume(other not in (a["line_ends"], a["line_ends"][::-1]))
    assert not is_duplicate_arrow(a, {**a, "line_ends": other})


@PURE
@example(start=(0.0, 0.0), dx=0.0, ends=(0, 1))
@given(
    start=point,
    dx=st.integers(0, 12).map(lambda i: i / 4),
    ends=line_ends.filter(lambda e: e[0] != e[1]),
)
def test_swapped_line_ends_never_alias_at_identical_coordinates(start, dx, ends) -> None:
    """e0a3513 (D7): swapped line_ends never alias when segment > tol, while sub-tol segments collapse reversed endpoints."""
    a = {
        "page": 1, "color": (1.0, 0.0, 0.0), "line_ends": ends,
        "vertices": (start, (start[0] + dx, start[1])),
    }
    swapped = {**a, "line_ends": ends[::-1]}
    if dx > 0.75:
        assert not is_duplicate_arrow(a, swapped)
    else:
        assert is_duplicate_arrow(a, swapped)


# ---------------------------------------------------------------------------
# 2. Head text block selection
# ---------------------------------------------------------------------------

def _block(text: str, x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"text": text, "rect": [x0, y0, x1, y1]}


def _edge_dist(p: tuple[float, float], rect: tuple) -> float:
    return math.hypot(
        max(rect[0] - p[0], 0.0, p[0] - rect[2]), max(rect[1] - p[1], 0.0, p[1] - rect[3])
    )


@st.composite
def _head_scene(draw: st.DrawFn) -> tuple[tuple[float, float], list[dict]]:
    px, py = draw(st.integers(100, 400)), draw(st.integers(100, 400))
    offset = st.integers(-40, 40)
    blocks = []
    for i in range(draw(st.integers(0, 5))):
        x, y = px + draw(offset), py + draw(offset)
        blocks.append(_block(f"b{i}", x, y, x + draw(st.integers(1, 40)), y + 10))
    return (px, py), blocks


def _assert_within_radius(scene: tuple, radius: float) -> None:
    head, blocks = scene
    text, rect = _nearest_text_block_to_point(head, blocks, radius)
    if all(_edge_dist(head, b["rect"]) > radius for b in blocks):
        assert (text, rect) == ("", None)
    elif rect is not None:
        assert _edge_dist(head, rect) <= radius


@PURE
@given(scene=_head_scene(), radius=st.integers(12, 60))
def test_head_block_within_radius_at_or_above_off_row_reach(scene, radius) -> None:
    """24838b7 / 904a05e: radius >= 12pt is never exceeded."""
    _assert_within_radius(scene, radius)


@PURE
@example(scene=((100, 100), [{"text": "b0", "rect": [100, 102, 101, 112]}]), radius=1)
@given(scene=_head_scene(), radius=st.integers(1, 60))
def test_head_block_never_outside_radius(scene, radius) -> None:
    """24838b7 / 904a05e: no block beyond radius is returned, for any radius > 0."""
    _assert_within_radius(scene, radius)


@PURE
@given(
    px=st.integers(200, 400), py=st.integers(100, 400),
    gap=st.integers(1, 20), below=st.integers(5, 12), spare=st.integers(0, 20),
)
def test_same_row_edge_beats_nearer_center_off_row(px, py, gap, below, spare) -> None:
    """24838b7: a long label on the arrow's row wins over a closer-centred next row."""
    long = 2 * (below + 4) + 10
    row = _block("row", px - gap - long, py - 5, px - gap, py + 5)
    off = _block("off", px - 3, py + below, px + 3, py + below + 8)
    text, _ = _nearest_text_block_to_point((px, py), [off, row], gap + spare)
    assert text == "row"


@PURE
@given(
    px=st.integers(200, 400), py=st.integers(100, 400),
    gap_a=st.integers(0, 2), extra=st.integers(1, 2), hx=st.integers(1, 10),
)
def test_vertical_gap_ranks_before_horizontal_distance(px, py, gap_a, extra, hx) -> None:
    """24838b7: just below label A still means A, not the nearer next-row label."""
    a = _block("a", px - hx - 20, py - gap_a - 10, px - hx, py - gap_a)
    b = _block("b", px - 20, py + gap_a + extra, px + 20, py + gap_a + extra + 10)
    assert _nearest_text_block_to_point((px, py), [b, a], 40)[0] == "a"


@PURE
@given(
    px=st.integers(200, 400), py=st.integers(100, 400),
    radius=st.integers(12, 40), past=st.integers(1, 30), below=st.integers(5, 12),
)
def test_out_of_radius_row_text_does_not_hide_valid_label(px, py, radius, past, below) -> None:
    """904a05e: same-row text beyond radius is ignored; the hugging label is found."""
    far = _block("far", px + radius + past, py - 5, px + radius + past + 30, py + 5)
    near = _block("near", px - 5, py + below, px + 5, py + below + 8)
    assert _nearest_text_block_to_point((px, py), [far, near], radius)[0] == "near"


@settings(max_examples=10, deadline=None)
@example(radius=1.0)
@given(radius=st.floats(min_value=0.5, max_value=30.0, allow_nan=False, allow_infinity=False))
def test_extract_arrows_qc_message_reports_effective_off_row_reach(radius: float) -> None:
    """Finding 8: unresolved arrow QC message reports min(radius, 12.0)pt off-row reach."""
    profile = PROFILE.model_copy(
        update={"arrows": ArrowsConfig(head_text_search_radius_pt=radius)}
    )
    with tempfile.TemporaryDirectory() as td:
        pdf_path = Path(td) / "qc_reach.pdf"
        doc = fitz.open()
        try:
            page = doc.new_page(width=595, height=842)
            page.insert_text((50.0, 700.0), "FAR_TEXT", fontsize=10)
            a = page.add_line_annot(fitz.Point(100.0, 120.0), fitz.Point(260.0, 120.0))
            a.set_line_ends(0, 4)
            a.update()
            doc.save(str(pdf_path))
        finally:
            doc.close()

        records, qc_issues = extract_arrows(pdf_path, [_annot([60.0, 110.0, 100.0, 130.0])], profile)

    assert len(records) == 1
    assert records[0].head_text == ""
    assert any(
        f"within {radius}pt or hugging it within {min(radius, 12.0)}pt" in issue
        for issue in qc_issues
    )
    if radius < 12.0:
        assert all("within 12.0pt" not in issue for issue in qc_issues)


# ---------------------------------------------------------------------------
# resolve_arrows scaffolding
# ---------------------------------------------------------------------------

PARENT_RECT = [50.0, 80.0, 200.0, 100.0]


def _arrow(
    arrow_id: str = "arrow", tail: str | None = "parent", text: str = "Yes",
    head: tuple[float, float] = (260.0, 90.0),
) -> ArrowRecord:
    return ArrowRecord(
        arrow_id=arrow_id, source_page=1, tail_vertex=(200.0, 90.0), head_vertex=head,
        tail_annotation_id=tail, head_text=text,
        style=ArrowStyle(
            stroke_color=(1.0, 0.0, 0.0), width=1.0, dashes=[],
            tail_line_end=0, head_line_end=4,
        ),
    )


def _match(
    annotation_id: str = "parent", field_id: str | None = "field",
    target_rect: list[float] | None = None, match_type: str = "exact",
    status: str = "approved",
) -> MatchRecord:
    return MatchRecord(
        annotation_id=annotation_id, field_id=field_id, match_type=match_type,
        confidence=1.0, target_rect=PARENT_RECT if target_rect is None else target_rect,
        target_page=1, status=status,
    )


def _annot(rect: list[float] | None = None) -> AnnotationRecord:
    return AnnotationRecord(
        id="parent", page=1, content="X", domain="AE", category="sdtm_mapping",
        matched_rule="t", rect=PARENT_RECT if rect is None else rect,
    )


def _field(label: str, center: tuple[float, float], fid: str = "f") -> FieldRecord:
    x, y = center
    return FieldRecord(
        id=fid, page=1, label=label, rect=[x - 10, y - 5, x + 10, y + 5],
        field_type="text_field",
    )


def _resolve(
    arrows: list[ArrowRecord],
    matches: list[MatchRecord],
    *,
    texts: tuple = (),
    fields: tuple = (),
    annotations: list[AnnotationRecord] | None = None,
) -> list[ArrowMatch]:
    """Run resolve_arrows against a throwaway one-page PDF holding `texts`."""
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "target.pdf"
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        for text, pos in texts:
            page.insert_text(fitz.Point(*pos), text, fontsize=10)
        doc.save(str(path))
        doc.close()
        return resolve_arrows(arrows, matches, list(fields), path, PROFILE, annotations)


# ---------------------------------------------------------------------------
# 3. Duplicated parent annotation id
# ---------------------------------------------------------------------------

ids = st.sampled_from(["a", "b", "c"])


@PDF
@given(
    matches=st.lists(
        st.builds(
            _match, annotation_id=ids, field_id=st.sampled_from(["f1", "f2", None]),
            status=st.sampled_from(["approved", "pending", "re-pairing"]),
        ),
        min_size=2, max_size=6,
    ),
    tails=st.lists(ids | st.none(), min_size=1, max_size=5),
)
def test_duplicate_parent_id_is_always_unresolved(matches, tails) -> None:
    """f2c7e34 (D8): an ambiguous parent is unresolved with a distinct reason."""
    all_ids = [m.annotation_id for m in matches]
    arrows = [_arrow(f"arrow{i}", tail) for i, tail in enumerate(tails)]
    out = _resolve(arrows, matches, texts=(("Yes", (210, 93)),))
    for arrow, result in zip(arrows, out):
        duplicated = all_ids.count(arrow.tail_annotation_id) > 1
        assert (result.skip_reason == "duplicate_parent_annotation_id") == duplicated
        if duplicated:
            assert result.head_match_method == "unresolved"
            assert result.head_target_rect is None


# ---------------------------------------------------------------------------
# 4. Head-point transform and scale guard
# ---------------------------------------------------------------------------

@PURE
@given(head=point, source=any_box, target=any_box)
def test_transform_head_point_is_pure_translation(head, source, target) -> None:
    """15f290f (D1): the offset applied is exactly (tx0 - sx0, ty0 - sy0)."""
    mapped = _transform_head_point(head, list(source), list(target))
    assert (mapped[0] - head[0], mapped[1] - head[1]) == (
        target[0] - source[0], target[1] - source[1],
    )


@PURE
@given(
    sw=st.integers(1, 400), sh=st.integers(1, 400),
    tw=st.integers(-100, 600), th=st.integers(-100, 600),
    percent=st.integers(0, 50), origin=point,
)
def test_scale_guard_accepts_iff_both_ratios_within_tolerance(
    sw, sh, tw, th, percent, origin
) -> None:
    """15f290f: accept iff |w ratio - 1| and |h ratio - 1| <= tol, for tol in [0, 0.5]."""
    # Stay off the exact boundary, where float rounding decides.
    assume(abs(tw - sw) * 100 != percent * sw and abs(th - sh) * 100 != percent * sh)
    x, y = origin
    mismatch = _rect_scale_mismatch(
        [x, y, x + sw, y + sh], [0.0, 0.0, float(tw), float(th)], percent / 100
    )
    expected = abs(tw - sw) * 100 > percent * sw or abs(th - sh) * 100 > percent * sh
    assert mismatch == expected


bad_rect = st.one_of(
    st.lists(coord, max_size=3),
    st.tuples(coord, coord, st.integers(0, 100), st.integers(0, 100)).map(
        lambda t: [t[0], t[1], t[0] - t[2], t[1] + t[3]]  # zero or inverted width
    ),
    st.tuples(coord, coord, st.integers(0, 100), st.integers(0, 100)).map(
        lambda t: [t[0], t[1], t[0] + t[2], t[1] - t[3]]  # zero or inverted height
    ),
    st.tuples(st.integers(0, 3), st.sampled_from([math.nan, math.inf, -math.inf])).map(
        lambda t: [t[1] if i == t[0] else v for i, v in enumerate([0.0, 0.0, 10.0, 10.0])]
    ),
)


@PURE
@given(bad=bad_rect, tol=st.floats(0, 0.5), bad_is_source=st.booleans())
def test_scale_guard_rejects_malformed_rects(bad, tol, bad_is_source) -> None:
    """15f290f: short, non-finite, zero and inverted rects are always a mismatch."""
    good = [0.0, 0.0, 10.0, 10.0]
    source, target = (bad, good) if bad_is_source else (good, bad)
    assert _rect_scale_mismatch(source, target, tol)


# ---------------------------------------------------------------------------
# 5. Ambiguous and repeated labels
# ---------------------------------------------------------------------------

@PURE
@given(
    query=st.text(alphabet=string.ascii_letters, min_size=1, max_size=12),
    others=st.lists(st.text(alphabet=string.digits, min_size=1, max_size=6), max_size=4),
    data=st.data(),
)
def test_best_fuzzy_block_defers_on_tie(query, others, data) -> None:
    """904a05e: one clear winner is returned; two equal labels return None."""
    def blocks(texts: list[str]) -> list[tuple]:
        return [(0.0, 20.0 * i, 10.0, 20.0 * i + 10, t) for i, t in enumerate(texts)]

    single = data.draw(st.permutations([query, *others]))
    hit = _best_fuzzy_block(query, blocks(single), 85.0)
    assert hit is not None and hit[1][1] == 20.0 * single.index(query)
    tied = data.draw(st.permutations([query, query, *others]))
    assert _best_fuzzy_block(query, blocks(tied), 85.0) is None


@PURE
@given(
    query=labels,
    texts=st.lists(
        st.sampled_from(["Yes", "Yes.", "No", "No.", "None", "Normal", "Abnormal", "Other"]),
        max_size=6,
    ),
    threshold=st.integers(50, 100),
)
def test_best_fuzzy_block_never_returns_a_contested_hit(query, texts, threshold) -> None:
    """904a05e / 2112ab0: a returned hit clears the threshold and every rival."""
    blocks = [(float(i), 0.0, i + 1.0, 1.0, t) for i, t in enumerate(texts)]
    hit = _best_fuzzy_block(query, blocks, threshold)
    if hit is not None:
        score, rect = hit
        winner = int(rect[0])
        assert score == fuzz.token_sort_ratio(query, texts[winner]) >= threshold
        assert all(
            fuzz.token_sort_ratio(query, t) < score - _ARROW_FUZZY_TIE_EPSILON
            for i, t in enumerate(texts) if i != winner
        )


@PDF
@given(
    label=labels, near_x=st.integers(202, 220), far_x=st.integers(60, 500),
    far_y=st.integers(300, 800), with_annotations=st.booleans(),
)
def test_repeated_label_defers_out_of_fuzzy_in_field(
    label, near_x, far_x, far_y, with_annotations
) -> None:
    """d3566d8: Pass A accepts a label only when it is unique on the whole page."""
    near = (label, (near_x, 93))
    annotations = [_annot()] if with_annotations else None
    alone = _resolve([_arrow(text=label)], [_match()], texts=(near,), annotations=annotations)
    assert alone[0].head_match_method == "fuzzy_in_field"
    repeated = _resolve(
        [_arrow(text=label)], [_match()], texts=(near, (label, (far_x, far_y))),
        annotations=annotations,
    )
    assert repeated[0].head_match_method != "fuzzy_in_field"


@PURE
@given(label=labels, exact_d=st.integers(10, 55), data=st.data())
def test_nearer_compatible_label_makes_pass_c_defer(label, exact_d, data) -> None:
    """2112ab0 / 904a05e: a nearer edited label defers; a farther one does not."""
    mapped = (260.0, 90.0)  # source rect == target rect, so head_vertex maps to itself
    exact = _field(label, (mapped[0] + exact_d, mapped[1]), "exact")

    def resolve(edited_d: int) -> ArrowMatch | None:
        edited = _field(label + ".", (mapped[0] - edited_d, mapped[1]), "edited")
        return _resolve_transformed_proximity(
            _arrow(text=label, head=mapped), _match(), _annot(), [exact, edited], [], 60.0
        )

    assert resolve(data.draw(st.integers(0, exact_d - 1))) is None
    hit = resolve(data.draw(st.integers(exact_d + 1, 60)))
    assert hit is not None and hit.head_target_rect == tuple(exact.rect)


@PURE
@given(label=labels, d=st.integers(6, 50), margin=st.integers(0, 5))
def test_equal_labels_within_margin_make_pass_c_defer(label, d, margin) -> None:
    """904a05e: two equal labels < 6pt apart in distance are not guessed between."""
    fields = [_field(label, (260.0 + d, 90.0), "r"), _field(label, (260.0 - d - margin, 90.0), "l")]
    assert _resolve_transformed_proximity(
        _arrow(text=label), _match(), _annot(), fields, [], 60.0
    ) is None


@PDF
@given(label=labels, near_x=st.integers(202, 220))
def test_approved_position_only_parent_keeps_its_arrow(label, near_x) -> None:
    """d3566d8: a position_only parent resolves exactly like a field parent."""
    texts = ((label, (near_x, 93)),)
    with_field = _resolve([_arrow(text=label)], [_match()], texts=texts)[0]
    positional = _resolve(
        [_arrow(text=label)],
        [_match(field_id=None, match_type="position_only")],
        texts=texts,
    )[0]
    assert with_field.head_match_method != "unresolved"
    assert positional.head_match_method == with_field.head_match_method
    assert positional.head_target_rect == with_field.head_target_rect
    assert positional.target_field_id is None


@PDF
@given(bad=bad_rect, match_type=st.sampled_from(["exact", "position_only"]))
def test_malformed_parent_rect_is_unresolved(bad, match_type) -> None:
    """da85511: a degenerate or malformed parent target_rect never crashes."""
    out = _resolve(
        [_arrow()], [_match(target_rect=bad, match_type=match_type)],
        texts=(("Yes", (210, 93)),), annotations=[_annot()],
    )
    assert [r.head_match_method for r in out] == ["unresolved"]


# ---------------------------------------------------------------------------
# 6. Text-less and empty target pages
# ---------------------------------------------------------------------------

@PDF
@given(
    label=labels,
    target_xy=st.tuples(st.integers(20, 300), st.integers(20, 600)),
    offset=st.tuples(st.integers(-20, 120), st.integers(-20, 60)),
    jitter=st.tuples(st.integers(-25, 25), st.integers(-25, 25)),
)
def test_text_less_page_with_field_resolves_by_geometry(label, target_xy, offset, jitter) -> None:
    """0036750: Pass C still matches a FieldRecord when the page has no text."""
    tx, ty = target_xy
    source = [100.0, 100.0, 250.0, 120.0]
    head = (source[0] + offset[0], source[1] + offset[1])
    field = _field(label, (tx + offset[0] + jitter[0], ty + offset[1] + jitter[1]))
    out = _resolve(
        [_arrow(text=label, head=head)],
        [_match(target_rect=[tx, ty, tx + 150.0, ty + 20.0])],
        fields=(field,), annotations=[_annot(source)],
    )[0]
    assert out.head_match_method == "transformed_proximity"
    assert out.head_target_rect == tuple(field.rect)


@PDF
@given(label=labels, head=st.tuples(st.integers(0, 500), st.integers(0, 800)))
def test_empty_page_has_no_residual_skip_reason(label, head) -> None:
    """4d176e2: nothing to search means skip_reason None; a miss on text does not."""
    arrows, matches = [_arrow(text=label, head=head)], [_match()]
    empty = _resolve(arrows, matches, annotations=[_annot()])[0]
    assert (empty.head_match_method, empty.skip_reason) == ("unresolved", None)
    missed = _resolve(
        arrows, matches, texts=(("zzzz 9999", (400, 700)),), annotations=[_annot()]
    )[0]
    assert (missed.head_match_method, missed.skip_reason) == (
        "unresolved", "head_outside_radius_and_fuzzy",
    )


# ---------------------------------------------------------------------------
# 7. arrow_geometry sweeps
# ---------------------------------------------------------------------------

def _on_edge(p: tuple[float, float], box: tuple) -> bool:
    x0, y0, x1, y1 = box
    x, y = p
    return (x in (x0, x1) and y0 <= y <= y1) or (y in (y0, y1) and x0 <= x <= x1)


@PURE
@given(p=point, box=_ordered_box())
def test_snap_lands_on_nearest_edge(p, box) -> None:
    """4413155 / da85511: result is on the boundary, at the minimum distance."""
    snapped = snap_to_nearest_box_edge(p, box)
    assert _on_edge(snapped, box)
    x0, y0, x1, y1 = box
    x, y = p
    if x0 <= x <= x1 and y0 <= y <= y1:
        best = min(x - x0, x1 - x, y - y0, y1 - y)
    else:
        best = _edge_dist(p, box)
    assert math.isclose(math.dist(p, snapped), best, abs_tol=1e-9)


@PURE
@given(p=point, box=_ordered_box(min_size=1))
def test_relative_offset_round_trips(p, box) -> None:
    """4413155: apply_offset_to_box inverts relative_offset_on_box."""
    back = apply_offset_to_box(relative_offset_on_box(p, box), box)
    assert back == pytest.approx(p, abs=1e-6)


@PURE
@given(other=point, box=_ordered_box(), out=st.integers(0, 40).map(lambda i: i / 4))
def test_edge_midpoint_is_on_the_side_facing_the_other_end(other, box, out) -> None:
    """4413155: an edge midpoint, pushed out by `out`, on the near side."""
    got = edge_midpoint_from_direction(other, box, out)
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    assert got in {(x0 - out, cy), (x1 + out, cy), (cx, y0 - out), (cx, y1 + out)}
    assert (got[0] - cx) * (other[0] - cx) + (got[1] - cy) * (other[1] - cy) >= 0


@PURE
@given(source=any_box, p=point, target=any_box, other=point)
def test_hybrid_placement_handles_any_box(source, p, target, other) -> None:
    """4413155 / da85511: degenerate and inverted boxes fall back without error."""
    got = hybrid_endpoint_placement(source, p, target, other)
    assert all(math.isfinite(v) for v in got)
    sw, sh = source[2] - source[0], source[3] - source[1]
    tw, th = target[2] - target[0], target[3] - target[1]
    similar = min(sw, sh, tw, th) > 0 and 0.8 <= tw / sw <= 1.2 and 0.8 <= th / sh <= 1.2
    if similar:
        assert _on_edge(got, target)
    else:
        assert got == edge_midpoint_from_direction(other, target)


@PURE
@given(p=point, page=_ordered_box())
def test_clamp_to_page_contains_and_is_idempotent(p, page) -> None:
    """4413155: inside points are untouched; others land in the page."""
    got = clamp_to_page(p, page)
    assert page[0] <= got[0] <= page[2] and page[1] <= got[1] <= page[3]
    assert clamp_to_page(got, page) == got
    if page[0] <= p[0] <= page[2] and page[1] <= p[1] <= page[3]:
        assert got == p


@PURE
@given(
    p=point,
    boxes=st.lists(_ordered_box(), max_size=5),
    radius=st.integers(0, 4000).map(float),
)
def test_nearest_annotation_matches_brute_force(p, boxes, radius) -> None:
    """4413155: nearest box within radius, else None."""
    candidates = [(f"a{i}", b) for i, b in enumerate(boxes)]
    dists = [_edge_dist(p, b) for b in boxes]
    got = nearest_annotation_to_point(p, candidates, radius)
    if not dists or min(dists) > radius + 1e-9:
        assert got is None
    elif min(dists) < radius - 1e-9:
        assert got is not None
        assert math.isclose(got[1], min(dists), abs_tol=1e-9)
        assert math.isclose(dists[int(got[0][1:])], got[1], abs_tol=1e-9)


nearest = st.none() | st.tuples(ids, st.integers(0, 40).map(lambda i: i / 4))


@PURE
@given(ends=line_ends, v0=nearest, v1=nearest, eps=st.integers(0, 8).map(lambda i: i / 4))
def test_classify_endpoints_is_total_and_swap_equivariant(ends, v0, v1, eps) -> None:
    """4413155 / da85511: always a role pair or a reason; swapping vertices mirrors it."""
    got = classify_endpoints(ends, v0, v1, 12.0, eps)
    swapped = classify_endpoints((ends[1], ends[0]), v1, v0, 12.0, eps)
    assert swapped.skip_reason == got.skip_reason
    assert (swapped.head_line_end, swapped.tail_line_end) == (
        got.head_line_end, got.tail_line_end,
    )
    if got.skip_reason is None:
        assert {got.head_index, got.tail_index} == {0, 1}
        assert swapped.head_index == 1 - got.head_index
        assert (got.tail_line_end, got.head_line_end) == (
            ends[got.tail_index], ends[got.head_index],
        )
    else:
        assert got.head_index is got.tail_index is swapped.head_index is None
        assert (got.tail_line_end, got.head_line_end) == (0, 0)
