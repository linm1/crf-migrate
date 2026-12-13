"""Formal Z3 SMT proofs and runtime parity tests for core invariants.

Each Z3 proof asserts the NEGATION of an invariant over symbolic reals/ints/bools
and verifies ``solver.check() == z3.unsat`` (exhaustive over all inputs).
"""
from __future__ import annotations

from pathlib import Path

import fitz
from hypothesis import assume, example, given, settings, strategies as st
import pytest
import z3

from src.arrow_geometry import (
    apply_offset_to_box,
    classify_endpoints,
    edge_midpoint_from_direction,
    hybrid_endpoint_placement,
    relative_offset_on_box,
    snap_to_nearest_box_edge,
)
from src.matcher import _clamp_to_page
from src.models import AnnotationRecord, MatchRecord, StyleInfo
from src.profile_models import ClassificationRule, Profile, ProfileMeta, RuleCondition
from src.writer import write_annotations


def _assert_unsat(solver: z3.Solver, label: str) -> None:
    result = solver.check()
    if result != z3.unsat:
        model = solver.model() if result == z3.sat else None
        pytest.fail(f"Z3 invariant {label} falsified (result={result}): {model}")


# ---------------------------------------------------------------------------
# 1. Shift-clamp containment, dimension preservation, and idempotence
# ---------------------------------------------------------------------------

def _z3_shift_clamp_1d(a: z3.ArithRef, b: z3.ArithRef, limit: z3.ArithRef) -> tuple[z3.ArithRef, z3.ArithRef]:
    """Shift-then-clamp [a, b] into [0, limit] while preserving span when b - a <= limit."""
    span = b - a
    out_a = z3.If(
        span >= limit,
        z3.RealVal(0),
        z3.If(a < 0, z3.RealVal(0), z3.If(b > limit, limit - span, a)),
    )
    out_b = z3.If(
        span >= limit,
        limit,
        z3.If(a < 0, span, z3.If(b > limit, limit, b)),
    )
    return out_a, out_b


def test_z3_shift_clamp_containment_idempotence_and_non_emptiness():
    x0, y0, x1, y1, w, h = z3.Reals("x0 y0 x1 y1 W H")
    pre = z3.And(w > 0, h > 0, x1 > x0, y1 > y0)

    cx0, cx1 = _z3_shift_clamp_1d(x0, x1, w)
    cy0, cy1 = _z3_shift_clamp_1d(y0, y1, h)

    ccx0, ccx1 = _z3_shift_clamp_1d(cx0, cx1, w)
    ccy0, ccy1 = _z3_shift_clamp_1d(cy0, cy1, h)

    containment_and_non_empty = z3.And(
        0 <= cx0, cx0 < cx1, cx1 <= w,
        0 <= cy0, cy0 < cy1, cy1 <= h,
    )
    dim_preserved = z3.And(
        z3.Implies(x1 - x0 <= w, cx1 - cx0 == x1 - x0),
        z3.Implies(y1 - y0 <= h, cy1 - cy0 == y1 - y0),
    )
    idempotent = z3.And(ccx0 == cx0, ccx1 == cx1, ccy0 == cy0, ccy1 == cy1)

    s = z3.Solver()
    s.add(pre)
    s.add(z3.Not(z3.And(containment_and_non_empty, dim_preserved, idempotent)))
    _assert_unsat(s, "shift_clamp")


# ---------------------------------------------------------------------------
# 2. snap_to_nearest_box_edge: boundary, idempotence, minimal squared distance
# ---------------------------------------------------------------------------

def _on_box_edge(
    px: z3.ArithRef,
    py: z3.ArithRef,
    x0: z3.ArithRef,
    y0: z3.ArithRef,
    x1: z3.ArithRef,
    y1: z3.ArithRef,
) -> z3.BoolRef:
    return z3.Or(
        z3.And(px == x0, y0 <= py, py <= y1),
        z3.And(px == x1, y0 <= py, py <= y1),
        z3.And(py == y0, x0 <= px, px <= x1),
        z3.And(py == y1, x0 <= px, px <= x1),
    )


