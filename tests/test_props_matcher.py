"""Hypothesis regression properties for every historical matcher bug fix."""
from __future__ import annotations

import itertools
import math
import string

import numpy as np
import pytest
from hypothesis import example, given, settings, strategies as st

from src.matcher import (
    _bipartite_assign,
    _exact_max_weight_assignment,
    _exact_pass,
    apply_manual_match,
    compute_fuzzy_score,
    compute_target_rect,
    match_annotations,
    place_annotation,
)
from src.models import AnnotationRecord, FieldRecord, MatchRecord
from src.profile_models import Profile, ProfileMeta
from ui.phase3_review import _compute_predicted_confidence, _confirm_repair

PURE = settings(max_examples=50, deadline=None)
PROFILE = Profile(meta=ProfileMeta(name="t"), domain_codes=[], classification_rules=[])
PAGE_W, PAGE_H = 600.0, 800.0

# Quarter-point coordinates are exact in binary, so sizes compare with ==.
coord = st.integers(-8000, 8000).map(lambda i: i / 4)
words = st.text(alphabet=string.ascii_letters, min_size=1, max_size=10)


def _annot(
    aid: str,
    *,
    page: int = 1,
    y: float = 100.0,
    anchor: str = "Label",
    form: str = "Form",
    rect: list[float] | None = None,
    anchor_rect: list[float] | None = None,
    category: str = "sdtm_mapping",
    visit: str = "",
) -> AnnotationRecord:
    return AnnotationRecord(
        id=aid, page=page, content="X", domain="AE", category=category,
        matched_rule="t", rect=[300.0, y, 340.0, y + 10.0] if rect is None else rect,
        anchor_text=anchor, anchor_rect=anchor_rect, form_name=form, visit=visit,
    )


def _field(
    fid: str,
    *,
    page: int = 1,
    y: float = 100.0,
    label: str = "Label",
    form: str = "Form",
    rect: list[float] | None = None,
    field_type: str = "text_field",
    visit: str = "",
    page_w: float = PAGE_W,
    page_h: float = PAGE_H,
) -> FieldRecord:
    return FieldRecord(
        id=fid, page=page, label=label, form_name=form, visit=visit,
        rect=[50.0, y, 150.0, y + 10.0] if rect is None else rect,
        field_type=field_type, page_width=page_w, page_height=page_h,
    )


def _exact(annots: list[AnnotationRecord], fields: list[FieldRecord]) -> dict[str, str]:
    """Run only the exact pass; return {annotation_id: field_id}."""
    records = _exact_pass(annots, fields, {a.id for a in annots}, 1.0)
    return {r.annotation_id: r.field_id for r in records}


# ---------------------------------------------------------------------------
# 1. Case-sensitive labels, reusable target fields
# ---------------------------------------------------------------------------

@PURE
@given(
    label=words,
    form=words,
    recase_label=st.sampled_from([str, str.swapcase, str.lower, str.upper]),
    recase_form=st.sampled_from([str, str.swapcase]),
)
def test_exact_pass_label_is_case_sensitive(label, form, recase_label, recase_form) -> None:
    """ddaf743 / deb01e0 / 5630e2a: exact pass keys labels case-sensitively.

    form_name stays case-insensitive by design.
    """
    target = recase_label(label)
    got = _exact(
        [_annot("a", anchor=label, form=form)],
        [_field("f", label=target, form=recase_form(form))],
    )
    assert got == ({"a": "f"} if target == label else {})


@PURE
@given(ys=st.lists(st.integers(0, 700), min_size=1, max_size=8), label=words)
def test_exact_pass_reuses_single_field_for_same_page_annotations(ys, label) -> None:
    """5630e2a / deb01e0: identical anchors on one page all resolve to the one field."""
    annots = [_annot(f"a{i}", y=y, anchor=label) for i, y in enumerate(ys)]
    got = _exact(annots, [_field("f", label=label)])
    assert got == {a.id: "f" for a in annots}


# ---------------------------------------------------------------------------
# 2. Same-row field deduplication
# ---------------------------------------------------------------------------

