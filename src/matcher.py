"""Phase 3: Match source annotations to target CRF fields and resolve arrow heads."""
from __future__ import annotations

import math
import warnings
from collections import defaultdict
from pathlib import Path

import fitz  # PyMuPDF
import numpy as np
from rapidfuzz import fuzz, process

from src.models import AnnotationRecord, ArrowMatch, ArrowRecord, FieldRecord, MatchRecord
from src.pdf_utils import get_text_blocks
from src.profile_models import Profile

try:
    from scipy.optimize import linear_sum_assignment as _lsa
    _SCIPY_AVAILABLE = True
except (ImportError, TypeError):
    _SCIPY_AVAILABLE = False

_ARROW_HEAD_SEARCH_INFLATE_PT = 30.0
_ARROW_SKIP_DUPLICATE_PARENT_ANNOTATION_ID = "duplicate_parent_annotation_id"
_ARROW_TRANSFORM_RADIUS_PT, _ARROW_TRANSFORM_TEXT_THRESHOLD = 60.0, 60.0
_ARROW_TRANSFORM_MARGIN_PT, _ARROW_TRANSFORM_SCALE_TOLERANCE = 6.0, 0.05
_ARROW_FUZZY_TIE_EPSILON, _PARALLEL_CDIST_MIN = 1.0, 20_000
_ARROW_SKIP_NO_HEAD_MATCH = "head_outside_radius_and_fuzzy"


def _norm(s: str) -> str:
    return s.strip().lower()


def _intern(items) -> tuple[list[str], list[int]]:
    mapping: dict[str, int] = {}
    idx = [mapping.setdefault(s, len(mapping)) for s in items]
    return list(mapping), idx


def _group_pages_by_form(records: list, key_fn) -> dict[str, list[int]]:
    pages: dict[str, set[int]] = defaultdict(set)
    for r in records:
        pages[key_fn(r)].add(r.page)
    return {nf: sorted(pgs) for nf, pgs in pages.items()}


def _build_page_rank_map(records: list, key_fn) -> dict[str, dict[int, int]]:
    return {nf: {pg: i + 1 for i, pg in enumerate(pgs)} for nf, pgs in _group_pages_by_form(records, key_fn).items()}


def _build_form_clusters(records: list, key_fn) -> dict[str, list[list[int]]]:
    result: dict[str, list[list[int]]] = {}
    for nf, sorted_pages in _group_pages_by_form(records, key_fn).items():
        clusters: list[list[int]] = []
        for pg in sorted_pages:
            if clusters and pg == clusters[-1][-1] + 1:
                clusters[-1].append(pg)
            else:
                clusters.append([pg])
        result[nf] = clusters
    return result


def _merge_form_clusters(derived: dict[str, list[list[int]]], override: dict[str, list[list[int]]] | None) -> dict[str, list[list[int]]]:
    if not override:
        return derived
    merged = dict(derived)
    for nf, ov_clusters in override.items():
        pages = {pg for cl in derived.get(nf, []) for pg in cl}
        if pages and (non_empty := [c for cl in ov_clusters if (c := sorted(p for p in cl if p in pages))]):
            merged[nf] = non_empty
    return merged


def _build_cluster_rank_lookup(clusters: dict[str, list[list[int]]]) -> dict[str, dict[int, tuple[int, int]]]:
    return {form: {pg: (ci + 1, pi + 1) for ci, cl in enumerate(cls) for pi, pg in enumerate(cl)} for form, cls in clusters.items()}


def _build_peer_index(fields: list[FieldRecord]) -> dict[tuple[int, str], list[FieldRecord]]:
    grouped: dict[tuple[int, str], list[tuple[float, int, FieldRecord]]] = defaultdict(list)
    for idx, f in enumerate(fields):
        grouped[(f.page, _norm(f.label))].append((f.rect[0], idx, f))
    return {k: [e[2] for e in sorted(v)[:2]] for k, v in grouped.items()}


def _apply_anchor_offset(annot_rect: list[float], anchor_rect: list[float], field_rect: list[float]) -> list[float]:
    x0, y0 = field_rect[0] + annot_rect[0] - anchor_rect[0], field_rect[1] + annot_rect[1] - anchor_rect[1]
    return [x0, y0, x0 + annot_rect[2] - annot_rect[0], y0 + annot_rect[3] - annot_rect[1]]


def _clamp_to_page(rect: list[float], page_w: float, page_h: float) -> tuple[list[float], bool]:
    if page_w <= 0 or page_h <= 0:
        return rect, False
    clamped = [max(0.0, min(rect[0], page_w)), max(0.0, min(rect[1], page_h)), max(0.0, min(rect[2], page_w)), max(0.0, min(rect[3], page_h))]
    return clamped, clamped != rect