def test_z3_snap_to_nearest_box_edge_boundary_idempotent_minimal():
    x, y, x0, y0, x1, y1 = z3.Reals("x y x0 y0 x1 y1")
    pre = z3.And(x0 <= x1, y0 <= y1)

    x_regions = [(x < x0, x0), (z3.And(x0 <= x, x <= x1), x), (x > x1, x1)]
    y_regions = [(y < y0, y0), (z3.And(y0 <= y, y <= y1), y), (y > y1, y1)]

    # Verify the 3x3 clamp partition is exhaustive over all reals.
    s_cov = z3.Solver()
    s_cov.add(pre)
    s_cov.add(z3.Not(z3.And(
        z3.Or(*[xr[0] for xr in x_regions]),
        z3.Or(*[yr[0] for yr in y_regions]),
    )))
    _assert_unsat(s_cov, "snap_clamp_partition_exhaustive")

    # Lemma 1: across all 3x3 clamp regions and all 4 min-candidate branches,
    # output lies on a box edge and minimizes squared distance.
    for x_cond, cx_val in x_regions:
        for y_cond, cy_val in y_regions:
            cands = [(x0, cy_val), (x1, cy_val), (cx_val, y0), (cx_val, y1)]
            dists = [(pt[0] - x) ** 2 + (pt[1] - y) ** 2 for pt in cands]
            for k, ((sx, sy), dk) in enumerate(zip(cands, dists)):
                s = z3.Solver()
                s.add(pre, x_cond, y_cond)
                for j, dj in enumerate(dists):
                    if j < k:
                        s.add(dk < dj)
                    elif j > k:
                        s.add(dk <= dj)
                minimal = z3.And(*[dk <= d for d in dists])
                s.add(z3.Not(z3.And(_on_box_edge(sx, sy, x0, y0, x1, y1), minimal)))
                _assert_unsat(s, f"snap_boundary_minimal_k{k}")

    # Lemma 2: any point already on an edge is fixed by snap -> idempotence.
    px, py = z3.Reals("px py")
    edge_cases = [
        z3.And(px == x0, y0 <= py, py <= y1),
        z3.And(px == x1, y0 <= py, py <= y1),
        z3.And(py == y0, x0 <= px, px <= x1),
        z3.And(py == y1, x0 <= px, px <= x1),
    ]
    for edge_cond in edge_cases:
        cands = [(x0, py), (x1, py), (px, y0), (px, y1)]
        dists = [(pt[0] - px) ** 2 + (pt[1] - py) ** 2 for pt in cands]
        for k, ((sx2, sy2), dk) in enumerate(zip(cands, dists)):
            s = z3.Solver()
            s.add(pre, edge_cond)
            for j, dj in enumerate(dists):
                if j < k:
                    s.add(dk < dj)
                elif j > k:
                    s.add(dk <= dj)
            s.add(z3.Not(z3.And(sx2 == px, sy2 == py)))
            _assert_unsat(s, f"snap_idempotent_k{k}")


# ---------------------------------------------------------------------------
# 3. relative_offset_on_box / apply_offset_to_box round-trip inverse
# ---------------------------------------------------------------------------

def test_z3_relative_offset_roundtrip_inverse():
    x, y, x0, y0, x1, y1 = z3.Reals("x y x0 y0 x1 y1")
    pre = z3.And(x1 > x0, y1 > y0)

    w = x1 - x0
    h = y1 - y0
    ox = (x - x0) / w
    oy = (y - y0) / h
    rx = x0 + ox * w
    ry = y0 + oy * h

    s = z3.Solver()
    s.add(pre)
    s.add(z3.Not(z3.And(rx == x, ry == y)))
    _assert_unsat(s, "relative_offset_roundtrip")


# ---------------------------------------------------------------------------
# 4. edge_midpoint_from_direction: strictly outward and facing other_endpoint
# ---------------------------------------------------------------------------