@PURE
@given(
    rows=st.lists(st.tuples(st.integers(12, 40), st.integers(-2, 2)), min_size=1, max_size=6),
    shift=st.integers(60, 300),
    data=st.data(),
)
def test_same_row_field_pairs_do_not_shift_later_rows(rows, shift, data) -> None:
    """200618a: a section_header + text_field on one row take one Nth->Nth slot."""
    annots, fields = [], []
    y = 20
    for k, (spacing, gap) in enumerate(rows):
        y += spacing
        annots.append(_annot(f"a{k}", y=y))
        # Fields sit `shift` below, so an extra field per row would capture the next row.
        fields.append(_field(f"{k}:header", y=y + shift, field_type="section_header"))
        fields.append(_field(f"{k}:text", y=y + shift + gap))
    got = _exact(data.draw(st.permutations(annots)), data.draw(st.permutations(fields)))
    assert {a: f.split(":")[0] for a, f in got.items()} == {
        f"a{k}": str(k) for k in range(len(rows))
    }


# ---------------------------------------------------------------------------
# 3. Co-located sibling annotations
# ---------------------------------------------------------------------------

def _sibling_scene(
    rows: list[tuple[int, list[int]]],
) -> tuple[list[AnnotationRecord], list[FieldRecord]]:
    """Each row is (gap to previous row, chained sibling offsets <= 5)."""
    annots, fields = [], []
    y = 20
    for k, (gap, steps) in enumerate(rows):
        y += gap
        fields.append(_field(f"f{k}", y=y))
        annots.append(_annot(f"{k}:0", y=y))
        for i, step in enumerate(steps, start=1):
            y += step
            annots.append(_annot(f"{k}:{i}", y=y))
    return annots, fields


sibling_rows = st.lists(
    st.tuples(st.integers(10, 40), st.lists(st.integers(0, 5), max_size=2)),
    min_size=1, max_size=5,
)


@PURE
@given(rows=sibling_rows, data=st.data())
def test_siblings_share_one_slot_without_shifting_rows(rows, data) -> None:
    """c51935a / 432f845: siblings within 5px share row K's field (one field per row)."""
    annots, fields = _sibling_scene(rows)
    got = _exact(data.draw(st.permutations(annots)), fields)
    assert got == {a.id: f"f{a.id.split(':')[0]}" for a in annots}


@PURE
@example(rows=[(10, []), (10, [0])], extra=1)
@given(rows=sibling_rows.filter(lambda r: len(r) > 1), extra=st.integers(1, 3))
def test_siblings_share_one_field_when_fields_outnumber_rows(rows, extra) -> None:
    """c51935a / 432f845 x bb2037b: spare target fields must not split siblings."""
    annots, fields = _sibling_scene(rows)
    bottom = fields[-1].rect[1]
    fields += [_field(f"x{i}", y=bottom + 40 * (i + 1)) for i in range(extra)]
    got = _exact(annots, fields)
    for k in range(len(rows)):
        assert len({f for a, f in got.items() if a.split(":")[0] == str(k)}) == 1


# ---------------------------------------------------------------------------
# 4. Visit-cluster alignment on repeating forms
# ---------------------------------------------------------------------------

def _clusters(start: int, gaps: list[int], size: int) -> list[list[int]]:
    """len(gaps) runs of `size` contiguous pages, separated by non-adjacent gaps."""
    out, page = [], start
    for gap in gaps:
        page += gap
        out.append(list(range(page, page + size)))
        page += size - 1
    return out


@st.composite
def _paired_clusters(draw: st.DrawFn) -> tuple[list[list[int]], list[list[int]]]:
    n, size = draw(st.integers(1, 3)), draw(st.integers(1, 3))
    gaps = st.lists(st.integers(2, 6), min_size=n, max_size=n)
    return (
        _clusters(draw(st.integers(0, 20)), draw(gaps), size),
        _clusters(draw(st.integers(0, 20)), draw(gaps), size),
    )


