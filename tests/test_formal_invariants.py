"""Formal Z3 SMT invariant proofs (I1-I18) and counterexamples (CE-1 to CE-16)."""
from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import fitz
import pytest
import z3

from src.arrow_geometry import (
    classify_endpoints,
    hybrid_endpoint_placement,
    is_duplicate_arrow,
)
from src.csv_handler import export_annotations_csv, import_annotations_csv
from src.extractor import _dedup_annotations, _dedup_arrows, _nearest_text_block_to_point, _rects_highly_overlap
from src.matcher import (
    _compute_scaled_rect,
    _exact_pass,
    _resolve_transformed_proximity,
)
from src.models import AnnotationRecord, ArrowRecord, ArrowStyle, FieldRecord, MatchRecord, StyleInfo
from src.pdf_utils import build_form_clusters_from_toc
from src.profile_loader import _resolve_inheritance
from src.profile_models import ClassificationRule, Profile, ProfileMeta, RuleCondition
from src.rule_engine import RuleEngine, TextBlock
from src.writer import _write_rc_ds, write_annotations


def _zmax(a, b):
    return z3.If(a >= b, a, b)


def _zmin(a, b):
    return z3.If(a <= b, a, b)


def _zabs(a):
    return z3.If(a >= 0, a, -a)


def _prove(solver: z3.Solver, bad_formula, label: str) -> None:
    solver.push()
    solver.add(bad_formula)
    res = solver.check()
    model = solver.model() if res == z3.sat else None
    solver.pop()
    assert res == z3.unsat, f"Proof {label} failed; counterexample: {model}"


# ---------------------------------------------------------------------------
# Formal Z3 Proofs (I1-I18)
# ---------------------------------------------------------------------------

def test_i01_clamp_to_page_containment_idempotence_optimality():
    x, y, x0, y0, x1, y1, ux, uy = z3.Reals("x y x0 y0 x1 y1 ux uy")
    cx, cy = _zmax(x0, _zmin(x1, x)), _zmax(y0, _zmin(y1, y))
    s = z3.Solver()
    s.add(x0 <= x1, y0 <= y1)
    _prove(s, z3.Not(z3.And(x0 <= cx, cx <= x1, y0 <= cy, cy <= y1)), "I1 containment")
    _prove(s, z3.Not(z3.And(_zmax(x0, _zmin(x1, cx)) == cx, _zmax(y0, _zmin(y1, cy)) == cy)), "I1 idempotence")
    s.add(x0 <= ux, ux <= x1, y0 <= uy, uy <= y1)
    _prove(s, (ux - x) ** 2 + (uy - y) ** 2 < (cx - x) ** 2 + (cy - y) ** 2, "I1 optimality")