def test_z3_edge_midpoint_outward_and_facing():
    ox, oy, x0, y0, x1, y1, off = z3.Reals("ox oy x0 y0 x1 y1 off")
    pre = z3.And(x1 > x0, y1 > y0, off > 0)

    cx = (x0 + x1) / 2
    cy = (y0 + y1) / 2
    w = x1 - x0
    h = y1 - y0

    dx0 = cx - ox
    dy0 = cy - oy
    at_center = z3.And(dx0 == 0, dy0 == 0)
    dx = z3.If(at_center, z3.RealVal(0), dx0)
    dy = z3.If(at_center, z3.RealVal(-1), dy0)

    adx = z3.If(dx >= 0, dx, -dx)
    ady = z3.If(dy >= 0, dy, -dy)
    choose_lr = z3.And(h > 0, w > 0, adx * h > ady * w)

    rx = z3.If(choose_lr, z3.If(dx > 0, x0 - off, x1 + off), cx)
    ry = z3.If(choose_lr, cy, z3.If(dy > 0, y0 - off, y1 + off))

    strictly_outside = z3.Or(rx < x0, rx > x1, ry < y0, ry > y1)
    on_outward_midpoint = z3.Or(
        z3.And(rx == x0 - off, ry == cy),
        z3.And(rx == x1 + off, ry == cy),
        z3.And(rx == cx, ry == y0 - off),
        z3.And(rx == cx, ry == y1 + off),
    )
    facing = z3.Implies(
        z3.Not(at_center),
        z3.And(
            z3.Implies(rx == x0 - off, ox < cx),
            z3.Implies(rx == x1 + off, ox > cx),
            z3.Implies(ry == y0 - off, oy < cy),
            z3.Implies(ry == y1 + off, oy > cy),
        ),
    )

    s = z3.Solver()
    s.add(pre)
    s.add(z3.Not(z3.And(strictly_outside, on_outward_midpoint, facing)))
    _assert_unsat(s, "edge_midpoint_outward_and_facing")


# ---------------------------------------------------------------------------
# 5. hybrid_endpoint_placement: size_ok implies strictly positive dimensions
# ---------------------------------------------------------------------------

def test_z3_hybrid_endpoint_placement_no_zero_div():
    sx0, sy0, sx1, sy1, tx0, ty0, tx1, ty1, tol = z3.Reals(
        "sx0 sy0 sx1 sy1 tx0 ty0 tx1 ty1 tol"
    )
    sw = sx1 - sx0
    sh = sy1 - sy0
    tw = tx1 - tx0
    th = ty1 - ty0

    size_ok = z3.If(
        z3.And(sw > 0, sh > 0, tw > 0, th > 0),
        z3.And(
            (1 - tol) <= tw / sw, tw / sw <= (1 + tol),
            (1 - tol) <= th / sh, th / sh <= (1 + tol),
        ),
        z3.BoolVal(False),
    )

    s = z3.Solver()
    s.add(z3.Not(z3.Implies(size_ok, z3.And(sw > 0, sh > 0, tw > 0, th > 0))))
    _assert_unsat(s, "hybrid_no_zero_div")


# ---------------------------------------------------------------------------
# 6. classify_endpoints: totality, mutual exclusion, and swap equivariance
# ---------------------------------------------------------------------------

_SKIP_NONE = 0
_SKIP_NEITHER = 1
_SKIP_SAME = 2
_SKIP_TIE = 3