@PURE
@given(pair=_paired_clusters(), n_rows=st.integers(1, 3), data=st.data())
def test_multi_page_repeating_form_aligns_cluster_page_row(pair, n_rows, data) -> None:
    """c0b9c78 / 63d5879 / b6428f3: (cluster, page, row) maps to the same target triple."""
    annots, fields = [], []
    for c, (src, tgt) in enumerate(zip(*pair)):
        for p, (sp, tp) in enumerate(zip(src, tgt)):
            for r in range(n_rows):
                annots.append(_annot(f"{c}-{p}-{r}", page=sp, y=100 + 40 * r))
                fields.append(_field(f"{c}-{p}-{r}", page=tp, y=100 + 40 * r))
    got = _exact(data.draw(st.permutations(annots)), data.draw(st.permutations(fields)))
    assert got == {a.id: a.id for a in annots}


@PURE
@given(pair=_paired_clusters(), data=st.data())
def test_single_page_label_maps_to_its_own_visit_cluster(pair, data) -> None:
    """63d5879 / b6428f3: a label on one source page lands in that visit, same position."""
    src, tgt = pair
    c = data.draw(st.integers(0, len(src) - 1))
    p = data.draw(st.integers(0, len(src[c]) - 1))
    fields = [
        _field(f"{ci}-{pi}", page=page)
        for ci, cluster in enumerate(tgt)
        for pi, page in enumerate(cluster)
    ]
    # Filler annotations give the matcher the source form's visit structure.
    annots = [
        _annot(f"filler{page}", page=page, anchor="Filler")
        for cluster in src for page in cluster
    ]
    annots.append(_annot("subject", page=src[c][p]))
    got = _exact(data.draw(st.permutations(annots)), data.draw(st.permutations(fields)))
    assert got == {"subject": f"{c}-{p}"}


@PURE
@given(n_rows=st.integers(1, 5), n_pages=st.integers(1, 5))
def test_same_page_rows_pair_with_labels_spread_over_target_pages(n_rows, n_pages) -> None:
    """c0b9c78: global (page, y0) rank, not per-page rank; extra rows pin to the last."""
    annots = [_annot(f"a{r}", y=100 + 40 * r) for r in range(n_rows)]
    fields = [_field(f"f{p}", page=101 + p) for p in range(n_pages)]
    got = _exact(annots, fields)
    assert got == {f"a{r}": f"f{min(r, n_pages - 1)}" for r in range(n_rows)}


# ---------------------------------------------------------------------------
# 5. Proximity assignment when fields outnumber annotations
# ---------------------------------------------------------------------------

def _stack(gaps: list[int]) -> list[int]:
    return [int(v) for v in np.cumsum(gaps)]


annot_gaps = st.lists(st.integers(6, 60), min_size=2, max_size=4)


def _assigned_field_ys(annot_ys: list[int], field_ys: list[int]) -> list[float]:
    annots = [_annot(f"a{i}", y=y) for i, y in enumerate(annot_ys)]
    fields = [_field(f"f{i}", y=y) for i, y in enumerate(field_ys)]
    got = _exact(annots, fields)
    y_of = {f.id: f.rect[1] for f in fields}
    return [y_of[got[a.id]] for a in annots]


@st.composite
def _outnumbered(draw: st.DrawFn) -> tuple[list[int], list[int]]:
    annot_ys = _stack(draw(annot_gaps))
    n = len(annot_ys)
    field_ys = _stack(draw(st.lists(st.integers(6, 60), min_size=n + 1, max_size=n + 4)))
    return annot_ys, field_ys


@PURE
@given(scene=_outnumbered())
def test_outnumbered_distinct_rows_get_distinct_fields(scene) -> None:
    """82004f0 / bb2037b / 5dd8789: rows > 5px apart never share a target field."""
    ys = _assigned_field_ys(*scene)
    assert len(set(ys)) == len(ys)


@PURE
@example(scene=([16, 22], [6, 12, 18]))
@given(scene=_outnumbered())
def test_outnumbered_distinct_rows_keep_y_order(scene) -> None:
    """82004f0 / bb2037b / 5dd8789: assigned field Y never decreases down the page."""
    ys = _assigned_field_ys(*scene)
    assert ys == sorted(ys)