def test_i02_snap_to_nearest_box_edge_boundary_and_optimality():
    # Lemma 1: Euclidean squared distance properties (2 real variables).
    u, v = z3.Reals("u v")
    s0 = z3.Solver()
    _prove(s0, u ** 2 + v ** 2 < 0, "I2 sum-of-squares nonnegativity")
    _prove(s0, (u ** 2 + v ** 2 == 0) != z3.And(u == 0, v == 0), "I2 zero distance iff equal")

    # Lemma 2: Argmin, boundary containment, and exact boundary idempotence (pure LRA).
    x, y, x0, y0, x1, y1, qx, qy, cx, cy = z3.Reals("x y x0 y0 x1 y1 qx qy cx cy")
    ds = list(z3.Reals("d0 d1 d2 d3"))
    cands = [(x0, cy), (x1, cy), (cx, y0), (cx, y1)]
    best = ds[0]
    sx, sy = cands[0]
    for (px, py), di in zip(cands[1:], ds[1:]):
        take = di < best
        sx, sy, best = z3.If(take, px, sx), z3.If(take, py, sy), z3.If(take, di, best)

    sl = z3.Solver()
    sl.add(
        x0 <= x1, y0 <= y1,
        cx == _zmax(x0, _zmin(x1, x)),
        cy == _zmax(y0, _zmin(y1, y)),
        *(di >= 0 for di in ds),
        *((di == 0) == z3.And(px == x, py == y) for (px, py), di in zip(cands, ds)),
    )
    on_edge = z3.Or(
        z3.And(z3.Or(sx == x0, sx == x1), y0 <= sy, sy <= y1),
        z3.And(z3.Or(sy == y0, sy == y1), x0 <= sx, sx <= x1),
    )
    winner_matches = z3.Or(*(z3.And(sx == px, sy == py, best == di) for (px, py), di in zip(cands, ds)))
    _prove(sl, z3.Or(*(best > di for di in ds)), "I2 optimality across 4 candidates")
    _prove(sl, z3.Not(on_edge), "I2 snapped point lies on boundary")
    _prove(sl, z3.Not(winner_matches), "I2 winner matches candidate distance")
    xy_on_edge = z3.Or(
        z3.And(z3.Or(x == x0, x == x1), y0 <= y, y <= y1),
        z3.And(z3.Or(y == y0, y == y1), x0 <= x, x <= x1),
    )
    _prove(sl, z3.And(xy_on_edge, z3.Or(best != 0, sx != x, sy != y)), "I2 exact boundary idempotence")

    # Lemma 3: Global continuum optimality on each of the 4 edges (dist(q) >= dist(cand_i) >= best).
    q_edges = [
        ("left", z3.And(qx == x0, y0 <= qy, qy <= y1), cands[0]),
        ("right", z3.And(qx == x1, y0 <= qy, qy <= y1), cands[1]),
        ("top", z3.And(qy == y0, x0 <= qx, qx <= x1), cands[2]),
        ("bottom", z3.And(qy == y1, x0 <= qx, qx <= x1), cands[3]),
    ]
    for name, qec, (px, py) in q_edges:
        se = z3.Solver()
        se.add(x0 <= x1, y0 <= y1, cx == _zmax(x0, _zmin(x1, x)), cy == _zmax(y0, _zmin(y1, y)), qec)
        _prove(se, (qx - x) ** 2 + (qy - y) ** 2 < (px - x) ** 2 + (py - y) ** 2, f"I2 continuum optimality ({name})")


def test_i03_relative_offset_apply_inverse_bijection():
    x, y, x0, y0, x1, y1 = z3.Reals("x y x0 y0 x1 y1")
    w, h = x1 - x0, y1 - y0
    ox, oy = (x - x0) / w, (y - y0) / h
    s = z3.Solver()
    s.add(x1 > x0, y1 > y0)
    _prove(s, z3.Or(x0 + ox * w != x, y0 + oy * h != y), "I3 bijection")
    u, v = z3.Reals("u v")
    back = z3.Solver()
    back.add(x1 > x0, y1 > y0)
    _prove(back, z3.Or((x0 + u * w - x0) / w != u, (y0 + v * h - y0) / h != v), "I3 reverse")


def test_i04_edge_midpoint_strict_exteriority_and_offset():
    x0, y0, x1, y1, ox, oy, off = z3.Reals("x0 y0 x1 y1 ox oy off")
    bw, bh = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx_raw, dy_raw = cx - ox, cy - oy
    dx = z3.If(z3.And(dx_raw == 0, dy_raw == 0), 0, dx_raw)
    dy = z3.If(z3.And(dx_raw == 0, dy_raw == 0), -1, dy_raw)
    horiz = z3.And(bh > 0, bw > 0, _zabs(dx) * bh > _zabs(dy) * bw)
    rx = z3.If(horiz, z3.If(dx > 0, x0 - off, x1 + off), cx)
    ry = z3.If(horiz, cy, z3.If(dy > 0, y0 - off, y1 + off))
    outside_with_off = z3.Or(
        z3.And(rx == x0 - off, ry == cy, rx < x0),
        z3.And(rx == x1 + off, ry == cy, rx > x1),
        z3.And(ry == y0 - off, rx == cx, ry < y0),
        z3.And(ry == y1 + off, rx == cx, ry > y1),
    )
    s = z3.Solver()
    s.add(x1 > x0, y1 > y0, off > 0)
    _prove(s, z3.Not(outside_with_off), "I4 strict exteriority")


def _z3_classify(le0, le1, h0, d0, id0, h1, d1, id1, eps):
    asym = (le0 == 0) != (le1 == 0)
    both_none = z3.And(z3.Not(h0), z3.Not(h1))
    both_some = z3.And(h0, h1)
    head = z3.If(
        asym, z3.If(le0 != 0, 0, 1),
        z3.If(
            both_none, -1,
            z3.If(
                both_some,
                z3.If(z3.Or(id0 == id1, _zabs(d0 - d1) <= eps), -1, z3.If(d0 < d1, 1, 0)),
                z3.If(h0, 1, 0),
            ),
        ),
    )
    tail = z3.If(head == -1, -1, 1 - head)
    tle = z3.If(tail == 0, le0, z3.If(tail == 1, le1, 0))
    hle = z3.If(head == 0, le0, z3.If(head == 1, le1, 0))
    return head, tail, tle, hle