def _z3_classify(
    le0: z3.ArithRef,
    le1: z3.ArithRef,
    has0: z3.BoolRef,
    has1: z3.BoolRef,
    id0: z3.ArithRef,
    id1: z3.ArithRef,
    d0: z3.ArithRef,
    d1: z3.ArithRef,
    tie_eps: z3.ArithRef,
) -> tuple[z3.ArithRef, z3.ArithRef, z3.ArithRef, z3.ArithRef, z3.ArithRef]:
    both_zero = z3.And(le0 == 0, le1 == 0)
    both_nonzero = z3.And(le0 != 0, le1 != 0)
    single_arrow = z3.Not(z3.Or(both_zero, both_nonzero))

    abs_diff = z3.If(d0 >= d1, d0 - d1, d1 - d0)

    # Single nonzero line_end branch
    single_head = z3.If(le0 != 0, z3.IntVal(0), z3.IntVal(1))
    single_tail = z3.If(le0 != 0, z3.IntVal(1), z3.IntVal(0))
    single_tle = z3.If(le0 != 0, le1, le0)
    single_hle = z3.If(le0 != 0, le0, le1)

    # Proximity branch (both_zero or both_nonzero)
    neither = z3.And(z3.Not(has0), z3.Not(has1))
    both_near = z3.And(has0, has1)
    same_annot = z3.And(both_near, id0 == id1)
    is_tie = z3.And(both_near, id0 != id1, abs_diff <= tie_eps)
    v0_closer = z3.Or(z3.And(both_near, id0 != id1, abs_diff > tie_eps, d0 < d1), z3.And(has0, z3.Not(has1)))

    prox_skip = z3.If(
        neither,
        z3.IntVal(_SKIP_NEITHER),
        z3.If(same_annot, z3.IntVal(_SKIP_SAME), z3.If(is_tie, z3.IntVal(_SKIP_TIE), z3.IntVal(_SKIP_NONE))),
    )
    prox_skipped = prox_skip != _SKIP_NONE
    prox_head = z3.If(prox_skipped, z3.IntVal(-1), z3.If(v0_closer, z3.IntVal(1), z3.IntVal(0)))
    prox_tail = z3.If(prox_skipped, z3.IntVal(-1), z3.If(v0_closer, z3.IntVal(0), z3.IntVal(1)))
    prox_tle = z3.If(prox_skipped, z3.IntVal(0), z3.If(v0_closer, le0, le1))
    prox_hle = z3.If(prox_skipped, z3.IntVal(0), z3.If(v0_closer, le1, le0))

    head = z3.If(single_arrow, single_head, prox_head)
    tail = z3.If(single_arrow, single_tail, prox_tail)
    tle = z3.If(single_arrow, single_tle, prox_tle)
    hle = z3.If(single_arrow, single_hle, prox_hle)
    skip = z3.If(single_arrow, z3.IntVal(_SKIP_NONE), prox_skip)
    return head, tail, tle, hle, skip


def test_z3_classify_endpoints_totality_mutual_exclusion_and_swap_equivariance():
    le0, le1, id0, id1 = z3.Ints("le0 le1 id0 id1")
    has0, has1 = z3.Bools("has0 has1")
    d0, d1, tie_eps = z3.Reals("d0 d1 tie_eps")

    pre = z3.And(d0 >= 0, d1 >= 0, tie_eps >= 0)

    h, t, tle, hle, skip = _z3_classify(le0, le1, has0, has1, id0, id1, d0, d1, tie_eps)
    hs, ts, tles, hles, skips = _z3_classify(le1, le0, has1, has0, id1, id0, d1, d0, tie_eps)

    totality_and_exclusion = z3.And(
        (skip == _SKIP_NONE) == z3.Or(z3.And(h == 0, t == 1), z3.And(h == 1, t == 0)),
        z3.Implies(skip != _SKIP_NONE, z3.And(h == -1, t == -1)),
    )
    swap_equivariance = z3.And(
        skips == skip,
        tles == tle,
        hles == hle,
        z3.Implies(skip == _SKIP_NONE, z3.And(hs == 1 - h, ts == 1 - t)),
    )

    s = z3.Solver()
    s.add(pre)
    s.add(z3.Not(z3.And(totality_and_exclusion, swap_equivariance)))
    _assert_unsat(s, "classify_endpoints")


# ---------------------------------------------------------------------------
# 7. _rect_scale_mismatch soundness
# ---------------------------------------------------------------------------