@PURE
@given(
    rows=st.lists(st.tuples(st.integers(30, 60), st.integers(-2, 2)), min_size=2, max_size=5),
    data=st.data(),
)
def test_proximity_picks_the_adjacent_field_not_the_first(rows, data) -> None:
    """bb2037b / 5dd8789: row K takes the field beside it even with decoys above."""
    annot_ys = _stack([gap for gap, _ in rows])
    near = [y + jitter for y, (_, jitter) in zip(annot_ys, rows)]
    decoys = [annot_ys[0] - 20] + [y + 15 for y in annot_ys]
    annots = [_annot(f"a{i}", y=y) for i, y in enumerate(annot_ys)]
    fields = [_field(f"near{i}", y=y) for i, y in enumerate(near)]
    fields += [_field(f"decoy{i}", y=y) for i, y in enumerate(decoys)]
    got = _exact(annots, data.draw(st.permutations(fields)))
    assert got == {f"a{i}": f"near{i}" for i in range(len(rows))}


@PURE
@example(scene=([17, 23], [6, 20, 70]))
@given(scene=_outnumbered())
def test_outnumbered_distinct_rows_minimize_total_l1_distance(scene) -> None:
    """82004f0 / bb2037b / 5dd8789: DP picks exact global L1-minimum using anchor Y."""
    annot_ys, field_ys = scene
    annots = [
        _annot(
            f"a{i}",
            y=700.0 - y,
            anchor_rect=[50.0, float(y), 150.0, float(y) + 10.0],
        )
        for i, y in enumerate(annot_ys)
    ]
    fields = [_field(f"f{j}", y=y) for j, y in enumerate(field_ys)]
    got = _exact(annots, fields)
    y_of = {f.id: f.rect[1] for f in fields}
    assigned_ys = [y_of[got[a.id]] for a in annots]
    assert len(set(assigned_ys)) == len(annot_ys)
    assert assigned_ys == sorted(assigned_ys)

    actual_cost = sum(abs(fy - ay) for ay, fy in zip(annot_ys, assigned_ys))
    best_cost = min(
        sum(abs(comb[i] - annot_ys[i]) for i in range(len(annot_ys)))
        for comb in itertools.combinations(sorted(field_ys), len(annot_ys))
    )
    assert actual_cost == best_cost


@PURE
@example(scene=([17, 23], [6, 20, 70]))
@given(scene=_outnumbered())
def test_multi_page_bucket_prox_assign_minimizes_l1_distance(scene) -> None:
    """82004f0 / bb2037b / 5dd8789: multi-page bucket also hits DP L1 optimality."""
    annot_ys, field_ys = scene
    annots = [_annot("p1", page=1, y=50.0)] + [
        _annot(
            f"p2_{i}",
            page=2,
            y=700.0 - y,
            anchor_rect=[50.0, float(y), 150.0, float(y) + 10.0],
        )
        for i, y in enumerate(annot_ys)
    ]
    fields = [_field("tf1", page=101, y=50.0)] + [
        _field(f"tf2_{j}", page=102, y=y) for j, y in enumerate(field_ys)
    ]
    got = _exact(annots, fields)
    assert got["p1"] == "tf1"

    field_by_id = {f.id: f for f in fields}
    p2_fields = [field_by_id[got[f"p2_{i}"]] for i in range(len(annot_ys))]
    assert all(f.page == 102 for f in p2_fields)
    assigned_ys = [f.rect[1] for f in p2_fields]
    assert len(set(assigned_ys)) == len(annot_ys)
    assert assigned_ys == sorted(assigned_ys)

    actual_cost = sum(abs(fy - ay) for ay, fy in zip(annot_ys, assigned_ys))
    best_cost = min(
        sum(abs(comb[i] - annot_ys[i]) for i in range(len(annot_ys)))
        for comb in itertools.combinations(sorted(field_ys), len(annot_ys))
    )
    assert actual_cost == best_cost