def test_i05_classify_endpoints_totality_conservation_equivariance():
    le0, le1, id0, id1 = z3.Ints("le0 le1 id0 id1")
    h0, h1 = z3.Bools("h0 h1")
    d0, d1, eps = z3.Reals("d0 d1 eps")
    s = z3.Solver()
    s.add(d0 >= 0, d1 >= 0, eps >= 0)
    hd, tl, tle, hle = _z3_classify(le0, le1, h0, d0, id0, h1, d1, id1, eps)
    shd, stl, stle, shle = _z3_classify(le1, le0, h1, d1, id1, h0, d0, id0, eps)
    _prove(s, z3.Not(z3.Or(z3.And(hd == -1, tl == -1), z3.And(z3.Or(hd == 0, hd == 1), tl == 1 - hd))), "I5 totality")
    _prove(s, z3.And(hd != -1, z3.Or(tle != z3.If(tl == 0, le0, le1), hle != z3.If(hd == 0, le0, le1))), "I5 conservation")
    _prove(s, z3.Or(z3.And(hd == -1, shd != -1), z3.And(hd != -1, z3.Or(shd != 1 - hd, stle != tle, shle != hle))), "I5 swap equivariance")


def test_i06_is_duplicate_arrow_reflexive_and_symmetric():
    ax0, ay0, ax1, ay1, bx0, by0, bx1, by1, tol = z3.Reals("ax0 ay0 ax1 ay1 bx0 by0 bx1 by1 tol")
    ale0, ale1, ble0, ble1, pa, pb, ca, cb = z3.Ints("ale0 ale1 ble0 ble1 pa pb ca cb")

    def dup(p1, p2, c1, c2, x0, y0, x1, y1, u0, v0, u1, v1, l0, l1, m0, m1):
        cl = lambda px, py, qx, qy: z3.And(_zabs(px - qx) <= tol, _zabs(py - qy) <= tol)
        return z3.And(p1 == p2, c1 == c2, z3.Or(
            z3.And(cl(x0, y0, u0, v0), cl(x1, y1, u1, v1), l0 == m0, l1 == m1),
            z3.And(cl(x0, y0, u1, v1), cl(x1, y1, u0, v0), l0 == m1, l1 == m0),
        ))

    s = z3.Solver()
    s.add(tol >= 0)
    _prove(s, z3.Not(dup(pa, pa, ca, ca, ax0, ay0, ax1, ay1, ax0, ay0, ax1, ay1, ale0, ale1, ale0, ale1)), "I6 reflexivity")
    _prove(s, dup(pa, pb, ca, cb, ax0, ay0, ax1, ay1, bx0, by0, bx1, by1, ale0, ale1, ble0, ble1) !=
              dup(pb, pa, cb, ca, bx0, by0, bx1, by1, ax0, ay0, ax1, ay1, ble0, ble1, ale0, ale1), "I6 symmetry")


def test_i07_find_nearest_vert_dist_properties():
    y0, y1, b0, b1 = z3.Reals("y0 y1 b0 b1")
    vd = _zmax(0, _zmax(y0, b0) - _zmin(y1, b1))
    vd_rev = _zmax(0, _zmax(b0, y0) - _zmin(b1, y1))
    s = z3.Solver()
    s.add(y0 <= y1, b0 <= b1)
    _prove(s, z3.Or(vd < 0, vd != vd_rev), "I7 nonneg/sym")
    _prove(s, (vd == 0) != z3.And(y0 <= b1, b0 <= y1), "I7 zero iff overlap")


def test_i08_apply_anchor_offset_preserves_dimensions_and_offset():
    ax0, ay0, ax1, ay1, lx0, ly0, fx0, fy0 = z3.Reals("ax0 ay0 ax1 ay1 lx0 ly0 fx0 fy0")
    dx, dy, w, h = ax0 - lx0, ay0 - ly0, ax1 - ax0, ay1 - ay0
    tx0, ty0 = fx0 + dx, fy0 + dy
    tx1, ty1 = tx0 + w, ty0 + h
    s = z3.Solver()
    _prove(s, z3.Or(tx1 - tx0 != w, ty1 - ty0 != h, tx0 - fx0 != dx, ty0 - fy0 != dy), "I8 dims and offset")