def test_z3_rect_scale_mismatch_soundness():
    sx0, sy0, sx1, sy1, tx0, ty0, tx1, ty1, tol = z3.Reals(
        "sx0 sy0 sx1 sy1 tx0 ty0 tx1 ty1 tol"
    )
    pre = tol >= 0
    sw = sx1 - sx0
    sh = sy1 - sy0
    tw = tx1 - tx0
    th = ty1 - ty0

    mismatch = z3.If(
        z3.Or(sw <= 0, sh <= 0),
        z3.BoolVal(True),
        z3.Or(
            (tw / sw - 1) > tol,
            (tw / sw - 1) < -tol,
            (th / sh - 1) > tol,
            (th / sh - 1) < -tol,
        ),
    )

    degenerate_rejected = z3.Implies(z3.Or(sw <= 0, sh <= 0), mismatch == z3.BoolVal(True))
    positive_iff = z3.Implies(
        z3.And(sw > 0, sh > 0),
        (mismatch == z3.BoolVal(False))
        == z3.And(
            -tol <= tw / sw - 1, tw / sw - 1 <= tol,
            -tol <= th / sh - 1, th / sh - 1 <= tol,
        ),
    )

    s = z3.Solver()
    s.add(pre)
    s.add(z3.Not(z3.And(degenerate_rejected, positive_iff)))
    _assert_unsat(s, "rect_scale_mismatch")


# ---------------------------------------------------------------------------
# 8. Writer QC conservation: written + skipped == total_matches
# ---------------------------------------------------------------------------

def test_z3_writer_qc_conservation():
    """Unbounded inductive Z3 proof of QC conservation: written + skipped == total_matches
    and invalid_rect <= skipped for any n >= 0 across all 5 write_annotations branches."""
    # Base case: n = 0
    w0, sk0, inv0 = z3.Ints("w0 sk0 inv0")
    s_base = z3.Solver()
    s_base.add(w0 == 0, sk0 == 0, inv0 == 0)
    s_base.add(z3.Not(z3.And(w0 + sk0 == 0, inv0 <= sk0, w0 >= 0, sk0 >= 0, inv0 >= 0)))
    _assert_unsat(s_base, "writer_qc_conservation_base")

    # Inductive step: for arbitrary n >= 0 holding invariant, adding one match preserves it
    n, w, sk, inv = z3.Ints("n w sk inv")
    approved, annot_found, valid_page, valid_rect = z3.Bools(
        "approved annot_found valid_page valid_rect"
    )

    dw = z3.If(
        z3.Not(approved),
        z3.IntVal(0),
        z3.If(
            z3.Not(annot_found),
            z3.IntVal(0),
            z3.If(
                z3.Not(valid_page),
                z3.IntVal(0),
                z3.If(z3.Not(valid_rect), z3.IntVal(0), z3.IntVal(1)),
            ),
        ),
    )
    ds = z3.If(
        z3.Not(approved),
        z3.IntVal(1),
        z3.If(
            z3.Not(annot_found),
            z3.IntVal(1),
            z3.If(
                z3.Not(valid_page),
                z3.IntVal(1),
                z3.If(z3.Not(valid_rect), z3.IntVal(1), z3.IntVal(0)),
            ),
        ),
    )
    di = z3.If(
        z3.And(approved, annot_found, valid_page, z3.Not(valid_rect)),
        z3.IntVal(1),
        z3.IntVal(0),
    )

    w_next = w + dw
    sk_next = sk + ds
    inv_next = inv + di

    pre = z3.And(n >= 0, w >= 0, sk >= 0, inv >= 0, w + sk == n, inv <= sk)
    step_invariant = z3.And(
        dw + ds == 1,
        w_next + sk_next == n + 1,
        inv_next <= sk_next,
        w_next >= 0,
        sk_next >= 0,
        inv_next >= 0,
    )

    s_step = z3.Solver()
    s_step.add(pre)
    s_step.add(z3.Not(step_invariant))
    _assert_unsat(s_step, "writer_qc_conservation_inductive_step")


# ---------------------------------------------------------------------------
# Runtime parity checks (src.arrow_geometry.* and src.writer.write_annotations)
# ---------------------------------------------------------------------------