# ---------------------------------------------------------------------------
# 6. Placement guard
# ---------------------------------------------------------------------------

@st.composite
def _box(draw: st.DrawFn, max_w: int = 3000, max_h: int = 3000) -> list[float]:
    x, y = draw(coord), draw(coord)
    w = draw(st.integers(1, max_w * 4)) / 4
    h = draw(st.integers(1, max_h * 4)) / 4
    return [x, y, x + w, y + h]


pages = st.tuples(st.integers(50, 1500).map(float), st.integers(50, 1500).map(float))


@PURE
@given(
    page=pages,
    annot_rect=_box(),
    anchor_rect=st.none() | _box(),
    field_rect=_box(),
    peer_rects=st.lists(_box(), max_size=3),
)
def test_placement_is_contained_in_page(
    page, annot_rect, anchor_rect, field_rect, peer_rects
) -> None:
    """7a67d10 / da85511: every placed coordinate lies in [0, page_w] x [0, page_h]."""
    w, h = page
    target = _field("t", rect=field_rect, page_w=w, page_h=h)
    peers = [_field(f"p{i}", rect=r, page_w=w, page_h=h) for i, r in enumerate(peer_rects)]
    rect, _ = place_annotation(
        _annot("a", rect=annot_rect, anchor_rect=anchor_rect), target, [target, *peers]
    )
    assert 0 <= rect[0] <= rect[2] <= w
    assert 0 <= rect[1] <= rect[3] <= h


@PURE
@given(page=pages, anchor_rect=_box(), field_rect=_box(), data=st.data())
def test_placement_preserves_source_size_when_it_fits(
    page, anchor_rect, field_rect, data
) -> None:
    """0006424 / da85511: an anchored source (w, h) that fits the page is kept exactly."""
    pw, ph = page
    annot_rect = data.draw(_box(int(pw), int(ph)))
    target = _field("t", rect=field_rect, page_w=pw, page_h=ph)
    rect, _ = place_annotation(
        _annot("a", rect=annot_rect, anchor_rect=anchor_rect), target, [target]
    )
    assert rect[2] - rect[0] == annot_rect[2] - annot_rect[0] > 0
    assert rect[3] - rect[1] == annot_rect[3] - annot_rect[1] > 0


@PURE
@given(
    w=st.integers(1, 100),
    h=st.integers(1, 100),
    peer_xs=st.lists(st.integers(1, 400), min_size=1, max_size=4, unique=True),
    label=words,
)
def test_oob_falls_back_to_leftmost_peer_with_source_size(w, h, peer_xs, label) -> None:
    """7a67d10 / 0006424: OOB placement uses the leftmost same-label peer, source (w, h)."""
    target = _field("t", label=label, rect=[500.0, 100.0, 560.0, 110.0])
    peers = [
        _field(f"p{x}", label=label.swapcase(), rect=[x, 200.0, x + 30.0, 210.0]) for x in peer_xs
    ]
    decoys = [
        _field("otherpage", page=2, label=label, rect=[0.0, 0.0, 10.0, 10.0]),
        _field("otherlabel", label=label + "zz", rect=[0.0, 0.0, 10.0, 10.0]),
    ]
    annot = _annot(
        "a", rect=[5000.0, 100.0, 5000.0 + w, 100.0 + h], anchor_rect=[0.0, 100.0, 10.0, 110.0]
    )
    rect, adjusted = place_annotation(annot, target, [target, *decoys, *peers])
    x = min(peer_xs)
    assert rect == [x, 200.0, x + w, 200.0 + h]
    assert adjusted


@PURE
@given(
    sw=st.integers(1, 100), sh=st.integers(1, 100),
    fw=st.integers(1, 250), fh=st.integers(1, 250),
)
def test_dim_guard_flags_only_beyond_2x(sw, sh, fw, fh) -> None:
    """0006424 / da85511: flagged iff placed size is > 2x or < 0.5x the source."""
    target = _field("t", rect=[10.0, 10.0, 10.0 + fw, 10.0 + fh])
    _, adjusted = place_annotation(
        _annot("a", rect=[0.0, 0.0, float(sw), float(sh)]), target, [target]
    )
    assert adjusted == (fw > 2 * sw or 2 * fw < sw or fh > 2 * sh or 2 * fh < sh)