def test_i09_matcher_clamp_to_page_invariants():
    x0, y0, x1, y1, pw, ph = z3.Reals("x0 y0 x1 y1 pw ph")
    c = lambda v, hi: _zmax(0, _zmin(v, hi))
    cx0, cy0, cx1, cy1 = c(x0, pw), c(y0, ph), c(x1, pw), c(y1, ph)
    unchanged = z3.And(cx0 == x0, cy0 == y0, cx1 == x1, cy1 == y1)
    inside = z3.And(0 <= x0, x0 <= pw, 0 <= y0, y0 <= ph, 0 <= x1, x1 <= pw, 0 <= y1, y1 <= ph)
    s = z3.Solver()
    s.add(pw > 0, ph > 0, x0 <= x1, y0 <= y1)
    _prove(s, z3.Not(z3.And(0 <= cx0, cx0 <= cx1, cx1 <= pw, 0 <= cy0, cy0 <= cy1, cy1 <= ph)), "I9 bounds/order")
    _prove(s, unchanged != inside, "I9 unchanged iff inside")


def test_i10_rect_scale_mismatch_positivity():
    sw, sh, tw, th, tol = z3.Reals("sw sh tw th tol")
    mismatch = z3.Or(sw <= 0, sh <= 0, _zabs(tw / sw - 1) > tol, _zabs(th / sh - 1) > tol)
    s = z3.Solver()
    s.add(0 <= tol, tol < 1, z3.Not(mismatch))
    _prove(s, z3.Or(sw <= 0, sh <= 0, tw <= 0, th <= 0), "I10 positivity")


def test_i11_rects_overlap_symmetry_and_separating_axis():
    ax0, ay0, ax1, ay1, bx0, by0, bx1, by1 = z3.Reals("ax0 ay0 ax1 ay1 bx0 by0 bx1 by1")
    ov = lambda u0, v0, u1, v1, w0, z0, w1, z1: z3.Not(z3.Or(u1 <= w0, w1 <= u0, v1 <= z0, z1 <= v0))
    s = z3.Solver()
    s.add(ax0 < ax1, ay0 < ay1, bx0 < bx1, by0 < by1)
    _prove(s, ov(ax0, ay0, ax1, ay1, bx0, by0, bx1, by1) != ov(bx0, by0, bx1, by1, ax0, ay0, ax1, ay1), "I11 sym")
    _prove(s, ov(ax0, ay0, ax1, ay1, bx0, by0, bx1, by1) != z3.And(ax0 < bx1, bx0 < ax1, ay0 < by1, by0 < ay1), "I11 SAT")


def test_i12_cmyk_to_rgb_unit_cube_closure():
    c, m, y, k = z3.Reals("c m y k")
    kf = 1 - k
    r, g, b = (1 - c) * kf, (1 - m) * kf, (1 - y) * kf
    s = z3.Solver()
    s.add(0 <= c, c <= 1, 0 <= m, m <= 1, 0 <= y, y <= 1, 0 <= k, k <= 1)
    _prove(s, z3.Or(r < 0, r > 1, g < 0, g > 1, b < 0, b > 1), "I12 unit cube")


def test_i13_check_dim_guard_exact_ratio_band():
    src_d, dst_d, thr = z3.Reals("src_d dst_d thr")
    flagged = z3.And(src_d > 0, z3.Or(dst_d / src_d > thr, dst_d / src_d < 1 / thr))
    s = z3.Solver()
    s.add(src_d > 0, dst_d >= 0, thr > 1)
    _prove(s, flagged != z3.Or(dst_d > thr * src_d, dst_d * thr < src_d), "I13 ratio band")
    _prove(s, z3.And(dst_d == src_d, flagged), "I13 zero deviation")


def test_i14_resolve_tgt_cluster_idx_bounds():
    sci, n_tgt = z3.Ints("sci n_tgt")
    s = z3.Solver()
    s.add(sci >= 1, n_tgt >= 1)
    res = _zmin(sci, n_tgt)
    _prove(s, z3.Or(res < 1, res > n_tgt), "I14 bounds")