def _apply_placement_guard(
    target_rect: list[float], matched_field: FieldRecord, all_fields: list[FieldRecord],
    annot_rect: list[float] | None = None, _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> tuple[list[float], bool]:
    pw, ph, adjusted = matched_field.page_width, matched_field.page_height, False
    if pw > 0 and ph > 0 and (target_rect[0] < 0 or target_rect[1] < 0 or target_rect[2] > pw or target_rect[3] > ph):
        norm_lbl = _norm(matched_field.label)
        cands = _peer_index.get((matched_field.page, norm_lbl), ()) if _peer_index is not None else sorted(
            (f for f in all_fields if f.page == matched_field.page and _norm(f.label) == norm_lbl), key=lambda f: f.rect[0]
        )
        if (leftmost := next((f for f in cands if f.id != matched_field.id), None)) is not None:
            fb = list(leftmost.rect)
            target_rect = (
                [fb[0], fb[1], fb[0] + abs(annot_rect[2] - annot_rect[0]), fb[1] + abs(annot_rect[3] - annot_rect[1])]
                if annot_rect is not None else fb
            )
            adjusted = True
    clamped, clamped_flag = _clamp_to_page(target_rect, pw, ph)
    return clamped, adjusted or clamped_flag


def _check_dim_guard(final_rect: list[float], annot_rect: list[float], threshold: float = 2.0) -> bool:
    for i in (0, 1):
        src_d, dst_d = abs(annot_rect[i + 2] - annot_rect[i]), abs(final_rect[i + 2] - final_rect[i])
        if src_d > 0 and (dst_d / src_d > threshold or dst_d / src_d < 1.0 / threshold):
            return True
    return False


def _emit_field_match(
    annot: AnnotationRecord, field: FieldRecord, match_type: str, confidence: float,
    status: str, all_fields: list[FieldRecord], peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> MatchRecord:
    ar = list(annot.rect)
    raw = _apply_anchor_offset(ar, annot.anchor_rect, list(field.rect)) if annot.anchor_rect else list(field.rect)
    rect, adj = _apply_placement_guard(raw, field, all_fields, annot_rect=ar, _peer_index=peer_index)
    return MatchRecord(
        annotation_id=annot.id, field_id=field.id, match_type=match_type, confidence=confidence,
        target_rect=rect, target_page=field.page, placement_adjusted=adj or _check_dim_guard(rect, ar), status=status,
    )


def _compute_scaled_rect(rect: list[float], src: tuple[float, float], tgt: tuple[float, float]) -> list[float]:
    if src[0] <= 0 or src[1] <= 0:
        return list(rect)
    sx, sy = tgt[0] / src[0], tgt[1] / src[1]
    return [rect[0] * sx, rect[1] * sy, rect[2] * sx, rect[3] * sy]


def _visit_match(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    al, bl = a.lower(), b.lower()
    return 1.0 if al == bl else 0.5 if (al in bl or bl in al) else 0.0


def _solve_assignment_matrix(matrix: np.ndarray, threshold_pct: float) -> list[tuple[int, int, float]]:
    if matrix.size == 0 or matrix.max() == 0.0:
        return []
    if _SCIPY_AVAILABLE:
        ar, ac = np.flatnonzero(matrix.any(axis=1)), np.flatnonzero(matrix.any(axis=0))
        sub = matrix[np.ix_(ar, ac)]
        return [(int(ar[r]), int(ac[c]), float(sub[r, c])) for r, c in zip(*_lsa(-sub)) if sub[r, c] >= threshold_pct]
    warnings.warn("scipy is not available; falling back to greedy matching in fuzzy passes.", RuntimeWarning, stacklevel=4)
    used, results = set(), []
    for i in range(matrix.shape[0]):
        best_j, best_s = max(((j, float(matrix[i, j])) for j in range(matrix.shape[1]) if j not in used), key=lambda x: x[1], default=(-1, -1.0))
        if best_j >= 0 and best_s >= threshold_pct:
            results.append((i, best_j, best_s))
            used.add(best_j)
    return results


def _bipartite_fuzzy_assign(
    annots: list[AnnotationRecord], fields: list[FieldRecord], visit_boost: float, threshold_pct: float
) -> list[tuple[int, int, float]]:
    if not annots or not fields:
        return []
    uniq_a, a_idx = _intern([a.anchor_text.lower() for a in annots])
    uniq_f, f_idx = _intern([f.label.lower() for f in fields])
    workers = -1 if len(uniq_a) * len(uniq_f) >= _PARALLEL_CDIST_MIN else 1
    raw_u = process.cdist(uniq_a, uniq_f, scorer=fuzz.token_sort_ratio, dtype=np.float64, workers=workers)
    if raw_u.size == 0 or float(raw_u.max()) + max(0.0, visit_boost) < threshold_pct:
        return []
    if visit_boost != 0.0:
        uva, vai = _intern([a.visit.lower() for a in annots])
        uvf, vfi = _intern([f.visit.lower() for f in fields])
        boost_u = np.array([[visit_boost * _visit_match(va, vf) for vf in uvf] for va in uva], dtype=np.float64)
        active_ua = (raw_u + boost_u.max()).max(axis=1) >= threshold_pct
        active_uf = (raw_u + boost_u.max()).max(axis=0) >= threshold_pct
        if not (active_ua.any() and active_uf.any()):
            return []
        cand_a = [i for i, ai in enumerate(a_idx) if active_ua[ai]]
        cand_f = [j for j, fj in enumerate(f_idx) if active_uf[fj]]
        if not cand_a or not cand_f:
            return []
        ca_ai = [a_idx[i] for i in cand_a]
        cf_fj = [f_idx[j] for j in cand_f]
        ca_vi = [vai[i] for i in cand_a]
        cf_vj = [vfi[j] for j in cand_f]
        sub = raw_u[np.ix_(ca_ai, cf_fj)] + boost_u[np.ix_(ca_vi, cf_vj)]
        sub[sub < threshold_pct] = 0.0
        return [(cand_a[r], cand_f[c], s) for r, c, s in _solve_assignment_matrix(sub, threshold_pct)]
    active_ua = raw_u.max(axis=1) >= threshold_pct
    active_uf = raw_u.max(axis=0) >= threshold_pct
    cand_a = [i for i, ai in enumerate(a_idx) if active_ua[ai]]
    cand_f = [j for j, fj in enumerate(f_idx) if active_uf[fj]]
    if not cand_a or not cand_f:
        return []
    sub = raw_u[np.ix_([a_idx[i] for i in cand_a], [f_idx[j] for j in cand_f])]
    sub[sub < threshold_pct] = 0.0
    return [(cand_a[r], cand_f[c], s) for r, c, s in _solve_assignment_matrix(sub, threshold_pct)]


def _row_y(annot: AnnotationRecord) -> float:
    return annot.anchor_rect[1] if annot.anchor_rect else annot.rect[1]


def _assign_row_indices(annots: list[AnnotationRecord], row_y_fn=_row_y) -> list[int]:
    order = sorted(range(len(annots)), key=lambda i: (annots[i].page, row_y_fn(annots[i])))
    row_for, row_idx, prev_pg, prev_y = {}, 0, None, None
    for i in order:
        a, y = annots[i], row_y_fn(annots[i])
        if prev_pg is not None and (a.page != prev_pg or abs(y - prev_y) > 5.0):
            row_idx += 1
        row_for[i], prev_pg, prev_y = row_idx, a.page, y
    return [row_for[i] for i in range(len(annots))]


def _prox_assign(annots, candidate_fields, results, unmatched_annot_ids, emit_fn, row_y_fn) -> None:
    """Assign each co-located sibling row group to the nearest unclaimed field by anchor Y."""
    groups: dict[int, list[AnnotationRecord]] = defaultdict(list)
    for a, ridx in zip(annots, _assign_row_indices(annots, row_y_fn)):
        groups[ridx].append(a)
    claimed, assignments = set(), {}
    for _, grp in sorted(groups.items(), key=lambda kv: min(row_y_fn(a) for a in kv[1])):
        gy = min(row_y_fn(a) for a in grp)
        best_fi, _ = min(((fi, abs(f.rect[1] - gy)) for fi, f in enumerate(candidate_fields) if fi not in claimed), key=lambda x: x[1], default=(-1, 0.0))
        chosen = candidate_fields[best_fi] if best_fi >= 0 else candidate_fields[-1]
        if best_fi >= 0:
            claimed.add(best_fi)
        for a in grp:
            assignments[a.id] = chosen
    for a in annots:
        results.append(emit_fn(a, assignments[a.id]))
        unmatched_annot_ids.discard(a.id)


def _exact_pass(
    annotations: list[AnnotationRecord], fields: list[FieldRecord], unmatched_annot_ids: set[str],
    exact_threshold: float, src_clusters: dict[str, list[list[int]]] | None = None,
    tgt_clusters: dict[str, list[list[int]]] | None = None, _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> list[MatchRecord]:
    """Pass 1: exact form_name (ci) + label (case-sensitive) with visit-cluster alignment."""
    results: list[MatchRecord] = []
    annot_groups: dict[tuple[str, str], list[AnnotationRecord]] = defaultdict(list)
    for a in annotations:
        if a.id in unmatched_annot_ids and a.anchor_text.strip():
            annot_groups[(_norm(a.form_name), a.anchor_text.strip())].append(a)
    field_groups: dict[tuple[str, str], list[FieldRecord]] = defaultdict(list)
    for f in fields:
        if f.field_type != "checkbox":
            field_groups[(_norm(f.form_name), f.label.strip())].append(f)
    for grp in annot_groups.values():
        grp.sort(key=lambda a: (a.page, a.rect[1]))
    for key, grp in field_groups.items():
        grp.sort(key=lambda f: (f.page, f.rect[1]))
        deduped: list[FieldRecord] = []
        for f in grp:
            if not deduped or f.page != deduped[-1].page or abs(f.rect[1] - deduped[-1].rect[1]) > 5.0:
                deduped.append(f)
        field_groups[key] = deduped

    s_cls = src_clusters if src_clusters is not None else _build_form_clusters(annotations, lambda a: _norm(a.form_name))
    t_cls = tgt_clusters if tgt_clusters is not None else _build_form_clusters(fields, lambda f: _norm(f.form_name))
    s_lk, t_lk = _build_cluster_rank_lookup(s_cls), _build_cluster_rank_lookup(t_cls)
    peer_index = _peer_index if _peer_index is not None else _build_peer_index(fields)
    emit = lambda a, f: _emit_field_match(a, f, "exact", exact_threshold, "approved", fields, peer_index)  # noqa: E731

    def _assign(annots: list[AnnotationRecord], c_fields: list[FieldRecord]) -> None:
        rows = _assign_row_indices(annots)
        if len(c_fields) > (max(rows) + 1 if rows else 0) > 1 and len({f.page for f in c_fields}) == 1:
            _prox_assign(annots, c_fields, results, unmatched_annot_ids, emit, _row_y)
        else:
            for a, ridx in zip(annots, rows):
                results.append(emit(a, c_fields[min(ridx, len(c_fields) - 1)]))
                unmatched_annot_ids.discard(a.id)

    for key, sorted_annots in annot_groups.items():
        if not (sorted_fields := field_groups.get(key)):
            continue
        norm_form = key[0]
        form_s, form_t = s_cls.get(norm_form, []), t_cls.get(norm_form, [])
        sl, tl, n_tgt = s_lk.get(norm_form, {}), t_lk.get(norm_form, {}), (len(form_t) if form_t else 1)
        src_pages = {a.page for a in sorted_annots}
        if len(src_pages) == 1:
            sp = next(iter(src_pages))
            sci, spi = sl.get(sp, (1, 0)) if form_s else (1, 1)
            tci = min(sci, n_tgt)
            tpgs = form_t[tci - 1] if form_t and 1 <= tci <= len(form_t) else []
            spgs = form_s[sci - 1] if form_s and 1 <= sci <= len(form_s) else []
            c_fields = ([f for f in sorted_fields if f.page in set(tpgs)] or sorted_fields) if tpgs else sorted_fields
            tpi_pg = tpgs[spi - 1] if tpgs and len(spgs) == len(tpgs) and 1 <= spi <= len(tpgs) else sp
            pg_fields = [f for f in c_fields if f.page == tpi_pg]
            if len(pg_fields) >= len(sorted_annots):
                ay = _row_y(sorted_annots[0])
                c_fields = sorted(pg_fields, key=(lambda f: abs(f.rect[1] - ay)) if len(sorted_annots) == 1 else (lambda f: f.rect[1]))
            _assign(sorted_annots, c_fields)
            continue

        a_cr, f_cr = defaultdict(list), defaultdict(list)
        s_ci_pgs, t_ci_fs = defaultdict(set), defaultdict(lambda: defaultdict(list))
        for a in sorted_annots:
            cr = sl.get(a.page, (0, 0)) if form_s else (1, 0)
            a_cr[cr].append(a)
            s_ci_pgs[cr[0]].add(a.page)
        for f in sorted_fields:
            cr = tl.get(f.page, (0, 0)) if form_t else (1, 0)
            f_cr[cr].append(f)
            t_ci_fs[cr[0]][f.page].append(f)
        s_lr = {ci: {pg: i + 1 for i, pg in enumerate(sorted(pgs))} for ci, pgs in s_ci_pgs.items()}
        t_lr = {ci: {i + 1: by_pg[pg] for i, pg in enumerate(sorted(by_pg))} for ci, by_pg in t_ci_fs.items()}
        consumed: set[tuple[int, int]] = set()
        for (sci, spi), c_annots in sorted(a_cr.items()):
            tci = min(sci, n_tgt)
            n_tpg = len(form_t[tci - 1]) if form_t and 1 <= tci <= len(form_t) else 0
            r_fields, lo, hi = None, spi, spi
            while (lo >= 1 or hi <= n_tpg) and r_fields is None:
                for cpi in (([lo] if lo >= 1 else []) + ([hi] if hi != lo and hi <= n_tpg else [])):
                    if (tci, cpi) not in consumed and (bucket := f_cr.get((tci, cpi))):
                        r_fields = bucket
                        consumed.add((tci, cpi))
                        break
                lo -= 1
                hi += 1
            if r_fields is None and (lr := s_lr.get(sci, {}).get(c_annots[0].page)) is not None:
                r_fields = t_lr.get(tci, {}).get(lr)
            if r_fields:
                _assign(c_annots, r_fields)
    return results


def _fuzzy_same_form_pass(
    annotations: list[AnnotationRecord], fields: list[FieldRecord], unmatched_annot_ids: set[str],
    threshold_pct: float, visit_boost: float, src_rank_map: dict, tgt_rank_map: dict,
    src_clusters: dict[str, list[list[int]]] | None = None, tgt_clusters: dict[str, list[list[int]]] | None = None,
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> list[MatchRecord]:
    """Pass 2: bipartite fuzzy match within the same form and visit-cluster (or page rank)."""
    eligible = [a for a in annotations if a.id in unmatched_annot_ids and a.anchor_text.strip()]
    if not eligible:
        return []
    use_cls = bool(src_clusters and tgt_clusters)
    s_lk, t_lk = (_build_cluster_rank_lookup(src_clusters), _build_cluster_rank_lookup(tgt_clusters)) if use_cls else ({}, {})
    a_bk, f_bk = defaultdict(list), defaultdict(list)
    for a in eligible:
        fm = _norm(a.form_name)
        idx = (s_lk.get(fm, {}).get(a.page, (0, 0))[0] if src_clusters.get(fm) else 1) if use_cls else src_rank_map.get(fm, {}).get(a.page, 0)
        a_bk[(fm, idx)].append(a)
    for f in fields:
        if f.field_type != "checkbox":
            fm = _norm(f.form_name)
            idx = (t_lk.get(fm, {}).get(f.page, (0, 0))[0] if tgt_clusters.get(fm) else 0) if use_cls else tgt_rank_map.get(fm, {}).get(f.page, 0)
            f_bk[(fm, idx)].append(f)
    results: list[MatchRecord] = []
    for (fm, kidx), grp_a in a_bk.items():
        if use_cls:
            ns, nt = len(src_clusters.get(fm, [])), len(tgt_clusters.get(fm, []))
            grp_f = f_bk.get((fm, min(kidx, max(nt, 1)) if (ns and nt) else kidx)) if tgt_clusters.get(fm) else f_bk.get((fm, 0))
        else:
            grp_f = f_bk.get((fm, kidx))
        if not grp_f:
            continue
        for ai, fi, sc in _bipartite_fuzzy_assign(grp_a, grp_f, visit_boost, threshold_pct):
            results.append(_emit_field_match(grp_a[ai], grp_f[fi], "fuzzy", min(sc / 100.0, 1.0), "re-pairing", fields, _peer_index))
            unmatched_annot_ids.discard(grp_a[ai].id)
    return results


def _fuzzy_cross_form_pass(
    annotations: list[AnnotationRecord], fields: list[FieldRecord], unmatched_annot_ids: set[str],
    threshold_pct: float, visit_boost: float, _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> list[MatchRecord]:
    ea = [a for a in annotations if a.id in unmatched_annot_ids and a.anchor_text.strip()]
    ef = [f for f in fields if f.field_type != "checkbox"]
    results = []
    for ai, fi, sc in _bipartite_fuzzy_assign(ea, ef, visit_boost, threshold_pct):
        results.append(_emit_field_match(ea[ai], ef[fi], "fuzzy", min(sc / 100.0, 1.0), "re-pairing", fields, _peer_index))
        unmatched_annot_ids.discard(ea[ai].id)
    return results


def _position_pass(
    annotations: list[AnnotationRecord], fields: list[FieldRecord], unmatched_annot_ids: set[str],
    src_dims_map: dict[int, tuple[float, float]], tgt_dims_map: dict[int, tuple[float, float]], conf: float,
) -> list[MatchRecord]:
    form_names = {_norm(f.form_name) for f in fields}
    results = []
    for a in annotations:
        if a.id not in unmatched_annot_ids:
            continue
        if a.category == "domain_label":
            tw, th = tgt_dims_map.get(a.page, (0.0, 0.0))
            rect, adj = _clamp_to_page(list(a.rect), tw, th)
            mtype, c, tpg = "position_only", conf, a.page
        elif _norm(a.form_name) in form_names:
            sd = src_dims_map.get(a.page, (595.0, 842.0))
            td = tgt_dims_map.get(a.page, sd)
            rect, adj = _clamp_to_page(_compute_scaled_rect(list(a.rect), sd, td), td[0], td[1])
            mtype, c, tpg = "position_only", conf, a.page
        else:
            rect, adj, mtype, c, tpg = list(a.rect), False, "unmatched", 0.0, 0
        results.append(MatchRecord(annotation_id=a.id, field_id=None, match_type=mtype, confidence=c, target_rect=rect, target_page=tpg, placement_adjusted=adj, status="re-pairing"))
        unmatched_annot_ids.discard(a.id)
    return results


def _pages_to_rank_and_clusters(form_pages: dict[str, list[int]]) -> tuple[dict[str, dict[int, int]], dict[str, list[list[int]]]]:
    rank_map = {nf: {pg: i + 1 for i, pg in enumerate(pgs)} for nf, pgs in form_pages.items()}
    clusters_map: dict[str, list[list[int]]] = {}
    for nf, pgs in form_pages.items():
        cls: list[list[int]] = []
        for pg in pgs:
            if cls and pg == cls[-1][-1] + 1:
                cls[-1].append(pg)
            else:
                cls.append([pg])
        clusters_map[nf] = cls
    return rank_map, clusters_map


def match_annotations(
    annotations: list[AnnotationRecord], fields: list[FieldRecord], profile: Profile,
    source_page_dims: dict[int, tuple[float, float]], target_page_dims: dict[int, tuple[float, float]],
    source_form_clusters: dict[str, list[list[int]]] | None = None, target_form_clusters: dict[str, list[list[int]]] | None = None,
) -> list[MatchRecord]:
    """Match source annotations to target fields via 4 cascading passes."""
    if not annotations:
        return []
    cfg, unmatched, peer_idx = profile.matching_config, {a.id for a in annotations}, _build_peer_index(fields)
    s_rank, s_raw_cls = _pages_to_rank_and_clusters(_group_pages_by_form(annotations, lambda r: _norm(r.form_name)))
    t_rank, t_raw_cls = _pages_to_rank_and_clusters(_group_pages_by_form(fields, lambda r: _norm(r.form_name)))
    s_cls = _merge_form_clusters(s_raw_cls, source_form_clusters)
    t_cls = _merge_form_clusters(t_raw_cls, target_form_clusters)
    results = (
        _exact_pass(annotations, fields, unmatched, cfg.exact_threshold, s_cls, t_cls, peer_idx)
        + _fuzzy_same_form_pass(annotations, fields, unmatched, cfg.fuzzy_same_form_threshold * 100, cfg.visit_boost, s_rank, t_rank, s_cls, t_cls, peer_idx)
        + _fuzzy_cross_form_pass(annotations, fields, unmatched, cfg.fuzzy_cross_form_threshold * 100, cfg.visit_boost, peer_idx)
        + _position_pass(annotations, fields, unmatched, source_page_dims, target_page_dims, cfg.position_fallback_confidence)
    )
    order = {a.id: i for i, a in enumerate(annotations)}
    return sorted(results, key=lambda r: order.get(r.annotation_id, 0))


def apply_manual_match(matches: list[MatchRecord], annotation_id: str, field_id: str, target_rect: list[float], target_page: int) -> list[MatchRecord]:
    idx = next((i for i, m in enumerate(matches) if m.annotation_id == annotation_id), None)
    if idx is None:
        raise ValueError(f"annotation_id '{annotation_id}' not found in matches")
    updated = list(matches)
    updated[idx] = matches[idx].model_copy(update={"field_id": field_id, "match_type": "manual", "target_rect": target_rect, "target_page": target_page, "status": "approved", "placement_adjusted": False})
    return updated


def batch_approve_exact(matches: list[MatchRecord]) -> list[MatchRecord]:
    return [m.model_copy(update={"status": "approved"}) if m.match_type == "exact" else m for m in matches]


def compute_target_rect(annot: AnnotationRecord, field: FieldRecord, all_fields: list[FieldRecord]) -> list[float]:
    raw = _apply_anchor_offset(list(annot.rect), annot.anchor_rect, list(field.rect)) if annot.anchor_rect else list(field.rect)
    return _apply_placement_guard(raw, field, all_fields)[0]


def _rect_center(rect) -> tuple[float, float]:
    return ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)


def _point_dist(p, q) -> float:
    return math.hypot(p[0] - q[0], p[1] - q[1])


def _rects_overlap(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _rect_scale_mismatch(source_rect: list[float], target_rect: list[float], tolerance: float) -> bool:
    sw, sh = source_rect[2] - source_rect[0], source_rect[3] - source_rect[1]
    if sw <= 0 or sh <= 0:
        return True
    return abs((target_rect[2] - target_rect[0]) / sw - 1.0) > tolerance or abs((target_rect[3] - target_rect[1]) / sh - 1.0) > tolerance


def _resolve_transformed_proximity(
    arrow: ArrowRecord, parent_match: MatchRecord, parent_annot: AnnotationRecord, page_fields: list[FieldRecord],
    blocks: list[tuple[float, float, float, float, str]], min_sim: float = _ARROW_TRANSFORM_TEXT_THRESHOLD,
    _block_scores: list[float] | None = None,
) -> ArrowMatch | None:
    sr, tr = parent_annot.rect, parent_match.target_rect
    if _rect_scale_mismatch(sr, tr, _ARROW_TRANSFORM_SCALE_TOLERANCE):
        return None
    mapped, q = (tr[0] + arrow.head_vertex[0] - sr[0], tr[1] + arrow.head_vertex[1] - sr[1]), arrow.head_text.strip()
    scores = _block_scores if _block_scores is not None else [fuzz.token_sort_ratio(q, b[4].strip()) for b in blocks]
    raw_cands: list[tuple[float, tuple[float, float, float, float], float, bool]] = []
    for f in page_fields:
        d = _point_dist(mapped, _rect_center(f.rect))
        if d <= _ARROW_TRANSFORM_RADIUS_PT:
            sim = fuzz.token_sort_ratio(q, f.label.strip())
            if sim >= min_sim:
                raw_cands.append((d, tuple(f.rect), sim, True))
    for b, s in zip(blocks, scores):
        if s >= min_sim:
            d = _point_dist(mapped, _rect_center(b))
            if d <= _ARROW_TRANSFORM_RADIUS_PT:
                raw_cands.append((d, (b[0], b[1], b[2], b[3]), s, False))
    cands = sorted(raw_cands, key=lambda c: (-c[2], c[0]))
    if not cands:
        return None
    wd, wr, sim, wif = cands[0]
    runners = sorted(c[0] for c in cands[1:] if c[2] == sim and not (c[3] != wif and _rects_overlap(wr, c[1])))
    if (runners and runners[0] - wd < _ARROW_TRANSFORM_MARGIN_PT) or any(c[0] < wd and not (c[3] != wif and _rects_overlap(wr, c[1])) for c in cands[1:]):
        return None
    return ArrowMatch(arrow_id=arrow.arrow_id, target_page=parent_match.target_page, target_field_id=parent_match.field_id, head_target_rect=wr, head_match_method="transformed_proximity", head_confidence=sim / 100.0)


def _resolve_fuzzy_on_page(
    arrow: ArrowRecord, parent_match: MatchRecord, blocks: list[tuple[float, float, float, float, str]],
    threshold: float, _block_scores: list[float] | None = None,
) -> ArrowMatch | None:
    scores = _block_scores if _block_scores is not None else [fuzz.token_sort_ratio(arrow.head_text.strip(), b[4].strip()) for b in blocks]
    hits = [(s, b) for s, b in zip(scores, blocks) if s >= threshold]
    if not hits:
        return None
    best_s, ref_c = max(s for s, _ in hits), _rect_center(parent_match.target_rect)
    sc, blk = min((sb for sb in hits if sb[0] >= best_s - _ARROW_FUZZY_TIE_EPSILON), key=lambda sb: _point_dist(_rect_center(sb[1]), ref_c))
    return ArrowMatch(arrow_id=arrow.arrow_id, target_page=parent_match.target_page, target_field_id=parent_match.field_id, head_target_rect=(blk[0], blk[1], blk[2], blk[3]), head_match_method="fuzzy_on_page", head_confidence=sc / 100.0)


def _unresolved_arrow_match(arrow_id: str, skip_reason: str | None = None) -> ArrowMatch:
    return ArrowMatch(arrow_id=arrow_id, target_page=None, target_field_id=None, head_target_rect=None, head_match_method="unresolved", head_confidence=0.0, skip_reason=skip_reason)


def _best_fuzzy_block(query: str, blocks: list[tuple[float, float, float, float, str]], threshold: float, _scores: list[float] | None = None):
    raw = _scores if _scores is not None else [fuzz.token_sort_ratio(query, b[4].strip()) for b in blocks]
    scored = sorted(((s, (b[0], b[1], b[2], b[3])) for s, b in zip(raw, blocks)), key=lambda sr: -sr[0])
    if not scored or scored[0][0] < threshold or (len(scored) > 1 and scored[1][0] >= scored[0][0] - _ARROW_FUZZY_TIE_EPSILON):
        return None
    return scored[0]


def resolve_arrows(
    arrows: list[ArrowRecord], matches: list[MatchRecord], fields: list[FieldRecord],
    target_pdf_path: Path, profile: Profile, annotations: list[AnnotationRecord] | None = None,
) -> list[ArrowMatch]:
    """Resolve arrow heads via fuzzy_in_field -> transformed_proximity (C) -> fuzzy_on_page (B) -> unresolved."""
    if not arrows:
        return []
    thr, seen, dupes = profile.arrows.head_fuzzy_threshold * 100.0, set(), set()
    for m in matches:
        if m.annotation_id in seen:
            dupes.add(m.annotation_id)
        seen.add(m.annotation_id)
    pm_by_id = {m.annotation_id: m for m in matches if m.annotation_id not in dupes}
    annot_by_id = {a.id: a for a in (annotations or [])}
    fields_by_page: dict[int, list[FieldRecord]] = defaultdict(list)
    for f in fields:
        fields_by_page[f.page].append(f)

    needed = {
        pm.target_page for ar in arrows
        if ar.tail_annotation_id and ar.tail_annotation_id not in dupes and ar.head_text.strip()
        and (pm := pm_by_id.get(ar.tail_annotation_id)) is not None and (pm.field_id is not None or pm.match_type == "position_only")
    }
    blocks_cache: dict[int, list[tuple[float, float, float, float, str]]] = {}
    if needed:
        with fitz.open(str(target_pdf_path)) as doc:
            for pnum in sorted(needed):
                if 1 <= pnum <= doc.page_count:
                    blocks_cache[pnum] = [(float(b["rect"][0]), float(b["rect"][1]), float(b["rect"][2]), float(b["rect"][3]), b["text"]) for b in get_text_blocks(doc[pnum - 1])]

    results: list[ArrowMatch] = []
    for ar in arrows:
        tid = ar.tail_annotation_id
        if tid is None:
            results.append(_unresolved_arrow_match(ar.arrow_id))
            continue
        if tid in dupes:
            results.append(_unresolved_arrow_match(ar.arrow_id, _ARROW_SKIP_DUPLICATE_PARENT_ANNOTATION_ID))
            continue
        pm, q = pm_by_id.get(tid), ar.head_text.strip()
        blocks = blocks_cache.get(pm.target_page) if (pm and q and (pm.field_id is not None or pm.match_type == "position_only")) else None
        if pm is None or not q or blocks is None:
            results.append(_unresolved_arrow_match(ar.arrow_id))
            continue

        b_scores = process.cdist([q], [b[4].strip() for b in blocks], scorer=fuzz.token_sort_ratio, dtype=np.float64)[0].tolist() if blocks else []
        tr = pm.target_rect
        inf = [
            (b, s) for b, s in zip(blocks, b_scores)
            if not (b[2] < tr[0] - _ARROW_HEAD_SEARCH_INFLATE_PT or b[0] > tr[2] + _ARROW_HEAD_SEARCH_INFLATE_PT
                    or b[3] < tr[1] - _ARROW_HEAD_SEARCH_INFLATE_PT or b[1] > tr[3] + _ARROW_HEAD_SEARCH_INFLATE_PT)
        ]
        in_scores = [s for _, s in inf]
        hit = _best_fuzzy_block(q, [b for b, _ in inf], thr, in_scores)
        if hit is not None and sum(s >= hit[0] - _ARROW_FUZZY_TIE_EPSILON for s in b_scores) <= 1:
            results.append(ArrowMatch(arrow_id=ar.arrow_id, target_page=pm.target_page, target_field_id=pm.field_id, head_target_rect=hit[1], head_match_method="fuzzy_in_field", head_confidence=hit[0] / 100.0))
            continue
        pg_fields, pa = fields_by_page.get(pm.target_page, []), annot_by_id.get(tid)
        if pa is not None:
            ab = max(in_scores, default=0.0)
            min_sim = ab - _ARROW_FUZZY_TIE_EPSILON if ab >= thr else _ARROW_TRANSFORM_TEXT_THRESHOLD
            if (cm := _resolve_transformed_proximity(ar, pm, pa, pg_fields, blocks, min_sim, b_scores)) is not None:
                results.append(cm)
                continue
        if (bm := _resolve_fuzzy_on_page(ar, pm, blocks, thr, b_scores)) is not None:
            results.append(bm)
            continue
        results.append(_unresolved_arrow_match(ar.arrow_id, _ARROW_SKIP_NO_HEAD_MATCH if pa is not None and (blocks or pg_fields) else None))
    return results