@PURE
@given(
    bad_rect=st.lists(coord, max_size=3),
    anchor_rect=st.none() | _box(),
    field_rect=_box(),
    with_peer=st.booleans(),
)
def test_placement_survives_short_annot_rect(bad_rect, anchor_rect, field_rect, with_peer) -> None:
    """da85511: a malformed (< 4 coord) annot.rect never raises IndexError."""
    target = _field("t", rect=field_rect)
    fields = [target] + ([_field("p")] if with_peer else [])
    rect, _ = place_annotation(
        _annot("a", rect=bad_rect, anchor_rect=anchor_rect), target, fields
    )
    assert len(rect) == 4
    assert all(0 <= v <= max(PAGE_W, PAGE_H) for v in rect)


# ---------------------------------------------------------------------------
# 7. Optimal bipartite assignment
# ---------------------------------------------------------------------------

score = st.one_of(
    st.integers(0, 100).map(float),
    st.sampled_from([0.0, 80.0, 90.0, 100.0]),  # force ties
)


@st.composite
def _matrix(draw: st.DrawFn, max_side: int) -> np.ndarray:
    m, n = draw(st.integers(1, max_side)), draw(st.integers(1, max_side))
    row = st.lists(score, min_size=n, max_size=n)
    return np.array(draw(st.lists(row, min_size=m, max_size=m)))


def _brute_force(matrix: np.ndarray, threshold: float) -> tuple[float, list[set]]:
    """Every partial 1-to-1 matching over cells >= threshold; return (best, optima)."""
    m, n = matrix.shape
    found: list[tuple[float, set]] = []

    def walk(row: int, used: frozenset, total: float, pairs: frozenset) -> None:
        if row == m:
            found.append((total, set(pairs)))
            return
        walk(row + 1, used, total, pairs)
        for col in range(n):
            if col not in used and matrix[row, col] >= threshold:
                walk(row + 1, used | {col}, total + matrix[row, col], pairs | {(row, col)})

    walk(0, frozenset(), 0.0, frozenset())
    best = max(total for total, _ in found)
    return best, [pairs for total, pairs in found if total == best]


@PURE
@given(matrix=_matrix(8), threshold=st.integers(1, 100))
def test_assignment_is_one_to_one_and_above_threshold(matrix, threshold) -> None:
    """9cdded2 / da85511: no row/column reused; every returned score >= threshold."""
    pairs = _exact_max_weight_assignment(matrix, threshold)
    assert len({r for r, _, _ in pairs}) == len(pairs)
    assert len({c for _, c, _ in pairs}) == len(pairs)
    assert all(s == matrix[r, c] >= threshold for r, c, s in pairs)


@PURE
@given(matrix=_matrix(5), threshold=st.integers(0, 100))
def test_assignment_total_equals_brute_force_optimum(matrix, threshold) -> None:
    """9cdded2 / da85511: total score equals the exhaustive-search global optimum."""
    best, _ = _brute_force(matrix, threshold)
    exact = _exact_max_weight_assignment(matrix, threshold)
    wrapped = _bipartite_assign(
        list(range(matrix.shape[0])), list(range(matrix.shape[1])),
        lambda i, j: matrix[i, j], threshold,
    )
    assert sum(s for _, _, s in exact) == best
    assert sum(s for _, _, s in wrapped) == best