def test_i15_windowed_paginator_disjoint_contiguous_partition():
    total, p = z3.Ints("total p")
    ws = z3.If(p < 10, 1, (p / 10) * 10)
    we = _zmin(z3.If(ws == 1, ws + 8, ws + 9), total)
    s = z3.Solver()
    s.add(total >= 1, 1 <= p, p <= total)
    _prove(s, z3.Or(ws < 1, ws > p, p > we, we > total), "I15 covers p within bounds")


def test_i16_hybrid_endpoint_branch_a_nonzero_denominator():
    sw, sh, tw, th, tol = z3.Reals("sw sh tw th tol")
    guard = z3.And(sw > 0, sh > 0, tw > 0, th > 0)
    branch_a = z3.And(guard, 1 - tol <= tw / sw, tw / sw <= 1 + tol, 1 - tol <= th / sh, th / sh <= 1 + tol)
    s = z3.Solver()
    _prove(s, z3.And(branch_a, z3.Or(sw == 0, sh == 0)), "I16 CE-1 zero-div impossible")


def test_i17_clamped_rgb_to_hex_byte_bounds():
    v = z3.Int("v")
    clamped = _zmax(0, _zmin(255, v))
    s = z3.Solver()
    _prove(s, z3.Or(clamped < 0, clamped > 255), "I17 CE-5 byte bounds")


def test_i18_multiline_boolean_filter_soundness():
    has_nl, cond_ml = z3.Bools("has_nl cond_ml")
    matched = has_nl == cond_ml
    s = z3.Solver()
    _prove(s, z3.And(cond_ml, matched, z3.Not(has_nl)), "I18 CE-6 True soundness")
    _prove(s, z3.And(z3.Not(cond_ml), matched, has_nl), "I18 CE-6 False soundness")


# ---------------------------------------------------------------------------
# Fixed Counterexample Regression Tests (CE-1 to CE-11)
# ---------------------------------------------------------------------------

def test_ce01_hybrid_endpoint_placement_zero_width_source_box():
    pt = hybrid_endpoint_placement((50.0, 10.0, 50.0, 30.0), (50.0, 20.0), (100.0, 10.0, 101.0, 30.0), (0.0, 20.0))
    assert pt == (99.0, 20.0)
    pt = hybrid_endpoint_placement((10.0, 50.0, 30.0, 50.0), (20.0, 50.0), (100.0, 10.0, 150.0, 11.0), (125.0, 0.0))
    assert pt == (125.0, 9.0)


def test_ce02_prox_assign_preserves_siblings_when_fields_outnumber_rows():
    a1 = AnnotationRecord(id="a1", page=1, content="X", domain="DM", category="sdtm_mapping", matched_rule="r", rect=[200, 200, 250, 220], anchor_text="L", anchor_rect=[50, 200, 100, 220], form_name="F")
    a2 = a1.model_copy(update={"id": "a2", "anchor_rect": [50, 202, 100, 222]})
    a3 = a1.model_copy(update={"id": "a3", "anchor_rect": [50, 400, 100, 420]})
    fields = [FieldRecord(id=f"f{i}", page=1, label="L", form_name="F", rect=[50, y, 100, y + 20], field_type="text_field", page_width=595, page_height=842) for i, y in enumerate((50, 200, 400, 600))]
    by_id = {m.annotation_id: m.field_id for m in _exact_pass([a1, a2, a3], fields, {"a1", "a2", "a3"}, 1.0)}
    assert by_id["a1"] == by_id["a2"] == "f1" and by_id["a3"] == "f2"


def test_ce03_compute_scaled_rect_zero_source_dims():
    assert _compute_scaled_rect([10.0, 20.0, 30.0, 40.0], (0.0, 842.0), (595.0, 842.0)) == [10.0, 20.0, 30.0, 40.0]


def test_ce04_writer_ignores_preexisting_target_cl_annotations():
    with tempfile.TemporaryDirectory() as td:
        t, o = Path(td) / "t.pdf", Path(td) / "o.pdf"
        doc = fitz.open()
        pg = doc.new_page(width=595, height=842)
        pre = pg.add_freetext_annot(fitz.Rect(10, 10, 100, 30), "PRE", fontsize=10)
        pre.update()
        doc.save(str(t))
        doc.close()
        prof = Profile(meta=ProfileMeta(name="t"), domain_codes=["DM"], classification_rules=[])
        a = AnnotationRecord(id="a1", page=1, content="NEW", domain="DM", category="sdtm_mapping", matched_rule="r", rect=[50, 50, 150, 70])
        m = MatchRecord(annotation_id="a1", field_id=None, match_type="exact", confidence=1.0, target_rect=[50, 50, 150, 70], target_page=1, status="approved")
        qc = write_annotations(t, o, [m], [a], prof)
        assert qc["written"] == 1