def test_runtime_parity_arrow_geometry():
    # snap_to_nearest_box_edge boundary, squared-distance minimality, idempotence
    box = (10.0, 20.0, 110.0, 70.0)
    for px, py in [
        (0.0, 0.0),
        (25.0, 25.0),
        (50.0, 45.0),
        (95.0, 65.0),
        (200.0, 60.0),
        (10.0, 70.0),
    ]:
        pt = (px, py)
        snapped = snap_to_nearest_box_edge(pt, box)
        assert snap_to_nearest_box_edge(snapped, box) == snapped
        sx, sy = snapped
        assert (
            (sx == box[0] and box[1] <= sy <= box[3])
            or (sx == box[2] and box[1] <= sy <= box[3])
            or (sy == box[1] and box[0] <= sx <= box[2])
            or (sy == box[3] and box[0] <= sx <= box[2])
        )
        cx = max(box[0], min(px, box[2]))
        cy = max(box[1], min(py, box[3]))
        edge_projections = [
            (box[0], cy),
            (box[2], cy),
            (cx, box[1]),
            (cx, box[3]),
        ]
        min_d2 = min((ex - px) ** 2 + (ey - py) ** 2 for ex, ey in edge_projections)
        assert (sx - px) ** 2 + (sy - py) ** 2 <= min_d2 + 1e-12

    # relative_offset_on_box / apply_offset_to_box round-trip
    for pt in [(10.0, 20.0), (60.0, 45.0), (150.0, -5.0)]:
        recovered = apply_offset_to_box(relative_offset_on_box(pt, box), box)
        assert recovered == pytest.approx(pt)

    # edge_midpoint_from_direction exact facing edge + outward offset
    expected_midpoints = [
        ((0.0, 45.0), (9.0, 45.0)),     # left
        ((200.0, 45.0), (111.0, 45.0)), # right
        ((60.0, 0.0), (60.0, 19.0)),    # top
        ((60.0, 200.0), (60.0, 71.0)),  # bottom
        ((60.0, 45.0), (60.0, 71.0)),   # coincident center -> bottom fallback
    ]
    for other, expected in expected_midpoints:
        rx, ry = edge_midpoint_from_direction(other, box, outward_offset=1.0)
        assert (rx, ry) == expected
        assert rx < box[0] or rx > box[2] or ry < box[1] or ry > box[3]

    # hybrid_endpoint_placement no ZeroDivisionError on degenerate boxes
    assert hybrid_endpoint_placement((10.0, 10.0, 10.0, 30.0), (10.0, 20.0), (0.0, 0.0, 1.0, 20.0), (-20.0, 10.0)) == (-1.0, 10.0)

    # classify_endpoints swap equivariance
    r1 = classify_endpoints((0, 0), ("a1", 2.0), ("a2", 9.0), 12.0, 0.5)
    r2 = classify_endpoints((0, 0), ("a2", 9.0), ("a1", 2.0), 12.0, 0.5)
    assert r1.skip_reason is None and r2.skip_reason is None
    assert r1.head_index == 1 - r2.head_index
    assert r1.tail_index == 1 - r2.tail_index
    assert (r1.tail_line_end, r1.head_line_end) == (r2.tail_line_end, r2.head_line_end)