@PURE
@given(matrix=_matrix(5), threshold=st.integers(1, 100), data=st.data())
def test_assignment_is_deterministic_and_permutation_stable(matrix, threshold, data) -> None:
    """9cdded2 / da85511: identical runs agree; a unique optimum survives permutation."""
    first = _exact_max_weight_assignment(matrix, threshold)
    assert first == _exact_max_weight_assignment(matrix.copy(), threshold)
    _, optima = _brute_force(matrix, threshold)
    if len(optima) == 1:
        rows = data.draw(st.permutations(range(matrix.shape[0])))
        cols = data.draw(st.permutations(range(matrix.shape[1])))
        permuted = _exact_max_weight_assignment(matrix[np.ix_(rows, cols)], threshold)
        assert {(rows[r], cols[c]) for r, c, _ in permuted} == optima[0]


# ---------------------------------------------------------------------------
# 8 & 9. match_annotations records, manual re-pair, cardinality
# ---------------------------------------------------------------------------

LABELS = ["Date", "DATE", "Result", "Result value", "Visit date", "", "  "]
FORMS = ["Vitals", "vitals", "Labs", "Other"]
SRC_DIMS = {p: (PAGE_W, PAGE_H) for p in (1, 2, 3)}
TGT_DIMS = {p: (PAGE_W, PAGE_H) for p in (11, 12, 13)}


@st.composite
def _scene(draw: st.DrawFn) -> tuple[list[AnnotationRecord], list[FieldRecord]]:
    ids = draw(st.permutations(range(8)))[: draw(st.integers(1, 8))]
    annots = [
        _annot(
            f"a{i}",
            page=draw(st.integers(1, 3)),
            y=draw(st.integers(0, 700)),
            anchor=draw(st.sampled_from(LABELS)),
            form=draw(st.sampled_from(FORMS)),
            category=draw(st.sampled_from(["sdtm_mapping", "domain_label", "note"])),
        )
        for i in ids
    ]
    # Target pages never overlap source pages, so a stale annot.page is detectable.
    fields = [
        _field(
            f"f{i}",
            page=draw(st.integers(11, 13)),
            y=draw(st.integers(0, 700)),
            label=draw(st.sampled_from(LABELS)),
            form=draw(st.sampled_from(FORMS)),
            field_type=draw(st.sampled_from(["text_field", "checkbox", "section_header"])),
        )
        for i in range(draw(st.integers(0, 8)))
    ]
    return annots, fields


def _run(annots: list[AnnotationRecord], fields: list[FieldRecord]) -> list[MatchRecord]:
    return match_annotations(annots, fields, PROFILE, SRC_DIMS, TGT_DIMS)


@PURE
@given(scene=_scene())
def test_matched_records_carry_the_target_field_page(scene) -> None:
    """5534f41: target_page is the matched field's page, never the source page."""
    annots, fields = scene
    page_of = {f.id: f.page for f in fields}
    for record in _run(annots, fields):
        if record.field_id is not None:
            assert record.target_page == page_of[record.field_id]


@PURE
@given(scene=_scene())
def test_one_result_per_annotation_in_input_order(scene) -> None:
    """da85511: len(results) == len(annotations), in input order."""
    annots, fields = scene
    assert [r.annotation_id for r in _run(annots, fields)] == [a.id for a in annots]


@PURE
@given(scene=_scene(), data=st.data())
def test_duplicate_annotation_id_raises(scene, data) -> None:
    """da85511: any repeated annotation.id raises ValueError."""
    annots, fields = scene
    clone = data.draw(st.sampled_from(annots)).model_copy(update={"page": 2})
    at = data.draw(st.integers(0, len(annots)))
    with pytest.raises(ValueError, match="Duplicate annotation id"):
        _run(annots[:at] + [clone] + annots[at:], fields)


_nonfinite_coord = st.sampled_from([math.nan, math.inf, -math.inf])
_bad_rect4 = st.lists(coord | _nonfinite_coord, min_size=4, max_size=4).filter(
    lambda r: not all(math.isfinite(v) for v in r)
)


def _same_raw_rect(got: list[float], expected: list[float]) -> bool:
    return len(got) == len(expected) and all(
        (math.isnan(a) and math.isnan(b)) or a == b for a, b in zip(got, expected)
    )