def test_ce05_write_rc_ds_clamps_rgb_and_escapes_apostrophe():
    doc, annot = MagicMock(), MagicMock(xref=1)
    _write_rc_ds(doc, annot, "O'Brien", "Font'A", 10.0, (-0.5, 0.5, 2.0), True, False)
    rc_arg = next(c.args[2] for c in doc.xref_set_key.call_args_list if c.args[1] == "RC")
    assert "color:#0080FF" in rc_arg and "&#39;" in rc_arg


def test_ce06_rule_engine_multiline_false_rejects_newlines():
    prof = Profile(meta=ProfileMeta(name="t"), domain_codes=["DM"], classification_rules=[
        ClassificationRule(conditions=RuleCondition(multi_line=False), category="single"),
        ClassificationRule(conditions=RuleCondition(fallback=True), category="multi"),
    ])
    eng = RuleEngine(prof)
    assert eng.classify("one line", "DM")[0] == "single"
    assert eng.classify("line1\nline2", "DM")[0] == "multi"


def test_ce07_extract_visit_no_double_substitution():
    prof = Profile(meta=ProfileMeta(name="t"), domain_codes=["DM"], classification_rules=[], visit_rules=[
        {"regex": r"A:(\S+) B:(\S+)", "value": "{1}-{2}"},
    ])
    assert RuleEngine(prof).extract_visit("A:{2} B:END") == "{2}-END"


def test_ce08_nearest_text_block_skips_whitespace_only():
    blocks = [
        TextBlock(text="   ", font_size=10.0, bold=False, rect=[95.0, 95.0, 105.0, 105.0]),
        TextBlock(text="Real", font_size=10.0, bold=False, rect=[50.0, 95.0, 90.0, 105.0]),
    ]
    assert _nearest_text_block_to_point((100.0, 100.0), blocks, 20.0)[0] == "Real"


def test_ce09_csv_preserves_na_and_handles_empty_records():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "e.csv"
        export_annotations_csv([], p)
        assert import_annotations_csv(p, []) == ([], [])
        rec = AnnotationRecord(id="a1", page=1, content="NA", domain="N/A", category="note", matched_rule="r", rect=[0, 0, 1, 1], form_name="null")
        export_annotations_csv([rec], p)
        got, _ = import_annotations_csv(p, [rec])
        assert got[0].content == "NA" and got[0].domain == "N/A" and got[0].form_name == "null"


def test_ce10_profile_loader_handles_null_meta():
    assert _resolve_inheritance({"meta": None}, Path(".")) == {"meta": None}


def test_ce11_build_form_clusters_from_toc_keeps_same_page_bookmarks():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "toc.pdf"
        doc = fitz.open()
        for _ in range(4):
            doc.new_page(width=595, height=842)
        doc.set_toc([[1, "Form A", 1], [1, "Form B", 1], [1, "Form C", 3]])
        doc.save(str(p))
        doc.close()
        clusters = build_form_clusters_from_toc(p)
        assert clusters["form a"] == [[1, 2]] and clusters["form b"] == [[1, 2]] and clusters["form c"] == [[3, 4]]


# ---------------------------------------------------------------------------
# Z3-Synthesized Inherent Non-Invariant Counterexamples (CE-12 to CE-16)
# ---------------------------------------------------------------------------

def test_ce12_z3_is_duplicate_arrow_non_transitive_order_sensitivity():
    ax, bx, cx = z3.Reals("ax bx cx")
    s = z3.Solver()
    s.add(_zabs(ax - bx) <= 0.75, _zabs(bx - cx) <= 0.75, _zabs(ax - cx) > 0.75, ax == 0)
    assert s.check() == z3.sat
    m = s.model()
    vals = [float(m[v].as_fraction()) for v in (ax, bx, cx)]
    a, b, c = ({"page": 1, "vertices": ((x, 0.0), (x, 10.0)), "color": (0.0, 0.0, 0.0), "line_ends": (0, 0)} for x in vals)
    assert is_duplicate_arrow(a, b) and is_duplicate_arrow(b, c) and not is_duplicate_arrow(a, c)
    assert len(_dedup_arrows([a, b, c], 0.75, [])) == 2
    assert len(_dedup_arrows([b, a, c], 0.75, [])) == 1