def test_runtime_parity_writer_qc_conservation(tmp_path: Path):
    target = tmp_path / "target.pdf"
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.save(str(target))
    doc.close()

    profile = Profile(
        meta=ProfileMeta(name="test"),
        domain_codes=["DM"],
        classification_rules=[
            ClassificationRule(conditions=RuleCondition(fallback=True), category="sdtm_mapping")
        ],
    )
    annots = [
        AnnotationRecord(
            id="a-ok", page=1, content="OK", domain="DM", category="sdtm_mapping",
            matched_rule="r", rect=[0, 0, 50, 20], style=StyleInfo(),
        ),
        AnnotationRecord(
            id="a-inv", page=1, content="INV", domain="DM", category="sdtm_mapping",
            matched_rule="r", rect=[0, 0, 50, 20], style=StyleInfo(),
        ),
        AnnotationRecord(
            id="a-badpg0", page=1, content="PG0", domain="DM", category="sdtm_mapping",
            matched_rule="r", rect=[0, 0, 50, 20], style=StyleInfo(),
        ),
        AnnotationRecord(
            id="a-badpg99", page=1, content="PG99", domain="DM", category="sdtm_mapping",
            matched_rule="r", rect=[0, 0, 50, 20], style=StyleInfo(),
        ),
    ]
    matches = [
        MatchRecord(
            annotation_id="a-ok", field_id="f1", match_type="exact", confidence=1.0,
            target_rect=[50, 50, 150, 70], target_page=1, status="approved",
        ),
        MatchRecord(
            annotation_id="a-inv", field_id="f2", match_type="exact", confidence=1.0,
            target_rect=[100, 50, 100, 70], target_page=1, status="approved",
        ),
        MatchRecord(
            annotation_id="a-missing", field_id="f3", match_type="exact", confidence=1.0,
            target_rect=[50, 90, 150, 110], target_page=1, status="approved",
        ),
        MatchRecord(
            annotation_id="a-badpg0", field_id="f5", match_type="exact", confidence=1.0,
            target_rect=[50, 150, 150, 170], target_page=0, status="approved",
        ),
        MatchRecord(
            annotation_id="a-badpg99", field_id="f6", match_type="exact", confidence=1.0,
            target_rect=[50, 180, 150, 200], target_page=99, status="approved",
        ),
        MatchRecord(
            annotation_id="a-pending", field_id="f4", match_type="unmatched", confidence=0.0,
            target_rect=[50, 120, 150, 140], target_page=1, status="pending",
        ),
    ]
    out = tmp_path / "out.pdf"
    report = write_annotations(target, out, matches, annots, profile)

    assert report["total_matches"] == 6
    assert report["written"] == 1
    assert report["skipped"] == 5
    assert report["written"] + report["skipped"] == report["total_matches"]
    assert report["invalid_rect_ids"] == ["a-inv"]


@settings(max_examples=200, deadline=None)
@example(page_w=1.0000000000000002, page_h=100.0, x0=16.0, y0=10.0, w=1.0000000000000004, h=10.0)
@given(
    page_w=st.floats(min_value=1.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
    page_h=st.floats(min_value=1.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
    x0=st.floats(min_value=-1000.0, max_value=3000.0, allow_nan=False, allow_infinity=False),
    y0=st.floats(min_value=-1000.0, max_value=3000.0, allow_nan=False, allow_infinity=False),
    w=st.floats(min_value=0.01, max_value=2500.0, allow_nan=False, allow_infinity=False),
    h=st.floats(min_value=0.01, max_value=2500.0, allow_nan=False, allow_infinity=False),
)
def test_clamp_to_page_matches_z3_shift_spec(
    page_w: float,
    page_h: float,
    x0: float,
    y0: float,
    w: float,
    h: float,
) -> None:
    rect = [x0, y0, x0 + w, y0 + h]
    actual_w = rect[2] - rect[0]
    actual_h = rect[3] - rect[1]
    assume(actual_w > 0.0 and actual_h > 0.0)

    clamped, _ = _clamp_to_page(rect, page_w, page_h)
    assert 0.0 <= clamped[0] < clamped[2] <= page_w
    assert 0.0 <= clamped[1] < clamped[3] <= page_h
    if actual_w < page_w:
        assert clamped[2] - clamped[0] == pytest.approx(actual_w, abs=1e-9)
    else:
        assert clamped[0] == 0.0 and clamped[2] == page_w
    if actual_h < page_h:
        assert clamped[3] - clamped[1] == pytest.approx(actual_h, abs=1e-9)
    else:
        assert clamped[1] == 0.0 and clamped[3] == page_h
    assert _clamp_to_page(clamped, page_w, page_h) == (clamped, False)