@PURE
@example(rect=[1.0, 2.0, 3.0], category="sdtm_mapping")
@example(rect=[1.0, math.nan, 3.0, 4.0], category="domain_label")
@given(
    rect=st.one_of(st.lists(coord, min_size=3, max_size=3), _bad_rect4),
    category=st.sampled_from(["sdtm_mapping", "domain_label"]),
)
def test_match_annotations_survives_three_coord_rect(rect, category) -> None:
    """7a67d10 / da85511: short or non-finite rects survive position pass unchanged."""
    out = _run([_annot("a", anchor="", rect=rect, category=category)], [_field("f")])
    assert len(out) == 1
    assert out[0].match_type == "position_only"
    assert out[0].placement_adjusted is False
    assert _same_raw_rect(out[0].target_rect, rect)


def _records(n: int) -> list[MatchRecord]:
    return [
        MatchRecord(
            annotation_id=f"a{i}", field_id=None, match_type="unmatched",
            confidence=0.0, target_rect=[0.0, 0.0, 1.0, 1.0],
        )
        for i in range(n)
    ]


@PURE
@given(n=st.integers(1, 6), rect=_box(), page=st.integers(1, 50), flag=st.booleans(), data=st.data())
def test_manual_match_is_immutable_and_keeps_flag(n, rect, page, flag, data) -> None:
    """3c18646 / 0809bc1: only the chosen record changes; inputs are left alone."""
    matches = _records(n)
    before = [m.model_dump() for m in matches]
    i = data.draw(st.integers(0, n - 1))
    out = apply_manual_match(matches, f"a{i}", "f", rect, page, placement_adjusted=flag)
    assert [m.model_dump() for m in matches] == before
    assert [m for j, m in enumerate(out) if j != i] == [m for j, m in enumerate(matches) if j != i]
    assert (out[i].field_id, out[i].target_rect, out[i].target_page) == ("f", rect, page)
    assert (out[i].match_type, out[i].status, out[i].placement_adjusted) == (
        "manual", "approved", flag,
    )


@PURE
@given(
    annot_rect=_box(200, 100),
    anchor_rect=st.none() | _box(200, 100),
    field_rect=_box(200, 100),
    anchor=words, label=words,
    page=st.integers(1, 30),
    boost=st.floats(0, 50),
    visits=st.tuples(st.sampled_from(["", "V1", "v1", "Visit V1"]), st.sampled_from(["", "V1"])),
)
def test_confirm_repair_agrees_with_placement_and_score(
    annot_rect, anchor_rect, field_rect, anchor, label, page, boost, visits
) -> None:
    """4075c5f / 0809bc1 / 3c18646 / da85511: re-pair reuses the matcher's rect and score."""
    annot = _annot(
        "a0", anchor=anchor, rect=annot_rect, anchor_rect=anchor_rect, visit=visits[0]
    )
    chosen = _field("f", page=page, label=label, rect=field_rect, visit=visits[1])
    matches = _records(3)
    out = _confirm_repair(matches, annot, chosen, [chosen], boost)
    rect, adjusted = place_annotation(annot, chosen, [chosen])
    assert compute_target_rect(annot, chosen, [chosen]) == rect
    assert out[0].target_rect == rect
    assert out[0].placement_adjusted == adjusted
    assert out[0].target_page == page
    assert out[0].confidence == min(compute_fuzzy_score(annot, chosen, boost) / 100.0, 1.0)
    assert out[1:] == matches[1:]
    assert matches == _records(3)


@PURE
@given(anchor=words, label=words, boost=st.floats(0, 200))
def test_predicted_confidence_is_case_insensitive_and_bounded(anchor, label, boost) -> None:
    """0809bc1 / da85511: score ignores case; confidence is in [0, 1] for boost >= 0."""
    annot, chosen = _annot("a", anchor=anchor, visit="V1"), _field("f", label=label, visit="V1")
    recased = _annot("a", anchor=anchor.swapcase(), visit="V1")
    assert math.isclose(
        compute_fuzzy_score(annot, chosen, boost), compute_fuzzy_score(recased, chosen, boost)
    )
    assert 0.0 <= _compute_predicted_confidence(annot, chosen, boost) <= 1.0