def test_ce13_z3_high_overlap_non_transitive_but_bfs_order_independent():
    x0, x1, x2 = z3.Reals("x0 x1 x2")
    s = z3.Solver()
    s.add(x0 == 0, x0 < x1, x1 < x2)
    inter = lambda u, v: _zmax(0, _zmin(u + 100, v + 100) - _zmax(u, v)) * 10
    cov = lambda u, v: inter(u, v) / 1000
    iou = lambda u, v: inter(u, v) / (2000 - inter(u, v))
    s.add(cov(x0, x1) >= 0.96, cov(x1, x2) >= 0.96, cov(x0, x2) < 0.96, iou(x0, x2) < 0.95)
    assert s.check() == z3.sat
    m = s.model()
    xs = [float(m[v].as_fraction()) for v in (x0, x1, x2)]
    rs = [AnnotationRecord(id=f"r{i}", page=1, content="X", domain="DM", category="note", matched_rule="r", rect=[x, 0.0, x + 100.0, 10.0]) for i, x in enumerate(xs)]
    assert _rects_highly_overlap(rs[0].rect, rs[1].rect) and _rects_highly_overlap(rs[1].rect, rs[2].rect)
    assert not _rects_highly_overlap(rs[0].rect, rs[2].rect)
    with pytest.warns(UserWarning, match="high_overlap"):
        len_abc = len(_dedup_annotations([rs[0], rs[1], rs[2]]))
    with pytest.warns(UserWarning, match="high_overlap"):
        len_bac = len(_dedup_annotations([rs[1], rs[0], rs[2]]))
    assert len_abc == len_bac == 1


def test_ce14_z3_clamp_collapses_off_page_rect_to_zero_width():
    rx0, rx1, pw = z3.Reals("rx0 rx1 pw")
    s = z3.Solver()
    s.add(pw > 0, rx0 > pw, rx1 > rx0)
    cx0, cx1 = _zmax(0, _zmin(rx0, pw)), _zmax(0, _zmin(rx1, pw))
    s.add(cx0 == cx1)
    assert s.check() == z3.sat
    m = s.model()
    p_w, x_0, x_1 = float(m[pw].as_fraction()), float(m[rx0].as_fraction()), float(m[rx1].as_fraction())
    from src.matcher import _clamp_to_page
    clamped, adj = _clamp_to_page([x_0, 10.0, x_1, 20.0], p_w, 842.0)
    assert adj is True and clamped[0] == clamped[2] == p_w


def test_ce15_classify_endpoints_trusts_caller_radius():
    res = classify_endpoints((0, 0), ("a1", 999.0), None, tail_snap_radius=12.0, tie_epsilon=0.5)
    assert res.skip_reason is None and res.tail_index == 0


def test_ce16_pass_c_margin_uses_exact_score_equality():
    pa = AnnotationRecord(id="a0", page=1, content="X", domain="DM", category="sdtm_mapping", matched_rule="r", rect=[100.0, 100.0, 200.0, 120.0])
    pm = MatchRecord(annotation_id="a0", field_id="f0", match_type="exact", confidence=1.0, target_rect=[100.0, 100.0, 200.0, 120.0], target_page=1)
    ar = ArrowRecord(arrow_id="ar", source_page=1, tail_vertex=(100, 100), head_vertex=(100, 100), tail_annotation_id="a0", head_text="Option Yes",
                     style=ArrowStyle(stroke_color=(0, 0, 0), width=1.0, dashes=[], tail_line_end=0, head_line_end=4))
    # Winner is at dist 1.0 with higher exact text similarity; near-tie runner-up is further with slightly lower similarity
    blocks = [(99.0, 99.0, 103.0, 103.0, "Option Yes"), (100.0, 98.0, 104.0, 102.0, "Option Yes!")]
    res = _resolve_transformed_proximity(ar, pm, pa, [], blocks, min_sim=60.0)
    assert res is not None and res.head_match_method == "transformed_proximity"
