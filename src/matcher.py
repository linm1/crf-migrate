"""Phase 3: Match source annotations to target CRF fields.

Four cascading passes:
  1. Exact   — same form_name + identical anchor_text/label (case- and whitespace-sensitive)
  2. Fuzzy same-form — rapidfuzz token_sort_ratio within same form and page rank
  3. Fuzzy cross-form — rapidfuzz token_sort_ratio across all forms
  4. Position fallback — coordinate scaling; domain_label uses absolute position

Passes 2 and 3 use bipartite (optimal) matching: an exact, deterministic
maximum-weight assignment implemented here in NumPy.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from pathlib import Path

import fitz  # PyMuPDF
import numpy as np
from rapidfuzz import fuzz

try:
    from rapidfuzz import process as _rf_process
except ImportError:  # test stubs provide only rapidfuzz.fuzz
    _rf_process = None

from src.arrow_geometry import is_finite_rect4, is_valid_rect
from src.models import AnnotationRecord, ArrowMatch, ArrowRecord, FieldRecord, MatchRecord
from src.pdf_utils import get_text_blocks
from src.profile_models import Profile

_norm = lambda s: s.strip().lower()  # noqa: E731


def _pages_by_form(records: list, key_fn) -> dict[str, list[int]]:
    """Return {key_fn(record): sorted distinct page numbers}; records need .page."""
    pages: dict[str, set[int]] = defaultdict(set)
    for r in records:
        pages[key_fn(r)].add(r.page)
    return {nf: sorted(pgs) for nf, pgs in pages.items()}


def _build_page_rank_map(records: list, key_fn) -> dict:
    """Return {norm_form_name: {page_number: 1-based rank in ascending page order}}."""
    return {
        nf: {pg: rank + 1 for rank, pg in enumerate(pages)}
        for nf, pages in _pages_by_form(records, key_fn).items()
    }


def _build_form_clusters(records: list, key_fn) -> dict[str, list[list[int]]]:
    """Return {norm_form_name: clusters}, each a run of contiguous page numbers.

    Strict adjacency: non-contiguous pages of a form belong to different visits.
    """
    result: dict[str, list[list[int]]] = {}
    for nf, pages in _pages_by_form(records, key_fn).items():
        clusters: list[list[int]] = []
        for pg in pages:
            if clusters and pg == clusters[-1][-1] + 1:
                clusters[-1].append(pg)
            else:
                clusters.append([pg])
        result[nf] = clusters
    return result


def _merge_form_clusters(
    derived: dict[str, list[list[int]]],
    override: dict[str, list[list[int]]] | None,
) -> dict[str, list[list[int]]]:
    """Apply TOC-derived overrides on top of contiguity-derived clusters.

    Override clusters are restricted to pages that carry records; empty ones are
    dropped. Forms absent from override keep their derived clustering.
    """
    if not override:
        return derived
    merged = dict(derived)
    for nf, ov_clusters in override.items():
        derived_pages = {pg for cl in derived.get(nf, []) for pg in cl}
        if not derived_pages:
            continue
        new_clusters: list[list[int]] = []
        for cl in ov_clusters:
            filtered = sorted(p for p in cl if p in derived_pages)
            if filtered:
                new_clusters.append(filtered)
        if new_clusters:
            merged[nf] = new_clusters
    return merged


def _cluster_rank(page: int, clusters: list[list[int]]) -> tuple[int, int]:
    """Return (cluster_idx, page_in_cluster_idx) both 1-based for the given page.

    Returns (0, 0) if page is not found in any cluster.
    """
    for ci, cluster in enumerate(clusters):
        for pi, pg in enumerate(cluster):
            if pg == page:
                return (ci + 1, pi + 1)
    return (0, 0)


def _cluster_of(page: int, clusters: list[list[int]]) -> int:
    """1-based cluster index of page: 1 without clusters, 0 if page is in none."""
    return _cluster_rank(page, clusters)[0] if clusters else 1


def _cluster_pages(clusters: list[list[int]], ci: int) -> list[int] | None:
    """Pages of 1-based cluster ci, or None when there is no such cluster."""
    return clusters[ci - 1] if 1 <= ci <= len(clusters) else None


def _map_cluster_idx(src_ci: int, n_tgt_clusters: int) -> int:
    """Map a 1-based source cluster index to a target one.

    Pair by index, clipping excess source clusters to the last target cluster
    (a lone or missing target cluster takes everything).
    """
    return min(src_ci, max(n_tgt_clusters, 1))


def _cluster_label_ranks(records: list, clusters: list[list[int]]) -> dict[int, dict[int, int]]:
    """Return {cluster_idx: {page: 1-based rank among that cluster's record pages}}."""
    pages: dict[int, set[int]] = defaultdict(set)
    for r in records:
        pages[_cluster_of(r.page, clusters)].add(r.page)
    return {
        ci: {pg: rank + 1 for rank, pg in enumerate(sorted(pgs))}
        for ci, pgs in pages.items()
    }


def _apply_anchor_offset(
    annot_rect: list[float],
    anchor_rect: list[float],
    field_rect: list[float],
) -> list[float]:
    """Return the target rect with the source annotation's offset from its anchor
    label replayed on the target field label; width and height are preserved.
    """
    x0 = field_rect[0] + (annot_rect[0] - anchor_rect[0])
    y0 = field_rect[1] + (annot_rect[1] - anchor_rect[1])
    return [x0, y0, x0 + (annot_rect[2] - annot_rect[0]), y0 + (annot_rect[3] - annot_rect[1])]


def _is_oob(rect: list[float], page_w: float, page_h: float) -> bool:
    """True if rect leaves [0, page_w] x [0, page_h]; skipped for unknown (<= 0) dims."""
    if page_w <= 0 or page_h <= 0:
        return False
    return rect[0] < 0 or rect[1] < 0 or rect[2] > page_w or rect[3] > page_h


_is_finite_rect4 = is_finite_rect4
_is_valid_rect = is_valid_rect


def _shift_interval(lo: float, hi: float, limit: float) -> tuple[float, float]:
    """Move [lo, hi] into [0, limit], keeping its length unless it exceeds limit.

    Empty or inverted intervals have no length to keep, so each end is clamped.
    """
    span = hi - lo
    if span <= 0:
        return max(0.0, min(lo, limit)), max(0.0, min(hi, limit))
    if span >= limit:
        return 0.0, limit
    if lo < 0.0:
        return 0.0, span
    if hi > limit:
        return limit - span, limit
    return lo, hi


def _clamp_to_page(
    rect: list[float], page_w: float, page_h: float
) -> tuple[list[float], bool]:
    """Shift rect into [0, page_w] x [0, page_h]. Returns (clamped_rect, was_adjusted)."""
    if page_w <= 0 or page_h <= 0 or not _is_finite_rect4(rect):
        return rect, False
    x0, x1 = _shift_interval(rect[0], rect[2], page_w)
    y0, y1 = _shift_interval(rect[1], rect[3], page_h)
    clamped = [x0, y0, x1, y1]
    was_adjusted = bool(x0 != rect[0] or y0 != rect[1] or x1 != rect[2] or y1 != rect[3])
    return clamped, was_adjusted


def _build_peer_index(fields: list["FieldRecord"]) -> dict[tuple[int, str], list["FieldRecord"]]:
    """Return {(page, norm_label): fields in original order} for the OOB fallback."""
    index: dict[tuple[int, str], list[FieldRecord]] = defaultdict(list)
    for f in fields:
        index[(f.page, _norm(f.label))].append(f)
    return dict(index)


def _apply_placement_guard(
    target_rect: list[float],
    matched_field: "FieldRecord",
    all_fields: list["FieldRecord"],
    annot_rect: list[float] | None = None,
    _peer_index: dict[tuple[int, str], list["FieldRecord"]] | None = None,
) -> tuple[list[float], bool]:
    """Apply OOB fallback then clamp, returning (final_rect, was_adjusted).

    An out-of-bounds rect falls back to the leftmost other field with the same
    label (case-insensitive) on the same page, keeping the source annotation's
    w×h when annot_rect is given. _clamp_to_page is always the final safety net.
    """
    page_w = matched_field.page_width
    page_h = matched_field.page_height
    adjusted = False

    if _is_oob(target_rect, page_w, page_h):
        key = (matched_field.page, _norm(matched_field.label))
        same_label = (
            _peer_index.get(key, []) if _peer_index is not None
            else [f for f in all_fields if (f.page, _norm(f.label)) == key]
        )
        peers = [f for f in same_label if f.id != matched_field.id]
        if peers:
            leftmost = min(peers, key=lambda f: f.rect[0])
            fb = list(leftmost.rect)
            if annot_rect is not None and _is_finite_rect4(annot_rect):
                w = abs(annot_rect[2] - annot_rect[0])
                h = abs(annot_rect[3] - annot_rect[1])
                target_rect = [fb[0], fb[1], fb[0] + w, fb[1] + h]
            else:
                target_rect = fb
            adjusted = True

    clamped, clamp_fired = _clamp_to_page(target_rect, page_w, page_h)
    return clamped, adjusted or clamp_fired


def _check_dim_guard(
    final_rect: list[float],
    annot_rect: list[float],
    threshold: float = 2.0,
) -> bool:
    """Return True if final rect dimensions deviate more than threshold× from source."""
    if not (_is_finite_rect4(annot_rect) and _is_finite_rect4(final_rect)):
        return False
    src_w = abs(annot_rect[2] - annot_rect[0])
    src_h = abs(annot_rect[3] - annot_rect[1])
    dst_w = abs(final_rect[2] - final_rect[0])
    dst_h = abs(final_rect[3] - final_rect[1])
    if src_w > 0 and (dst_w / src_w > threshold or dst_w / src_w < 1.0 / threshold):
        return True
    if src_h > 0 and (dst_h / src_h > threshold or dst_h / src_h < 1.0 / threshold):
        return True
    return False


def place_annotation(
    annot: AnnotationRecord,
    field: FieldRecord,
    all_fields: list[FieldRecord],
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> tuple[list[float], bool]:
    """Return (target_rect, was_adjusted) for placing annot against field.

    The one placement rule shared by the matching passes and manual re-pair:
    anchor offset (or field.rect without an anchor), OOB guard, dimension guard.
    """
    annot_rect = list(annot.rect)
    anchor_rect = list(annot.anchor_rect) if annot.anchor_rect else None
    raw_rect = (
        _apply_anchor_offset(annot_rect, anchor_rect, list(field.rect))
        if anchor_rect is not None and _is_finite_rect4(annot_rect) and _is_finite_rect4(anchor_rect)
        else list(field.rect)
    )
    final_rect, adjusted = _apply_placement_guard(
        raw_rect, field, all_fields, annot_rect=annot_rect, _peer_index=_peer_index
    )
    return final_rect, adjusted or _check_dim_guard(final_rect, annot_rect)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _compute_scaled_rect(
    rect: list[float],
    source_dims: tuple[float, float],
    target_dims: tuple[float, float],
) -> list[float]:
    """Scale a rect from source page coordinates to target page coordinates."""
    if not _is_finite_rect4(rect):
        return list(rect)
    sx = target_dims[0] / source_dims[0]
    sy = target_dims[1] / source_dims[1]
    return [rect[0] * sx, rect[1] * sy, rect[2] * sx, rect[3] * sy]


def _visit_match(a: str, b: str) -> float:
    """Case-insensitive visit similarity: 1.0 equal, 0.5 one contains the other,
    0.0 otherwise or when either is empty.
    """
    if not a or not b:
        return 0.0
    a_low, b_low = a.lower(), b.lower()
    if a_low == b_low:
        return 1.0
    if a_low in b_low or b_low in a_low:
        return 0.5
    return 0.0


def compute_fuzzy_score(annot: AnnotationRecord, field: FieldRecord, visit_boost: float) -> float:
    """Return raw fuzzy score (0-100) plus optional visit boost.

    Lowercases both sides: token_sort_ratio and the exact pass are both
    case-sensitive, so fuzzy must absorb case drift.
    """
    raw = fuzz.token_sort_ratio(annot.anchor_text.lower(), field.label.lower())
    return raw + visit_boost * _visit_match(annot.visit, field.visit)


def _min_cost_assignment(cost: np.ndarray) -> list[int]:
    """Exact Hungarian method for an m x n cost matrix with m <= n.

    Returns the column assigned to each row, minimising total cost. Shortest
    augmenting paths with dual potentials, O(m^2 * n). Index 0 of p/u/v is a
    virtual root, so rows and columns are 1-based inside. Ties go to the lowest
    free column, else the lowest column, so the result is deterministic.
    """
    m, n = cost.shape
    u = np.zeros(m + 1)
    v = np.zeros(n + 1)
    p = np.zeros(n + 1, dtype=int)  # p[col] = row holding it, 0 if free
    way = np.zeros(n + 1, dtype=int)  # previous column on the augmenting path
    for i in range(1, m + 1):
        p[0] = i
        j0 = 0
        minv = np.full(n + 1, np.inf)
        used = np.zeros(n + 1, dtype=bool)
        while p[j0]:
            used[j0] = True
            i0 = p[j0]
            reduced = cost[i0 - 1] - u[i0] - v[1:]
            better = ~used[1:] & (reduced < minv[1:])
            minv[1:][better] = reduced[better]
            way[1:][better] = j0
            j0 = int(np.argmin(np.where(used, np.inf, minv)))
            delta = minv[j0]
            if p[j0]:  # a free column tied for the minimum ends the path now
                free = np.flatnonzero((minv == delta) & ~used & (p == 0))
                if free.size:
                    j0 = int(free[0])
            u[p[used]] += delta
            v[used] -= delta
            minv[~used] -= delta
        while j0:
            p[j0] = p[way[j0]]
            j0 = way[j0]
    assigned = [0] * m
    for j in range(1, n + 1):
        if p[j]:
            assigned[p[j] - 1] = j - 1
    return assigned


def _exact_max_weight_assignment(
    matrix: np.ndarray, threshold_pct: float
) -> list[tuple[int, int, float]]:
    """Return (row, col, score) pairs of maximum total score, sorted by row.

    Only cells >= threshold_pct can be paired; scores must be non-negative. Each
    connected component is solved on its own, so unrelated blocks stay small.
    """
    edges = matrix >= threshold_pct
    # Drop rows/cols with no edge up front; ascending order keeps tie-breaking.
    active_r = np.flatnonzero(edges.any(axis=1))
    active_c = np.flatnonzero(edges.any(axis=0))
    if len(active_r) < matrix.shape[0] or len(active_c) < matrix.shape[1]:
        active = np.ix_(active_r, active_c)
        edges, matrix = edges[active], matrix[active]
    unseen = edges.any(axis=1)
    results: list[tuple[int, int, float]] = []
    while unseen.any():
        rows = np.zeros(len(unseen), dtype=bool)
        rows[np.argmax(unseen)] = True
        while True:  # breadth-first growth of the component
            cols = edges[rows].any(axis=0)
            grown = edges[:, cols].any(axis=1)
            if np.array_equal(grown, rows):
                break
            rows = grown
        unseen &= ~rows

        row_ids, col_ids = np.flatnonzero(rows), np.flatnonzero(cols)
        idx = np.ix_(row_ids, col_ids)
        block = np.where(edges[idx], matrix[idx], 0.0)
        transposed = len(row_ids) > len(col_ids)
        if transposed:
            block = block.T
        for a, b in enumerate(_min_cost_assignment(block.max() - block)):
            i, j = (b, a) if transposed else (a, b)
            r, c = row_ids[i], col_ids[j]
            if edges[r, c]:
                results.append((int(active_r[r]), int(active_c[c]), float(matrix[r, c])))
    return sorted(results)


def _bipartite_assign(
    annots: list[AnnotationRecord],
    fields: list[FieldRecord],
    score_fn,
    threshold_pct: float,
) -> list[tuple[int, int, float]]:
    """Return (annot_idx, field_idx, score) pairs via optimal bipartite matching.

    Sub-threshold cells are zeroed; an all-zero matrix yields no assignments.
    """
    if not annots or not fields:
        return []

    matrix = np.array(
        [[score_fn(annot, field) for field in fields] for annot in annots], dtype=float
    )
    return _solve_scored(matrix, threshold_pct)


def _solve_scored(matrix: np.ndarray, threshold_pct: float) -> list[tuple[int, int, float]]:
    """Zero sub-threshold cells in-place and solve; [] when nothing is left to pair."""
    if matrix.size == 0:
        return []
    matrix[matrix < threshold_pct] = 0.0
    if matrix.max() <= 0.0:
        return []
    return _exact_max_weight_assignment(matrix, threshold_pct)


def _unique_index(values: list[str]) -> tuple[list[str], np.ndarray]:
    """Return (distinct values, position of each input value in that list)."""
    index: dict[str, int] = {}
    positions = [index.setdefault(v, len(index)) for v in values]
    return list(index), np.array(positions)


def _bipartite_fuzzy_assign(
    annots: list[AnnotationRecord],
    fields: list[FieldRecord],
    visit_boost: float,
    threshold_pct: float,
) -> list[tuple[int, int, float]]:
    """_bipartite_assign with compute_fuzzy_score, pruning on unique pairs first."""
    if not annots or not fields:
        return []

    anchors, a_idx = _unique_index([a.anchor_text.lower() for a in annots])
    labels, f_idx = _unique_index([f.label.lower() for f in fields])
    has_visits = visit_boost != 0.0 and any(a.visit for a in annots) and any(f.visit for f in fields)
    max_boost = max(0.0, visit_boost) if has_visits else 0.0
    # Raw scores below this cannot reach the threshold even with the full boost.
    cutoff = max(0.0, threshold_pct - max_boost - 1e-6)
    cdist = getattr(_rf_process, "cdist", None)
    if cdist is None:
        raw = np.array(
            [[fuzz.token_sort_ratio(a, b) for b in labels] for a in anchors], dtype=np.float64
        )
    else:
        raw = cdist(
            anchors, labels, scorer=fuzz.token_sort_ratio,
            dtype=np.float64, score_cutoff=cutoff or None,
        )

    possible = raw + max_boost >= threshold_pct
    if not (possible & (raw + max_boost > 0.0)).any():
        return []

    if threshold_pct > 0.0:
        keep_a = np.flatnonzero(possible.any(axis=1)[a_idx])
        keep_f = np.flatnonzero(possible.any(axis=0)[f_idx])
    else:
        keep_a = np.arange(len(annots))
        keep_f = np.arange(len(fields))

    matrix = raw[a_idx[keep_a][:, None], f_idx[keep_f][None, :]]
    del raw, possible
    if has_visits:
        a_visits, av_idx = _unique_index([annots[i].visit for i in keep_a])
        f_visits, fv_idx = _unique_index([fields[j].visit for j in keep_f])
        table = np.array(
            [[_visit_match(a, b) for b in f_visits] for a in a_visits],
            dtype=np.float64,
        )
        table *= visit_boost
        matrix += table[av_idx[:, None], fv_idx[None, :]]

    return [
        (int(keep_a[r]), int(keep_f[c]), score)
        for r, c, score in _solve_scored(matrix, threshold_pct)
    ]


def _fuzzy_match_group(
    grp_annots: list[AnnotationRecord],
    grp_fields: list[FieldRecord],
    all_fields: list[FieldRecord],
    unmatched_annot_ids: set[str],
    threshold_pct: float,
    visit_boost: float,
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None,
) -> list[MatchRecord]:
    """Assign one group of annotations to fields; mutates `unmatched_annot_ids`."""
    results: list[MatchRecord] = []
    for ai, fi, score in _bipartite_fuzzy_assign(grp_annots, grp_fields, visit_boost, threshold_pct):
        annot, field = grp_annots[ai], grp_fields[fi]
        final_rect, placement_adjusted = place_annotation(annot, field, all_fields, _peer_index)
        results.append(MatchRecord(
            annotation_id=annot.id,
            field_id=field.id,
            match_type="fuzzy",
            confidence=min(score / 100.0, 1.0),
            target_rect=final_rect,
            target_page=field.page,
            placement_adjusted=placement_adjusted,
            status="re-pairing",
        ))
        unmatched_annot_ids.discard(annot.id)
    return results


def _anchor_y(annot: AnnotationRecord) -> float:
    """Y for row grouping: the anchor the author tied the annotation to, else its own."""
    return annot.anchor_rect[1] if annot.anchor_rect else annot.rect[1]


def _assign_row_indices(annots: list[AnnotationRecord]) -> list[int]:
    """Return a row index per annotation, in (page, anchor Y) order.

    Within 5 px of the predecessor on the same page means same row (siblings).
    Anchor Y, not box Y, keeps repeated labels at distinct anchors on distinct
    rows (ION373-CS1 header at Y=76 vs measurement row at Y=147); drawn boxes
    can be interleaved.
    """
    order = sorted(range(len(annots)), key=lambda i: (annots[i].page, _anchor_y(annots[i])))
    row_for: dict[int, int] = {}
    row_idx = 0
    prev: tuple[int, float] | None = None
    for i in order:
        page, y = annots[i].page, _anchor_y(annots[i])
        if prev is not None and (page != prev[0] or abs(y - prev[1]) > 5.0):
            row_idx += 1
        row_for[i] = row_idx
        prev = (page, y)
    return [row_for[i] for i in range(len(annots))]


def _prox_assign(
    annots: list[AnnotationRecord],
    candidate_fields: list[FieldRecord],
    results: list[MatchRecord],
    unmatched_annot_ids: set[str],
    emit_fn,
    annot_row: list[int],
) -> None:
    """Assign each sibling row of annotations to an order-preserving target field.

    Used when fields outnumber rows, so row-index arithmetic (starting at 0)
    would pull annotations onto top header fields. Solves exact minimum total
    vertical L1 distance by O(R*F) DP with strictly increasing field indices
    in Y order. Requires len(candidate_fields) > number of rows.
    """
    by_row: dict[int, list[AnnotationRecord]] = defaultdict(list)
    for a, ridx in zip(annots, annot_row):
        by_row[ridx].append(a)
    row_groups = [sorted(by_row[ridx], key=_anchor_y) for ridx in sorted(by_row)]
    row_groups.sort(key=lambda grp: _anchor_y(grp[0]))
    sorted_fields = sorted(candidate_fields, key=lambda f: f.rect[1])
    n_rows = len(row_groups)
    n_fields = len(sorted_fields)

    row_ys = [_anchor_y(grp[0]) for grp in row_groups]
    dp = [[float("inf")] * n_fields for _ in range(n_rows)]
    parent = [[-1] * n_fields for _ in range(n_rows)]
    for j in range(0, n_fields - n_rows + 1):
        dp[0][j] = abs(sorted_fields[j].rect[1] - row_ys[0])
    for r in range(1, n_rows):
        best_prev = float("inf")
        best_j = -1
        for j in range(r, n_fields - n_rows + r + 1):
            cand_cost = dp[r - 1][j - 1]
            if cand_cost < best_prev:
                best_prev = cand_cost
                best_j = j - 1
            dp[r][j] = best_prev + abs(sorted_fields[j].rect[1] - row_ys[r])
            parent[r][j] = best_j

    cur = min(range(n_rows - 1, n_fields), key=lambda j: (dp[n_rows - 1][j], j))
    chosen = [0] * n_rows
    for r in range(n_rows - 1, -1, -1):
        chosen[r] = cur
        cur = parent[r][cur]

    assignments = {a.id: sorted_fields[chosen[r]] for r, grp in enumerate(row_groups) for a in grp}
    for a in annots:
        results.append(emit_fn(a, assignments[a.id]))
        unmatched_annot_ids.discard(a.id)


def _assign_exact_bucket(
    annots: list[AnnotationRecord],
    candidate_fields: list[FieldRecord],
    results: list[MatchRecord],
    unmatched_annot_ids: set[str],
    emit_fn,
) -> None:
    """Pair one bucket's rows with its candidate fields (both non-empty).

    Row N takes field N, surplus rows pinning to the last field. With more
    fields than rows (> 1) on a single target page, pair by proximity instead.
    One shared anchor row stays on field 0; cross-page Y is not comparable.
    """
    annot_row = _assign_row_indices(annots)
    if (
        len(candidate_fields) > max(annot_row) + 1 > 1
        and len({f.page for f in candidate_fields}) == 1
    ):
        _prox_assign(annots, candidate_fields, results, unmatched_annot_ids, emit_fn, annot_row)
        return
    for annot, ridx in zip(annots, annot_row):
        results.append(emit_fn(annot, candidate_fields[min(ridx, len(candidate_fields) - 1)]))
        unmatched_annot_ids.discard(annot.id)


def _exact_pass(
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
    unmatched_annot_ids: set[str],
    exact_threshold: float,
    src_clusters: dict[str, list[list[int]]] | None = None,
    tgt_clusters: dict[str, list[list[int]]] | None = None,
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> list[MatchRecord]:
    """Pass 1: exact form_name (case-insensitive) + anchor_text == field label.

    The Nth annotation row of a (form, label) group, ordered by (page, y0), takes
    the Nth field; rows are bucketed by visit cluster (and page within it) so
    source visit N pairs with target visit N. Surplus single-page rows pin to the
    last field. Mutates `unmatched_annot_ids`.

    Labels are stripped but case-SENSITIVE: "Head Circumference" (form title) and
    "HEAD CIRCUMFERENCE" (sub-header) are distinct SDTM labels. Casing drift
    falls through to the case-insensitive fuzzy passes.
    """
    results: list[MatchRecord] = []

    annot_groups: dict[tuple[str, str], list[AnnotationRecord]] = defaultdict(list)
    for annot in annotations:
        if annot.id in unmatched_annot_ids and annot.anchor_text.strip():
            annot_groups[(_norm(annot.form_name), annot.anchor_text.strip())].append(annot)
    for group in annot_groups.values():
        group.sort(key=lambda a: (a.page, a.rect[1]))

    field_groups: dict[tuple[str, str], list[FieldRecord]] = defaultdict(list)
    for field in fields:
        if field.field_type != "checkbox":
            field_groups[(_norm(field.form_name), field.label.strip())].append(field)
    for key, group in field_groups.items():
        group.sort(key=lambda f: (f.page, f.rect[1]))
        # One field per label row (within 5px): a section_header and a text_field
        # often share a y, and the header is _apply_anchor_offset's anchor.
        deduped: list[FieldRecord] = []
        for f in group:
            if not deduped or f.page != deduped[-1].page or abs(f.rect[1] - deduped[-1].rect[1]) > 5.0:
                deduped.append(f)
        field_groups[key] = deduped

    # Direct callers may omit cluster maps.
    if src_clusters is None:
        src_clusters = _build_form_clusters(annotations, lambda a: _norm(a.form_name))
    if tgt_clusters is None:
        tgt_clusters = _build_form_clusters(fields, lambda f: _norm(f.form_name))

    def _emit_match(annot: AnnotationRecord, field: FieldRecord) -> MatchRecord:
        final_rect, placement_adjusted = place_annotation(annot, field, fields, _peer_index)
        return MatchRecord(
            annotation_id=annot.id,
            field_id=field.id,
            match_type="exact",
            confidence=exact_threshold,
            target_rect=final_rect,
            target_page=field.page,
            placement_adjusted=placement_adjusted,
            status="approved",
        )

    for (norm_form, norm_label), sorted_annots in annot_groups.items():
        sorted_fields = field_groups.get((norm_form, norm_label))
        if not sorted_fields:
            continue

        form_src_clusters = src_clusters.get(norm_form, [])
        form_tgt_clusters = tgt_clusters.get(norm_form, [])
        src_pages = {a.page for a in sorted_annots}

        if len(src_pages) == 1:
            # Single page: restrict candidates to the matching visit cluster, else a
            # label repeated across visits always resolves to the first visit.
            src_pg = next(iter(src_pages))
            src_ci = _cluster_of(src_pg, form_src_clusters)
            tgt_ci = _map_cluster_idx(src_ci, len(form_tgt_clusters))
            src_cluster_pages = _cluster_pages(form_src_clusters, src_ci) or []
            tgt_cluster_pages = _cluster_pages(form_tgt_clusters, tgt_ci) or []
            tgt_cluster_page_set = set(tgt_cluster_pages)
            candidate_fields = (
                [f for f in sorted_fields if f.page in tgt_cluster_page_set] or sorted_fields
            )
            # Prefer the page at the same position in the cluster (src p.31 in [29-32]
            # is tgt [30-33] p.32) when page counts match, else the same page number.
            tgt_page = src_pg
            if tgt_cluster_pages and len(src_cluster_pages) == len(tgt_cluster_pages):
                # pi == 0: an override removed src_pg from every cluster.
                src_pi = _cluster_rank(src_pg, form_src_clusters)[1]
                if 1 <= src_pi <= len(tgt_cluster_pages):
                    tgt_page = tgt_cluster_pages[src_pi - 1]
            page_fields = [f for f in candidate_fields if f.page == tgt_page]
            if page_fields and len(page_fields) >= len(sorted_annots):
                if len(sorted_annots) == 1:
                    anchor_y = _anchor_y(sorted_annots[0])
                    candidate_fields = sorted(page_fields, key=lambda f: abs(f.rect[1] - anchor_y))
                else:
                    # Document order, so row N takes field N; proximity to one anchor
                    # would bias every row toward the same top field.
                    candidate_fields = sorted(page_fields, key=lambda f: f.rect[1])
            _assign_exact_bucket(
                sorted_annots, candidate_fields, results, unmatched_annot_ids, _emit_match
            )
            continue

        # Multi-page: bucket both sides by (cluster_idx, page_in_cluster_idx).
        annots_by_crank: dict[tuple[int, int], list[AnnotationRecord]] = defaultdict(list)
        for a in sorted_annots:
            crank = _cluster_rank(a.page, form_src_clusters) if form_src_clusters else (1, 0)
            annots_by_crank[crank].append(a)

        fields_by_crank: dict[tuple[int, int], list[FieldRecord]] = defaultdict(list)
        for f in sorted_fields:
            crank = _cluster_rank(f.page, form_tgt_clusters) if form_tgt_clusters else (1, 0)
            fields_by_crank[crank].append(f)

        # Label-rank fallback: the Kth label-bearing page of a source cluster maps
        # to the Kth of the target cluster.
        src_label_ranks = _cluster_label_ranks(sorted_annots, form_src_clusters)
        tgt_label_ranks = _cluster_label_ranks(sorted_fields, form_tgt_clusters)
        fields_by_lrank: dict[tuple[int, int], list[FieldRecord]] = defaultdict(list)
        for f in sorted_fields:
            ci = _cluster_of(f.page, form_tgt_clusters)
            fields_by_lrank[(ci, tgt_label_ranks[ci][f.page])].append(f)

        consumed_tgt_cranks: set[tuple[int, int]] = set()  # no double assignment

        for (src_ci, src_pi), crank_annots in sorted(annots_by_crank.items()):
            tgt_ci = _map_cluster_idx(src_ci, len(form_tgt_clusters))
            n_tgt_pages = len(_cluster_pages(form_tgt_clusters, tgt_ci) or [])
            rank_fields: list[FieldRecord] | None = None

            # 1. Nearest unconsumed page position in the cluster, earlier on ties.
            for pi in sorted(range(1, n_tgt_pages + 1), key=lambda i: abs(i - src_pi)):
                if (tgt_ci, pi) not in consumed_tgt_cranks and fields_by_crank.get((tgt_ci, pi)):
                    rank_fields = fields_by_crank[(tgt_ci, pi)]
                    consumed_tgt_cranks.add((tgt_ci, pi))
                    break

            # 2. Label rank, for pages the position walk cannot reach (6 source vs
            #    18 target pages: source p3/p4 must map to target p103/p112).
            if not rank_fields:
                lrank = src_label_ranks.get(src_ci, {}).get(crank_annots[0].page)
                rank_fields = fields_by_lrank.get((tgt_ci, lrank))

            if rank_fields:  # else unmatched: falls through to later passes
                _assign_exact_bucket(
                    crank_annots, rank_fields, results, unmatched_annot_ids, _emit_match
                )

    return results


def _fuzzy_same_form_pass(
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
    unmatched_annot_ids: set[str],
    threshold_pct: float,
    visit_boost: float,
    src_rank_map: dict,
    tgt_rank_map: dict,
    src_clusters: dict[str, list[list[int]]] | None = None,
    tgt_clusters: dict[str, list[list[int]]] | None = None,
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> list[MatchRecord]:
    """Pass 2: bipartite fuzzy match within the same form_name and visit.

    With cluster maps, annotations of a source visit cluster compete only for
    fields of the corresponding target cluster; otherwise group by (form, page
    rank). Unmatched annotations fall through to Pass 3.
    """
    eligible_annots = [
        a for a in annotations
        if a.id in unmatched_annot_ids and a.anchor_text.strip() != ""
    ]
    results: list[MatchRecord] = []
    fields_by_form: dict[str, list[FieldRecord]] = defaultdict(list)
    for f in fields:
        if f.field_type != "checkbox":
            fields_by_form[_norm(f.form_name)].append(f)
    annots_by_key: dict[tuple[str, int], list[AnnotationRecord]] = defaultdict(list)

    if src_clusters and tgt_clusters:
        for a in eligible_annots:
            form = _norm(a.form_name)
            annots_by_key[(form, _cluster_of(a.page, src_clusters.get(form, [])))].append(a)

        for (form, src_ci), grp_annots in annots_by_key.items():
            form_tgt_clusters = tgt_clusters.get(form, [])
            pages = _cluster_pages(
                form_tgt_clusters, _map_cluster_idx(src_ci, len(form_tgt_clusters))
            )
            page_set = set(pages) if pages is not None else None
            grp_fields = [
                f for f in fields_by_form.get(form, []) if page_set is None or f.page in page_set
            ]
            results += _fuzzy_match_group(
                grp_annots, grp_fields, fields, unmatched_annot_ids,
                threshold_pct, visit_boost, _peer_index,
            )
    else:
        for a in eligible_annots:
            form = _norm(a.form_name)
            annots_by_key[(form, src_rank_map.get(form, {}).get(a.page, 0))].append(a)

        for (form, src_rank), grp_annots in annots_by_key.items():
            grp_fields = [
                f for f in fields_by_form.get(form, [])
                if tgt_rank_map.get(form, {}).get(f.page, 0) == src_rank
            ]
            results += _fuzzy_match_group(
                grp_annots, grp_fields, fields, unmatched_annot_ids,
                threshold_pct, visit_boost, _peer_index,
            )

    return results


def _fuzzy_cross_form_pass(
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
    unmatched_annot_ids: set[str],
    threshold_pct: float,
    visit_boost: float,
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> list[MatchRecord]:
    """Pass 3: bipartite fuzzy match across all remaining fields, ignoring form_name."""
    eligible_annots = [
        a for a in annotations
        if a.id in unmatched_annot_ids and a.anchor_text.strip() != ""
    ]
    eligible_fields = [f for f in fields if f.field_type != "checkbox"]
    return _fuzzy_match_group(
        eligible_annots, eligible_fields, fields, unmatched_annot_ids,
        threshold_pct, visit_boost, _peer_index,
    )


def _position_pass(
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
    unmatched_annot_ids: set[str],
    source_page_dims: dict[int, tuple[float, float]],
    target_page_dims: dict[int, tuple[float, float]],
    position_fallback_confidence: float,
) -> list[MatchRecord]:
    """Pass 4: position-based placement. Domain labels use absolute rect."""
    results: list[MatchRecord] = []
    form_names_in_fields = {_norm(f.form_name) for f in fields}

    for annot in annotations:
        if annot.id not in unmatched_annot_ids:
            continue

        if annot.category == "domain_label":
            rect = list(annot.rect)
            tgt_dims = target_page_dims.get(annot.page, (0.0, 0.0))
        elif _norm(annot.form_name) in form_names_in_fields:
            src_dims = source_page_dims.get(annot.page, (595.0, 842.0))
            tgt_dims = target_page_dims.get(annot.page, src_dims)
            rect = _compute_scaled_rect(list(annot.rect), src_dims, tgt_dims)
        else:
            results.append(MatchRecord(
                annotation_id=annot.id,
                field_id=None,
                match_type="unmatched",
                confidence=0.0,
                target_rect=list(annot.rect),
                target_page=0,
                status="re-pairing",
            ))
            unmatched_annot_ids.discard(annot.id)
            continue

        clamped, placement_adjusted = _clamp_to_page(rect, *tgt_dims)
        results.append(MatchRecord(
            annotation_id=annot.id,
            field_id=None,
            match_type="position_only",
            confidence=position_fallback_confidence,
            target_rect=clamped,
            target_page=annot.page,
            placement_adjusted=placement_adjusted,
            status="re-pairing",
        ))
        unmatched_annot_ids.discard(annot.id)

    return results


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def match_annotations(
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
    profile: Profile,
    source_page_dims: dict[int, tuple[float, float]],
    target_page_dims: dict[int, tuple[float, float]],
    source_form_clusters: dict[str, list[list[int]]] | None = None,
    target_form_clusters: dict[str, list[list[int]]] | None = None,
) -> list[MatchRecord]:
    """Match source annotations to target fields via 4 cascading passes.

    Returns exactly one MatchRecord per annotation, in annotation order. Raises
    ValueError on duplicate annotation ids.

    source_form_clusters / target_form_clusters override the contiguity-derived
    visit clustering, e.g. pdf_utils.build_form_clusters_from_toc output when
    contiguous pages hold several visits split only by bookmarks.
    """
    if not annotations:
        return []
    duplicates = sorted(i for i, n in Counter(a.id for a in annotations).items() if n > 1)
    if duplicates:
        raise ValueError(f"Duplicate annotation id(s): {', '.join(duplicates)}")

    config = profile.matching_config
    visit_boost = config.visit_boost
    unmatched_annot_ids: set[str] = {a.id for a in annotations}
    results: list[MatchRecord] = []

    src_rank_map = _build_page_rank_map(annotations, lambda r: _norm(r.form_name))
    tgt_rank_map = _build_page_rank_map(fields, lambda r: _norm(r.form_name))
    src_clusters = _merge_form_clusters(
        _build_form_clusters(annotations, lambda r: _norm(r.form_name)),
        source_form_clusters,
    )
    tgt_clusters = _merge_form_clusters(
        _build_form_clusters(fields, lambda r: _norm(r.form_name)),
        target_form_clusters,
    )

    peer_index = _build_peer_index(fields)

    results += _exact_pass(
        annotations, fields, unmatched_annot_ids, config.exact_threshold,
        src_clusters=src_clusters, tgt_clusters=tgt_clusters, _peer_index=peer_index,
    )
    results += _fuzzy_same_form_pass(
        annotations, fields, unmatched_annot_ids,
        config.fuzzy_same_form_threshold * 100, visit_boost,
        src_rank_map, tgt_rank_map,
        src_clusters=src_clusters, tgt_clusters=tgt_clusters, _peer_index=peer_index,
    )
    results += _fuzzy_cross_form_pass(
        annotations, fields, unmatched_annot_ids,
        config.fuzzy_cross_form_threshold * 100, visit_boost, _peer_index=peer_index,
    )
    results += _position_pass(
        annotations, fields, unmatched_annot_ids,
        source_page_dims, target_page_dims, config.position_fallback_confidence,
    )

    annot_order = {a.id: i for i, a in enumerate(annotations)}
    results.sort(key=lambda r: annot_order.get(r.annotation_id, 0))
    return results


def apply_manual_match(
    matches: list[MatchRecord],
    annotation_id: str,
    field_id: str,
    target_rect: list[float],
    target_page: int,
    placement_adjusted: bool = False,
) -> list[MatchRecord]:
    """Return a new list with the specified annotation updated to a manual match.

    Raises ValueError if annotation_id is not found in matches.
    """
    idx = next(
        (i for i, m in enumerate(matches) if m.annotation_id == annotation_id),
        None,
    )
    if idx is None:
        raise ValueError(f"annotation_id '{annotation_id}' not found in matches")
    updated = list(matches)
    updated[idx] = matches[idx].model_copy(
        update={
            "field_id": field_id,
            "match_type": "manual",
            "target_rect": target_rect,
            "target_page": target_page,
            "status": "approved",
            "placement_adjusted": placement_adjusted,
        }
    )
    return updated


def batch_approve_exact(matches: list[MatchRecord]) -> list[MatchRecord]:
    """Return a new list with all 'exact' matches set to status='approved'."""
    return [
        m.model_copy(update={"status": "approved"}) if m.match_type == "exact" else m
        for m in matches
    ]


def compute_target_rect(
    annot: AnnotationRecord,
    field: FieldRecord,
    all_fields: list[FieldRecord],
) -> list[float]:
    """Return the guarded target_rect for a manual re-pair (see place_annotation)."""
    return place_annotation(annot, field, all_fields)[0]


# ---------------------------------------------------------------------------
# Arrow/line connector resolution
# ---------------------------------------------------------------------------
# Runs at Phase 4 (Generate) against the final approved matches, not at Phase 3
# (plan D2): arrows have no review UI, and CSV import, batch approve or manual
# re-pair would otherwise leave them stale.

_ARROW_HEAD_SEARCH_INFLATE_PT = 30.0
_ARROW_SKIP_DUPLICATE_PARENT_ANNOTATION_ID = "duplicate_parent_annotation_id"

# Candidate C (transformed_proximity) guards, AHR-2 locked: ALL must hold or C
# defers to fuzzy_on_page (B). AHR-1 seed values, not yet validated on a diverse
# sample (AHR-4), so do NOT call this path "high precision".
_ARROW_TRANSFORM_RADIUS_PT = 60.0        # max mapped-point -> candidate-center distance
_ARROW_TRANSFORM_TEXT_THRESHOLD = 60.0   # min token_sort_ratio(head_text, candidate) (0-100)
_ARROW_TRANSFORM_MARGIN_PT = 6.0         # min (runner_up_dist - winner_dist); must exceed the
                                         # <=5pt near-tie band that hit 28% of AHR-1's C hits
_ARROW_TRANSFORM_SCALE_TOLERANCE = 0.05  # max |target/source rect scale - 1.0| before deferring

# B: rapidfuzz score points within which blocks tie, broken by distance to the
# parent's placed target_rect.
_ARROW_FUZZY_TIE_EPSILON = 1.0

# QC reason (plan D8): parent and head_text fine, but C and B both missed.
_ARROW_SKIP_NO_HEAD_MATCH = "head_outside_radius_and_fuzzy"


def _rect_center(rect) -> tuple[float, float]:
    return ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)


def _point_dist(p, q) -> float:
    return math.hypot(p[0] - q[0], p[1] - q[1])


def _rects_overlap(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _transform_head_point(
    head_vertex: tuple[float, float],
    source_rect: list[float],
    target_rect: list[float],
) -> tuple[float, float]:
    """Map head_vertex by the parent's source -> target top-left translation.

    D1: only this transformed point is ever compared to target rects.
    """
    dx = head_vertex[0] - source_rect[0]
    dy = head_vertex[1] - source_rect[1]
    return (target_rect[0] + dx, target_rect[1] + dy)


def _rect_scale_mismatch(
    source_rect: list[float], target_rect: list[float], tolerance: float
) -> bool:
    """True if source -> target placement scales width or height beyond tolerance,
    making C's translation-only transform untrustworthy. Degenerate, inverted or
    non-finite rects count as a mismatch (defer to B).
    """
    if not (_is_finite_rect4(source_rect) and _is_finite_rect4(target_rect)):
        return True
    sw = source_rect[2] - source_rect[0]
    sh = source_rect[3] - source_rect[1]
    if sw <= 0 or sh <= 0:
        return True
    tw = target_rect[2] - target_rect[0]
    th = target_rect[3] - target_rect[1]
    return abs(tw / sw - 1.0) > tolerance or abs(th / sh - 1.0) > tolerance


def _resolve_transformed_proximity(
    arrow: ArrowRecord,
    parent_match: MatchRecord,
    parent_annot: AnnotationRecord,
    page_fields: list[FieldRecord],
    blocks: list[tuple[float, float, float, float, str]],
    min_sim: float = _ARROW_TRANSFORM_TEXT_THRESHOLD,
) -> ArrowMatch | None:
    """Candidate C (AHR-2). Return a transformed_proximity ArrowMatch iff the scale,
    radius, text-compatibility and locality-margin guards all hold, else None.
    """
    source_rect = parent_annot.rect
    target_rect = parent_match.target_rect
    if _rect_scale_mismatch(source_rect, target_rect, _ARROW_TRANSFORM_SCALE_TOLERANCE):
        return None

    mapped = _transform_head_point(arrow.head_vertex, source_rect, target_rect)

    # Only in-radius, text-compatible fields and blocks compete. Best text match
    # wins (stacked "Abnormal, CS" / "Abnormal, not CS" are near-compatible and
    # nearest-by-center can be the wrong row); distance breaks ties.
    query = arrow.head_text.strip()
    items = [(tuple(f.rect), f.label, True) for f in page_fields]
    items += [((b[0], b[1], b[2], b[3]), b[4], False) for b in blocks]
    candidates = [
        (dist, rect, sim, is_field)
        for rect, text, is_field in items
        if (dist := _point_dist(mapped, _rect_center(rect))) <= _ARROW_TRANSFORM_RADIUS_PT
        and (sim := fuzz.token_sort_ratio(query, text.strip())) >= min_sim
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda c: (-c[2], c[0]))

    win_dist, win_rect, text_sim, win_is_field = candidates[0]
    # A field and a text block overlapping each other are one item seen twice; two
    # overlapping fields (or blocks) are real competitors.
    rivals = [
        c for c in candidates[1:]
        if not (c[3] != win_is_field and _rects_overlap(win_rect, c[1]))
    ]
    # Locality margin between text-equal candidates.
    if any(c[2] == text_sim and c[0] - win_dist < _ARROW_TRANSFORM_MARGIN_PT for c in rivals):
        return None
    # A nearer compatible label (option reworded here, exact text kept in another
    # column) is ambiguous: defer to B, whose hits are flagged for review.
    if any(c[0] < win_dist for c in rivals):
        return None

    return ArrowMatch(
        arrow_id=arrow.arrow_id,
        target_page=parent_match.target_page,
        target_field_id=parent_match.field_id,
        head_target_rect=win_rect,
        head_match_method="transformed_proximity",
        head_confidence=text_sim / 100.0,
    )


def _resolve_fuzzy_on_page(
    arrow: ArrowRecord,
    parent_match: MatchRecord,
    blocks: list[tuple[float, float, float, float, str]],
    threshold: float,
) -> ArrowMatch | None:
    """fuzzy_on_page (B, AHR-2): best blocks >= threshold on the whole page,
    ties broken by proximity to the parent's placed target_rect.

    B has a known ~2/88 wrong-row rate (AHR-1), so its hits are surfaced
    review_recommended in QC (writer._write_arrows).
    """
    query = arrow.head_text.strip()
    scored = [(fuzz.token_sort_ratio(query, b[4].strip()), b) for b in blocks]
    hits = [(s, b) for s, b in scored if s >= threshold]
    if not hits:
        return None
    best_score = max(s for s, _ in hits)
    ref_center = _rect_center(parent_match.target_rect)
    score, block = min(
        (h for h in hits if h[0] >= best_score - _ARROW_FUZZY_TIE_EPSILON),
        key=lambda sb: _point_dist(_rect_center(sb[1]), ref_center),
    )
    return ArrowMatch(
        arrow_id=arrow.arrow_id,
        target_page=parent_match.target_page,
        target_field_id=parent_match.field_id,
        head_target_rect=(block[0], block[1], block[2], block[3]),
        head_match_method="fuzzy_on_page",
        head_confidence=score / 100.0,
    )


def _unresolved_arrow_match(arrow_id: str, skip_reason: str | None = None) -> ArrowMatch:
    return ArrowMatch(
        arrow_id=arrow_id,
        target_page=None,
        target_field_id=None,
        head_target_rect=None,
        head_match_method="unresolved",
        head_confidence=0.0,
        skip_reason=skip_reason,
    )


def _duplicated_annotation_ids(matches: list[MatchRecord]) -> set[str]:
    """Annotation ids appearing more than once: their parent is ambiguous (plan D8)."""
    return {i for i, n in Counter(m.annotation_id for m in matches).items() if n > 1}


def _best_fuzzy_block(
    query: str,
    blocks: list[tuple[float, float, float, float, str]],
    threshold: float,
) -> tuple[float, tuple[float, float, float, float]] | None:
    """Return (score, rect) of the best block >= threshold, else None.

    None too when two blocks tie for best (e.g. "Yes" of adjacent questions):
    text alone cannot pick, so defer to Pass C, which uses position.
    """
    scored = sorted(
        ((fuzz.token_sort_ratio(query, text.strip()), (x0, y0, x1, y1))
         for x0, y0, x1, y1, text in blocks),
        key=lambda sr: -sr[0],
    )
    if not scored or scored[0][0] < threshold:
        return None
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - _ARROW_FUZZY_TIE_EPSILON:
        return None
    return scored[0]


def _eligible_parent(
    annotation_id: str | None, annot_id_to_match: dict[str, MatchRecord]
) -> MatchRecord | None:
    """Return the MatchRecord an arrow can be resolved against, else None.

    position_only parents have no field but a real placement, so they keep their
    arrows (writer gates on D5).
    """
    parent = annot_id_to_match.get(annotation_id)
    if parent is None or (parent.field_id is None and parent.match_type != "position_only"):
        return None
    return parent if _is_valid_rect(parent.target_rect) else None


def resolve_arrows(
    arrows: list[ArrowRecord],
    matches: list[MatchRecord],
    fields: list[FieldRecord],
    target_pdf_path: Path,
    profile: Profile,
    annotations: list[AnnotationRecord] | None = None,
) -> list[ArrowMatch]:
    """Resolve each arrow's head endpoint against the target CRF text.

    AHR-2 locked cascade:
    fuzzy_in_field -> transformed_proximity (C) -> fuzzy_on_page (B) -> unresolved

    - Parent: the MatchRecord of tail_annotation_id, any status (the write pass
      gates on whether it was written). A duplicate annotation_id is unresolved
      with skip_reason "duplicate_parent_annotation_id" (plan D8).
    - A: head_text against blocks within 30pt of the parent's target_rect.
    - C: see _resolve_transformed_proximity. Skipped without `annotations` (the
      parent's source rect).
    - B: see _resolve_fuzzy_on_page.
    - Else unresolved, with skip_reason "head_outside_radius_and_fuzzy" when C ran
      and both C and B missed.

    D1: raw source coordinates are never compared to target rects.
    head_target_rect is the matched block or field box; target_field_id and
    target_page come from the parent.
    """
    if not arrows:
        return []

    threshold = profile.arrows.head_fuzzy_threshold * 100.0  # rapidfuzz uses 0-100

    duplicated_ids = _duplicated_annotation_ids(matches)
    annot_id_to_match = {
        m.annotation_id: m for m in matches if m.annotation_id not in duplicated_ids
    }
    # Parent *source* rects for Pass C.
    annot_by_id: dict[str, AnnotationRecord] = {a.id: a for a in (annotations or [])}

    fields_by_page: dict[int, list[FieldRecord]] = defaultdict(list)
    for f in fields:
        fields_by_page[f.page].append(f)

    needed_pages = {
        parent.target_page
        for arrow in arrows
        if arrow.head_text.strip()
        and (parent := _eligible_parent(arrow.tail_annotation_id, annot_id_to_match))
    }

    # Target PDF text blocks for the needed pages, keyed by 1-indexed page number.
    page_blocks_cache: dict[int, list[tuple[float, float, float, float, str]]] = {}
    doc = fitz.open(str(target_pdf_path))
    try:
        for page_num in sorted(needed_pages):
            if not 1 <= page_num <= doc.page_count:
                continue
            # Span-level blocks (same source extract_arrows uses for head_text):
            # page.get_text("blocks") glues radio glyphs onto labels ("No\n○").
            page_blocks_cache[page_num] = [
                (float(b["rect"][0]), float(b["rect"][1]),
                 float(b["rect"][2]), float(b["rect"][3]), b["text"])
                for b in get_text_blocks(doc[page_num - 1])
            ]
    finally:
        doc.close()

    results: list[ArrowMatch] = []
    for arrow in arrows:
        parent_match = _eligible_parent(arrow.tail_annotation_id, annot_id_to_match)
        query = arrow.head_text.strip()
        # None also when target_page is outside the PDF (or 0). An empty page
        # ([]) goes on: candidate C can still match a FieldRecord by geometry.
        blocks = (
            page_blocks_cache.get(parent_match.target_page) if parent_match and query else None
        )
        if blocks is None:
            results.append(_unresolved_arrow_match(
                arrow.arrow_id,
                skip_reason=_ARROW_SKIP_DUPLICATE_PARENT_ANNOTATION_ID
                if arrow.tail_annotation_id in duplicated_ids else None,
            ))
            continue

        target_page = parent_match.target_page
        page_fields = fields_by_page.get(target_page, [])

        # Pass A: fuzzy match within blocks intersecting the inflated parent rect.
        infl = _ARROW_HEAD_SEARCH_INFLATE_PT
        px0 = parent_match.target_rect[0] - infl
        py0 = parent_match.target_rect[1] - infl
        px1 = parent_match.target_rect[2] + infl
        py1 = parent_match.target_rect[3] + infl
        in_field_blocks = [
            b for b in blocks
            if not (b[2] < px0 or b[0] > px1 or b[3] < py0 or b[1] > py1)
        ]
        hit = _best_fuzzy_block(query, in_field_blocks, threshold)
        # A label repeated elsewhere on the page (e.g. "Yes") may be the real
        # destination of a long connector: let position-aware Pass C decide.
        if hit is not None and sum(
            fuzz.token_sort_ratio(query, b[4].strip()) >= hit[0] - _ARROW_FUZZY_TIE_EPSILON
            for b in blocks
        ) > 1:
            hit = None
        if hit is not None:
            score, rect = hit
            results.append(ArrowMatch(
                arrow_id=arrow.arrow_id,
                target_page=target_page,
                target_field_id=parent_match.field_id,
                head_target_rect=rect,
                head_match_method="fuzzy_in_field",
                head_confidence=score / 100.0,
            ))
            continue

        # Pass C.
        parent_annot = annot_by_id.get(arrow.tail_annotation_id)
        if parent_annot is not None:
            # After a Pass A tie, C may only choose among labels as good as the
            # tied ones, never a weaker page-wide match (e.g. "None" for "No").
            a_best = max(
                (fuzz.token_sort_ratio(query, b[4].strip()) for b in in_field_blocks),
                default=0.0,
            )
            min_sim = (
                a_best - _ARROW_FUZZY_TIE_EPSILON if a_best >= threshold
                else _ARROW_TRANSFORM_TEXT_THRESHOLD
            )
            c_match = _resolve_transformed_proximity(
                arrow, parent_match, parent_annot, page_fields, blocks, min_sim,
            )
            if c_match is not None:
                results.append(c_match)
                continue

        # Pass B.
        b_match = _resolve_fuzzy_on_page(arrow, parent_match, blocks, threshold)
        if b_match is not None:
            results.append(b_match)
            continue

        # Plan D8: the reason names C and B, so only use it when C ran and the page
        # had fields or blocks to miss; otherwise the generic None.
        searched = bool(blocks) or bool(page_fields)
        residual = (
            _ARROW_SKIP_NO_HEAD_MATCH
            if parent_annot is not None and searched
            else None
        )
        results.append(_unresolved_arrow_match(arrow.arrow_id, skip_reason=residual))

    return results
