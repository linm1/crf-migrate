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

from src.models import AnnotationRecord, ArrowMatch, ArrowRecord, FieldRecord, MatchRecord
from src.pdf_utils import get_text_blocks
from src.profile_models import Profile

_norm = lambda s: s.strip().lower()  # noqa: E731


def _build_page_rank_map(records: list, key_fn) -> dict:
    """Return {norm_form_name: {page_number: page_rank}} with 1-based ranks.

    Page rank is the relative order in which a form appears across pages,
    sorted by ascending page number. Computed independently per record list
    (annotations or fields). Records must have .form_name and .page attributes.
    """
    form_pages: dict[str, list[int]] = {}
    for r in records:
        nf = key_fn(r)
        if nf not in form_pages:
            form_pages[nf] = []
        if r.page not in form_pages[nf]:
            form_pages[nf].append(r.page)
    return {
        nf: {pg: rank + 1 for rank, pg in enumerate(sorted(pages))}
        for nf, pages in form_pages.items()
    }


def _build_form_clusters(records: list, key_fn) -> dict[str, list[list[int]]]:
    """Return {norm_form_name: list_of_clusters} where each cluster is a sorted
    list of contiguous page numbers belonging to that form.

    A page joins the current cluster when its number is exactly last_page + 1;
    otherwise a new cluster starts. Strict adjacency captures the structural
    signal that non-contiguous pages belong to different visits.
    """
    form_pages: dict[str, list[int]] = {}
    for r in records:
        nf = key_fn(r)
        if nf not in form_pages:
            form_pages[nf] = []
        if r.page not in form_pages[nf]:
            form_pages[nf].append(r.page)

    result: dict[str, list[list[int]]] = {}
    for nf, pages in form_pages.items():
        sorted_pages = sorted(pages)
        clusters: list[list[int]] = []
        for pg in sorted_pages:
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

    For each form in override, intersect the override page ranges with the
    pages already present in derived[form] to produce the same-form cluster
    list restricted to pages that actually carry records. Empty override
    clusters are dropped. Forms absent from override keep their derived
    clustering unchanged.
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


def _apply_anchor_offset(
    annot_rect: list[float],
    anchor_rect: list[float],
    field_rect: list[float],
) -> list[float]:
    """Compute target_rect by replicating the source offset between an annotation
    and its anchor text label onto the target field label position.

    The annotation's width and height are preserved from the source.

    Args:
        annot_rect:  Source annotation bounding box [x0, y0, x1, y1].
        anchor_rect: Source anchor text label bounding box [x0, y0, x1, y1].
        field_rect:  Target field label bounding box [x0, y0, x1, y1].

    Returns:
        Target annotation bounding box [x0, y0, x1, y1].
    """
    dx = annot_rect[0] - anchor_rect[0]
    dy = annot_rect[1] - anchor_rect[1]
    w = annot_rect[2] - annot_rect[0]
    h = annot_rect[3] - annot_rect[1]
    x0 = field_rect[0] + dx
    y0 = field_rect[1] + dy
    return [x0, y0, x0 + w, y0 + h]


def _is_oob(rect: list[float], page_w: float, page_h: float) -> bool:
    """Return True if rect falls outside [0, page_w] x [0, page_h].

    Skipped when page_w or page_h is 0 (unknown dimensions).
    """
    if page_w <= 0 or page_h <= 0:
        return False
    return rect[0] < 0 or rect[1] < 0 or rect[2] > page_w or rect[3] > page_h


def _is_finite_rect4(rect: list[float]) -> bool:
    """Return True iff rect has 4 finite coordinates."""
    return len(rect) == 4 and all(math.isfinite(v) for v in rect)


def _is_valid_rect(rect: list[float]) -> bool:
    """Return True iff rect has 4 finite coords with positive width and height."""
    return _is_finite_rect4(rect) and rect[2] > rect[0] and rect[3] > rect[1]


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

    If target_rect is out-of-bounds:
      1. Find all fields on the same page with the same label (case-insensitive).
      2. Use the leftmost one (smallest rect[0]) as the fallback origin.
      3. If annot_rect is provided, preserve the source annotation's w×h.
    Then always apply _clamp_to_page as a final safety net.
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
) -> tuple[list[float], bool]:
    """Return (target_rect, was_adjusted) for placing annot against field.

    The one placement rule shared by the matching passes and manual re-pair:
    anchor offset (or field.rect without an anchor), OOB guard, dimension guard.
    """
    return _place_annotation(annot, field, all_fields)


def _place_annotation(
    annot: AnnotationRecord,
    field: FieldRecord,
    all_fields: list[FieldRecord],
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> tuple[list[float], bool]:
    """place_annotation with an optional pre-built peer index."""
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
    """Return a visit similarity score between two visit label strings.

    Returns:
        1.0  — both non-empty and equal (case-insensitive)
        0.5  — both non-empty and one contains the other (case-insensitive)
        0.0  — either is empty, or no containment relationship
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

    Lowercases both sides before scoring: rapidfuzz.token_sort_ratio is
    case-sensitive by default, and the exact pass is now case-sensitive too,
    so fuzzy must absorb any case drift between source anchor_text and
    target field label.
    """
    raw = fuzz.token_sort_ratio(annot.anchor_text.lower(), field.label.lower())
    boost = visit_boost * _visit_match(annot.visit, field.visit)
    return raw + boost


def _adjusted_score(annot: AnnotationRecord, field: FieldRecord, visit_boost: float) -> float:
    """Backwards-compatible alias for compute_fuzzy_score."""
    return compute_fuzzy_score(annot, field, visit_boost)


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

    Only cells >= threshold_pct can be paired. Each connected component of
    that bipartite graph is solved on its own, so unrelated blocks stay small.
    Scores must be non-negative.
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

    Cells where score < threshold are zeroed out; if the matrix is all-zero
    the function returns early to avoid spurious zero-score assignments.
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
        final_rect, placement_adjusted = _place_annotation(annot, field, all_fields, _peer_index)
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


def _prox_assign(
    annots,
    candidate_fields,
    results,
    unmatched_annot_ids,
    emit_fn,
    row_y_fn,
    annot_row: list[int] | None = None,
):
    """Assign each sibling row of annotations to an order-preserving target field.

    Used when candidate_fields outnumber distinct anchor rows so row-index
    arithmetic (which starts at index 0) does not pull annotations onto top
    header fields. Solves exact minimum total vertical L1 distance via O(R*F)
    dynamic programming over sibling rows (annotations within 5 px share one
    field slot) and strictly increasing field indices in Y order.
    """
    if not annots or not candidate_fields:
        return

    if annot_row is not None:
        by_row: dict[int, list[AnnotationRecord]] = defaultdict(list)
        for a, ridx in zip(annots, annot_row):
            by_row[ridx].append(a)
        row_groups = [
            sorted(by_row[ridx], key=row_y_fn)
            for ridx in sorted(by_row)
        ]
    else:
        order = sorted(range(len(annots)), key=lambda i: row_y_fn(annots[i]))
        row_groups = []
        prev_y: float | None = None
        for i in order:
            a = annots[i]
            y = row_y_fn(a)
            if prev_y is None or (y - prev_y) > 5.0:
                row_groups.append([a])
            else:
                row_groups[-1].append(a)
            prev_y = y

    row_groups.sort(key=lambda grp: row_y_fn(grp[0]))
    sorted_fields = sorted(candidate_fields, key=lambda f: f.rect[1])
    n_rows = len(row_groups)
    n_fields = len(sorted_fields)

    if n_fields <= n_rows:
        chosen = [min(r, n_fields - 1) for r in range(n_rows)]
    else:
        row_ys = [row_y_fn(grp[0]) for grp in row_groups]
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

        last_j = min(range(n_rows - 1, n_fields), key=lambda j: (dp[n_rows - 1][j], j))
        chosen = [0] * n_rows
        cur = last_j
        for r in range(n_rows - 1, -1, -1):
            chosen[r] = cur
            cur = parent[r][cur]

    assignments: dict[str, "FieldRecord"] = {}
    for r, grp in enumerate(row_groups):
        fld = sorted_fields[chosen[r]]
        for a in grp:
            assignments[a.id] = fld

    for a in annots:
        results.append(emit_fn(a, assignments[a.id]))
        unmatched_annot_ids.discard(a.id)


def _exact_pass(
    annotations: list[AnnotationRecord],
    fields: list[FieldRecord],
    unmatched_annot_ids: set[str],
    exact_threshold: float,
    src_clusters: dict[str, list[list[int]]] | None = None,
    tgt_clusters: dict[str, list[list[int]]] | None = None,
    _peer_index: dict[tuple[int, str], list[FieldRecord]] | None = None,
) -> list[MatchRecord]:
    """Pass 1: exact form_name + anchor_text == field label (case-insensitive).

    For annotations and fields that share the same form and label, the Nth
    annotation (sorted globally by page then y0) is paired with the Nth field
    (sorted globally by page then y0). If annotations outnumber fields and all
    source annotations share one page (same-page repeating rows with a single
    target field), extras are pinned to the last field. Otherwise surplus
    annotations fall through to later passes. Mutates `unmatched_annot_ids`
    in place.

    When src_clusters/tgt_clusters are provided the multi-page branch buckets
    by (cluster_idx, page_in_cluster_idx) so that repeating forms (one cluster
    per visit) are aligned at the visit level, not just at the full-form level.
    """
    results: list[MatchRecord] = []

    # Case-sensitive label key for exact_pass only. Annotation migration assumes
    # source/target CRFs use the same label casing; "Head Circumference" (form
    # title) and "HEAD CIRCUMFERENCE" (sub-header) are distinct SDTM labels that
    # case-insensitive matching incorrectly conflates. form_name stays case-
    # insensitive (vendors vary). If casing drifts the annotation falls through
    # to the fuzzy passes, which remain case-insensitive.
    _label_key = lambda s: s.strip()  # noqa: E731

    # Build (norm_form, label) -> [annotations sorted by (page, y0)]
    annot_groups: dict[tuple[str, str], list[AnnotationRecord]] = {}
    for annot in annotations:
        if annot.id not in unmatched_annot_ids:
            continue
        if not annot.anchor_text.strip():
            continue
        key = (_norm(annot.form_name), _label_key(annot.anchor_text))
        annot_groups.setdefault(key, []).append(annot)
    for key in annot_groups:
        annot_groups[key].sort(key=lambda a: (a.page, a.rect[1]))

    # Build (norm_form, label) -> [fields sorted by (page, y0)]
    # Deduplicate fields that share the same (form, label, page, y_row): when a label
    # row produces both a section_header and a text_field at the same y, keep only the
    # first one encountered after sorting — section_header is the positional anchor used
    # by _apply_anchor_offset, so it is always the correct match target.
    field_groups: dict[tuple[str, str], list[FieldRecord]] = {}
    for field in fields:
        if field.field_type == "checkbox":
            continue
        key = (_norm(field.form_name), _label_key(field.label))
        field_groups.setdefault(key, []).append(field)
    for key in field_groups:
        field_groups[key].sort(key=lambda f: (f.page, f.rect[1], 0 if f.field_type != "checkbox" else 1))
        # Remove duplicate rows: drop any field whose (page, y0) is within 5px of its predecessor
        deduped: list[FieldRecord] = []
        for f in field_groups[key]:
            if not deduped or f.page != deduped[-1].page or abs(f.rect[1] - deduped[-1].rect[1]) > 5.0:
                deduped.append(f)
        field_groups[key] = deduped

    # Fallback to full-form rank maps when cluster maps are not provided (e.g. direct
    # calls from tests that predate the cluster API).
    _src_clusters = src_clusters if src_clusters is not None else _build_form_clusters(
        annotations, lambda a: _norm(a.form_name)
    )
    _tgt_clusters = tgt_clusters if tgt_clusters is not None else _build_form_clusters(
        fields, lambda f: _norm(f.form_name)
    )

    def _emit_match(annot: AnnotationRecord, field: FieldRecord) -> MatchRecord:
        final_rect, placement_adjusted = _place_annotation(annot, field, fields, _peer_index)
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

    def _row_y(annot: AnnotationRecord) -> float:
        """Y used for row grouping. Prefers anchor_rect (semantic ground truth —
        the field the source author tied the annotation to). Falls back to the
        annotation's own rect Y when anchor_rect is missing.
        """
        return annot.anchor_rect[1] if annot.anchor_rect else annot.rect[1]

    def _assign_row_indices(annots: list[AnnotationRecord]) -> list[int]:
        """Assign a row index to each annotation.

        Annotations within 5 px of their predecessor on the same page share
        the same row slot (siblings).  A page change or a gap > 5 px increments
        the row counter. Grouping is driven by anchor Y so repeated labels at
        distinct anchor positions on one page (e.g. ION373-CS1 'Head
        Circumference' header at Y=76 + measurement row at Y=147) get
        distinct row indices and pair with distinct target fields.
        """
        # Sort annotations by (page, anchor Y) so row indices follow the
        # source-PDF ordering of distinct anchor positions, not the visually
        # drawn annotation box positions — which can be interleaved (e.g. the
        # domain_label box drawn near the header anchor at Y=76 even though
        # the SDTM mapping box is drawn lower).
        order = sorted(range(len(annots)), key=lambda i: (annots[i].page, _row_y(annots[i])))
        row_for: dict[int, int] = {}
        row_idx = 0
        prev_page: int | None = None
        prev_y: float | None = None
        for i in order:
            a = annots[i]
            y = _row_y(a)
            if prev_page is not None and (
                a.page != prev_page or abs(y - prev_y) > 5.0
            ):
                row_idx += 1
            row_for[i] = row_idx
            prev_page = a.page
            prev_y = y
        return [row_for[i] for i in range(len(annots))]

    def _resolve_tgt_cluster_idx(
        src_ci: int,
        n_src_clusters: int,
        n_tgt_clusters: int,
    ) -> int:
        """Map a source cluster index (1-based) to a target cluster index (1-based).

        Handles mismatched cluster counts per plan §5:
        - src=1, tgt>1: all source goes to first target cluster.
        - src>1, tgt=1: all source clusters collapse onto the lone target cluster.
        - both>1 unequal: pair by index, clip excess to last target cluster.
        """
        if n_src_clusters == 1 or n_tgt_clusters == 1:
            return min(src_ci, n_tgt_clusters)
        # Both > 1: pair by index, clip excess source to last target cluster.
        return min(src_ci, n_tgt_clusters)

    # Pair Nth source row -> Nth target field.
    # When annotations span a single source page the original "extras pin to last field"
    # behavior is preserved.  When annotations span multiple source pages they are first
    # bucketed by (cluster_idx, page_in_cluster_idx) so that source visit cluster N is
    # always paired against target visit cluster N.
    for (norm_form, norm_label), sorted_annots in annot_groups.items():
        sorted_fields = field_groups.get((norm_form, norm_label))
        if not sorted_fields:
            continue

        src_pages = {a.page for a in sorted_annots}

        if len(src_pages) == 1:
            # ── Single-page: restrict candidate fields to the same visit cluster ──
            # Without this restriction a label that exists in multiple target visit
            # clusters always resolves to the first occurrence in document order
            # (cluster 1), even when the annotation belongs to a later source visit.
            form_src_clusters = _src_clusters.get(norm_form, [])
            form_tgt_clusters = _tgt_clusters.get(norm_form, [])
            src_pg = next(iter(src_pages))
            n_src = len(form_src_clusters) if form_src_clusters else 1
            n_tgt = len(form_tgt_clusters) if form_tgt_clusters else 1
            src_ci = _cluster_rank(src_pg, form_src_clusters)[0] if form_src_clusters else 1
            tgt_ci = (
                min(src_ci, n_tgt)
                if (n_src == 1 or n_tgt == 1)
                else min(src_ci, n_tgt)
            )
            if form_tgt_clusters and 1 <= tgt_ci <= len(form_tgt_clusters):
                cluster_pages = set(form_tgt_clusters[tgt_ci - 1])
                cluster_fields = [f for f in sorted_fields if f.page in cluster_pages]
                candidate_fields = cluster_fields or sorted_fields
            else:
                candidate_fields = sorted_fields
            # Within the cluster, prefer fields on the page that corresponds to the
            # source annotation's cluster-relative position.
            # When src and tgt clusters have equal page counts, use cluster-pos mapping:
            #   src p.31 in [29-32] (pos 3) → tgt [30-33][2] = p.32 (not raw p.31).
            # When counts differ, fall back to raw page-number equality so the existing
            # "same-page fields win" behaviour is preserved for mismatched clusters.
            anchor_y = _row_y(sorted_annots[0]) if sorted_annots else None
            tgt_cluster_pages = (
                form_tgt_clusters[tgt_ci - 1]
                if form_tgt_clusters and 1 <= tgt_ci <= len(form_tgt_clusters)
                else []
            )
            src_cluster_pages = (
                form_src_clusters[src_ci - 1]
                if form_src_clusters and 1 <= src_ci <= len(form_src_clusters)
                else []
            )
            if tgt_cluster_pages and src_cluster_pages and len(src_cluster_pages) == len(tgt_cluster_pages):
                src_pi = _cluster_rank(src_pg, form_src_clusters)[1] if form_src_clusters else 1
                # src_pi == 0 means src_pg not in any cluster (cluster override removed it).
                # The 1 <= src_pi guard falls through to src_pg, preserving old behaviour.
                tgt_pi_page = (
                    tgt_cluster_pages[src_pi - 1]
                    if 1 <= src_pi <= len(tgt_cluster_pages)
                    else src_pg
                )
            else:
                tgt_pi_page = src_pg
            page_fields = [f for f in candidate_fields if f.page == tgt_pi_page]
            if page_fields and len(page_fields) >= len(sorted_annots):
                # Enough page-filtered fields for all annotations. Reorder them.
                if len(sorted_annots) == 1:
                    # Single annotation: proximity sort to its anchor Y (existing behaviour).
                    candidate_fields = sorted(
                        page_fields, key=lambda f: abs(f.rect[1] - (anchor_y or 0))
                    )
                else:
                    # Multiple annotations: sort by field Y (document order) so ridx N → field[N].
                    # Proximity-to-a-single-anchor-Y biases all rows toward the same top field.
                    candidate_fields = sorted(page_fields, key=lambda f: f.rect[1])
            annot_row = _assign_row_indices(sorted_annots)
            n_distinct_rows = (max(annot_row) + 1) if annot_row else 0
            _cand_pages = {f.page for f in candidate_fields}
            if (
                len(candidate_fields) > n_distinct_rows > 1
                and len(_cand_pages) == 1
            ):
                # More candidate fields than distinct anchor-Y rows, all on one
                # target page: use proximity so row K maps to the nearest field,
                # not always field[0].  Guards:
                #  - n_distinct_rows > 1: siblings sharing one anchor Y all
                #    belong to the same field (ridx=0 for all) — old path correct.
                #  - len(_cand_pages)==1: cross-page Y values are not comparable.
                _prox_assign(sorted_annots, candidate_fields, results,
                             unmatched_annot_ids, _emit_match, _row_y, annot_row=annot_row)
            else:
                for annot, ridx in zip(sorted_annots, annot_row):
                    field = candidate_fields[min(ridx, len(candidate_fields) - 1)]
                    results.append(_emit_match(annot, field))
                    unmatched_annot_ids.discard(annot.id)
        else:
            # ── Multi-page: bucket by (cluster_idx, page_in_cluster_idx) ──
            form_src_clusters = _src_clusters.get(norm_form, [])
            form_tgt_clusters = _tgt_clusters.get(norm_form, [])

            n_src = len(form_src_clusters) if form_src_clusters else 1
            n_tgt = len(form_tgt_clusters) if form_tgt_clusters else 1

            annots_by_crank: dict[tuple[int, int], list[AnnotationRecord]] = defaultdict(list)
            for a in sorted_annots:
                crank = _cluster_rank(a.page, form_src_clusters) if form_src_clusters else (1, 0)
                annots_by_crank[crank].append(a)

            fields_by_crank: dict[tuple[int, int], list[FieldRecord]] = defaultdict(list)
            for f in sorted_fields:
                crank = _cluster_rank(f.page, form_tgt_clusters) if form_tgt_clusters else (1, 0)
                fields_by_crank[crank].append(f)

            # Pre-compute per-cluster label-rank maps for the label-rank fallback.
            # For each cluster pair (src_ci → tgt_ci), rank pages that carry this label
            # within that cluster. label-rank-K in src → label-rank-K in tgt.
            src_cluster_label_ranks: dict[int, dict[int, int]] = {}  # src_ci → {page: label_rank}
            tgt_cluster_label_ranks: dict[int, dict[int, int]] = {}  # tgt_ci → {page: label_rank}
            tgt_fields_by_cluster_lrank: dict[int, dict[int, list[FieldRecord]]] = {}  # tgt_ci → {lrank: fields}

            for a in sorted_annots:
                ci = _cluster_rank(a.page, form_src_clusters)[0] if form_src_clusters else 1
                src_cluster_label_ranks.setdefault(ci, {})
            for f in sorted_fields:
                ci = _cluster_rank(f.page, form_tgt_clusters)[0] if form_tgt_clusters else 1
                tgt_cluster_label_ranks.setdefault(ci, {})

            for src_ci_key in src_cluster_label_ranks:
                pages_in_src_ci = sorted({
                    a.page for a in sorted_annots
                    if (_cluster_rank(a.page, form_src_clusters)[0] if form_src_clusters else 1) == src_ci_key
                })
                src_cluster_label_ranks[src_ci_key] = {pg: i + 1 for i, pg in enumerate(pages_in_src_ci)}

            for tgt_ci_key in tgt_cluster_label_ranks:
                pages_in_tgt_ci = sorted({
                    f.page for f in sorted_fields
                    if (_cluster_rank(f.page, form_tgt_clusters)[0] if form_tgt_clusters else 1) == tgt_ci_key
                })
                tgt_cluster_label_ranks[tgt_ci_key] = {pg: i + 1 for i, pg in enumerate(pages_in_tgt_ci)}
                lrank_map: dict[int, list[FieldRecord]] = defaultdict(list)
                for f in sorted_fields:
                    fci = _cluster_rank(f.page, form_tgt_clusters)[0] if form_tgt_clusters else 1
                    if fci == tgt_ci_key:
                        lr = tgt_cluster_label_ranks[tgt_ci_key].get(f.page)
                        if lr is not None:
                            lrank_map[lr].append(f)
                tgt_fields_by_cluster_lrank[tgt_ci_key] = dict(lrank_map)

            def _ordered_pi_candidates(p_idx: int, n_pages: int) -> list[int]:
                """1-based page_in_cluster indices in nearest-first order."""
                candidates: list[int] = []
                lo, hi = p_idx, p_idx
                while lo >= 1 or hi <= n_pages:
                    if lo >= 1:
                        candidates.append(lo)
                    if hi != lo and hi <= n_pages:
                        candidates.append(hi)
                    lo -= 1
                    hi += 1
                return candidates

            # Track which tgt crank positions have already been claimed within this
            # (norm_form, norm_label) group so we never double-assign.
            consumed_tgt_cranks: set[tuple[int, int]] = set()

            for (src_ci, src_pi), crank_annots in sorted(annots_by_crank.items()):
                tgt_ci = _resolve_tgt_cluster_idx(src_ci, n_src, n_tgt)
                tgt_cluster_pages = (
                    form_tgt_clusters[tgt_ci - 1]
                    if form_tgt_clusters and tgt_ci >= 1 and tgt_ci <= len(form_tgt_clusters)
                    else []
                )
                n_tgt_cluster_pages = len(tgt_cluster_pages)

                rank_fields: list[FieldRecord] | None = None

                # 1. Exact + nearest-page within cluster (tracks consumed positions to
                #    prevent double-assignment when label counts differ between src and tgt).
                for candidate_pi in _ordered_pi_candidates(src_pi, n_tgt_cluster_pages):
                    tgt_crank = (tgt_ci, candidate_pi)
                    if tgt_crank in consumed_tgt_cranks:
                        continue
                    bucket = fields_by_crank.get(tgt_crank)
                    if bucket:
                        rank_fields = bucket
                        consumed_tgt_cranks.add(tgt_crank)
                        break

                if not rank_fields:
                    # 2. Per-cluster label-rank fallback: used when the label exists in the
                    #    target cluster at a page position that cannot be reached by nearest-page
                    #    walking (e.g. source 6 pages, target 18 pages — same label on p3/p4 of
                    #    source must map to p103/p112 of target by label-rank, not by page-index).
                    src_pg = crank_annots[0].page
                    lrank = (src_cluster_label_ranks.get(src_ci) or {}).get(src_pg)
                    if lrank is not None and tgt_ci in tgt_fields_by_cluster_lrank:
                        rank_fields = tgt_fields_by_cluster_lrank[tgt_ci].get(lrank)

                if not rank_fields:
                    # Genuinely unmatched; fall through to later passes.
                    continue

                # Row-index pre-pass within this bucket. Row indices are now
                # driven by anchor_rect Y (see _assign_row_indices), so repeated
                # labels at distinct anchor positions on the same page get
                # distinct rows and pair with distinct target fields — fixing
                # ION373-CS1 p.164 where domain_label + VSCAT shared anchor
                # Y=76 (now row 0 → header field) while VSORRES at anchor
                # Y=147 (row 1 → measurement field).
                annot_row = _assign_row_indices(crank_annots)
                n_distinct_rows = (max(annot_row) + 1) if annot_row else 0
                _rf_pages = {f.page for f in rank_fields}
                if (
                    len(rank_fields) > n_distinct_rows > 1
                    and len(_rf_pages) == 1
                ):
                    _prox_assign(crank_annots, rank_fields, results,
                                 unmatched_annot_ids, _emit_match, _row_y, annot_row=annot_row)
                else:
                    for annot, ridx in zip(crank_annots, annot_row):
                        field = rank_fields[min(ridx, len(rank_fields) - 1)]
                        results.append(_emit_match(annot, field))
                        unmatched_annot_ids.discard(annot.id)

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
    """Pass 2: bipartite fuzzy match within the same form_name and page rank.

    Groups by (norm_form_name, cluster_idx, page_in_cluster_idx) when cluster maps
    are provided so annotations from visit-cluster N of a form only compete against
    fields from the corresponding visit-cluster. Falls back to (form, page_rank) when
    cluster maps are absent. Annotations whose src_rank has no matching tgt bucket
    fall through to Pass 3.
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

    _src_clusters = src_clusters or {}
    _tgt_clusters = tgt_clusters or {}

    if _src_clusters and _tgt_clusters:
        # Cluster-aware grouping: group by (norm_form, tgt_ci) so all annotations
        # from source cluster src_ci compete together against all fields in the
        # corresponding target cluster tgt_ci. Bipartite assignment handles optimal
        # pairing within the cluster without double-assignment.
        def _src_ci(a: AnnotationRecord) -> int:
            form_clusters = _src_clusters.get(_norm(a.form_name), [])
            return _cluster_rank(a.page, form_clusters)[0] if form_clusters else 1

        def _resolve_tgt_ci_fuzzy(src_ci: int, form: str) -> int:
            n_src = len(_src_clusters.get(form, []))
            n_tgt = len(_tgt_clusters.get(form, []))
            if not n_src or not n_tgt:
                return src_ci
            if n_src == 1 or n_tgt == 1:
                return min(src_ci, max(n_tgt, 1))
            return min(src_ci, n_tgt)

        for a in eligible_annots:
            annots_by_key[(_norm(a.form_name), _src_ci(a))].append(a)

        for (form, src_ci), grp_annots in annots_by_key.items():
            tgt_ci = _resolve_tgt_ci_fuzzy(src_ci, form)
            form_tgt_clusters = _tgt_clusters.get(form, [])
            tgt_cluster_pages = (
                set(form_tgt_clusters[tgt_ci - 1])
                if form_tgt_clusters and tgt_ci >= 1 and tgt_ci <= len(form_tgt_clusters)
                else None
            )
            grp_fields = [
                f for f in fields_by_form.get(form, [])
                if tgt_cluster_pages is None or f.page in tgt_cluster_pages
            ]
            results += _fuzzy_match_group(
                grp_annots, grp_fields, fields, unmatched_annot_ids,
                threshold_pct, visit_boost, _peer_index,
            )
    else:
        # Legacy path: group by (norm_form_name, page_rank)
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
            tgt_dims = target_page_dims.get(annot.page, (0.0, 0.0))
            tgt_w, tgt_h = tgt_dims
            clamped, placement_adjusted = _clamp_to_page(list(annot.rect), tgt_w, tgt_h)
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
            continue

        if _norm(annot.form_name) in form_names_in_fields:
            src_dims = source_page_dims.get(annot.page, (595.0, 842.0))
            tgt_dims = target_page_dims.get(annot.page, src_dims)
            tgt_w, tgt_h = tgt_dims
            scaled = _compute_scaled_rect(list(annot.rect), src_dims, tgt_dims)
            clamped, placement_adjusted = _clamp_to_page(scaled, tgt_w, tgt_h)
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

    Returns a list of MatchRecord sorted by original annotation order,
    exactly one per annotation. Raises ValueError on duplicate annotation ids.

    source_form_clusters / target_form_clusters override the default
    contiguity-derived visit clustering. Pass TOC-derived clusters (via
    pdf_utils.build_form_clusters_from_toc) when the form's pages are
    contiguous in the PDF but represent multiple visits (only the bookmark
    boundary distinguishes them). Restricted to forms present in records.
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
    """Compute and guard-apply the target_rect for a manual re-pair.

    Same placement as the matching passes (see place_annotation).

    Returns the final [x0, y0, x1, y1] rect.
    """
    return place_annotation(annot, field, all_fields)[0]


# ---------------------------------------------------------------------------
# Arrow/line connector resolution (Arrow/Line Connector Migration feature)
# ---------------------------------------------------------------------------
# Additive — nothing above this point changes. Runs at Phase 4 (Generate)
# time against the *final* approved MatchRecord list, not at Phase 3 (plan
# D2): arrows have no review UI, so nothing is lost by deferring resolution,
# and doing so at Generate time kills the staleness class where Phase 3 CSV
# import / batch approve / manual re-pair would otherwise mutate matches
# without re-resolving arrows against them.

_ARROW_HEAD_SEARCH_INFLATE_PT = 30.0


_ARROW_SKIP_DUPLICATE_PARENT_ANNOTATION_ID = "duplicate_parent_annotation_id"


# Candidate C (transformed_proximity) acceptance guards — AHR-2 locked. ALL
# four must hold or C defers to the guarded fuzzy_on_page (B) pass. The seeds
# below are AHR-1's starting points; AHR-4 tunes/validates them on a diverse
# sample — this path must NOT be called "high precision" until then. Kept as
# module constants (mirroring _ARROW_HEAD_SEARCH_INFLATE_PT), not profile
# fields: AHR-4's tunable knobs are the three OQ1 profile values, not these.
_ARROW_TRANSFORM_RADIUS_PT = 60.0        # max mapped-point -> candidate-center distance
_ARROW_TRANSFORM_TEXT_THRESHOLD = 60.0   # min token_sort_ratio(head_text, candidate) (0-100)
_ARROW_TRANSFORM_MARGIN_PT = 6.0         # min (runner_up_dist - winner_dist); must exceed the
                                         # <=5pt near-tie band that hit 28% of AHR-1's C hits
_ARROW_TRANSFORM_SCALE_TOLERANCE = 0.05  # max |target/source rect scale - 1.0| before deferring

# Guarded fuzzy_on_page (B) proximity tiebreak: rapidfuzz score points within
# which two blocks count as "tied" and are broken by distance to the parent's
# placed target_rect (never regress to A's no-tiebreak failure mode).
_ARROW_FUZZY_TIE_EPSILON = 1.0

# Residual QC reason (plan D8): a resolvable parent and non-empty head_text
# that landed outside C's radius/guard AND B's fuzzy threshold — a
# distinguishing unresolved cause rather than the generic head_unresolved.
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
    """Map head_vertex from the parent's source-rect top-left into its placed
    target-rect top-left (pure translation — the codebase's _apply_anchor_offset
    idiom). D1: only this transformed point is ever compared to target rects."""
    dx = head_vertex[0] - source_rect[0]
    dy = head_vertex[1] - source_rect[1]
    return (target_rect[0] + dx, target_rect[1] + dy)


def _rect_scale_mismatch(
    source_rect: list[float], target_rect: list[float], tolerance: float
) -> bool:
    """True if the parent's source->target placement implies a width/height
    scale beyond tolerance, making C's translation-only transform untrustworthy.

    A degenerate or inverted source rect (zero/negative width or height) makes
    the scale ratio uncomputable — treated as a mismatch (defer to B) rather
    than silently trusting the transform on an unverifiable rect."""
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
    """Candidate C (AHR-2): transformed proximity. Returns a
    transformed_proximity ArrowMatch iff ALL guards hold (scale, radius,
    text-compatibility, locality margin), else None → defer to fuzzy_on_page."""
    source_rect = parent_annot.rect
    target_rect = parent_match.target_rect
    if _rect_scale_mismatch(source_rect, target_rect, _ARROW_TRANSFORM_SCALE_TOLERANCE):
        return None

    mapped = _transform_head_point(arrow.head_vertex, source_rect, target_rect)

    # Candidates (fields + text blocks) compatible with head_text, nearest to
    # the mapped point first. Text compatibility is filtered BEFORE the margin
    # guard, and a candidate of the OTHER kind (field vs text block) overlapping
    # the winner is the same item seen twice — not a competing runner-up. Two
    # overlapping fields (or two blocks) stay real near-ties.
    query = arrow.head_text.strip()
    raw: list[tuple[float, tuple[float, float, float, float], str, bool]] = []
    for f in page_fields:
        raw.append((_point_dist(mapped, _rect_center(f.rect)), tuple(f.rect), f.label, True))
    for b in blocks:
        rect = (b[0], b[1], b[2], b[3])
        raw.append((_point_dist(mapped, _rect_center(rect)), rect, b[4], False))
    candidates = [
        (d, r, fuzz.token_sort_ratio(query, t.strip()), is_field)
        for d, r, t, is_field in raw
    ]
    # Only in-radius, text-compatible candidates compete. Best text match wins
    # (stacked options like "Abnormal, CS" / "Abnormal, not CS" are
    # near-compatible, and the nearest-by-center one can be the wrong row);
    # distance breaks text-equal ties and drives the margin guard.
    candidates = sorted(
        (
            c for c in candidates
            if c[2] >= min_sim and c[0] <= _ARROW_TRANSFORM_RADIUS_PT
        ),
        key=lambda c: (-c[2], c[0]),
    )
    if not candidates:
        return None

    win_dist, win_rect, text_sim, win_is_field = candidates[0]
    runners = sorted(
        c[0] for c in candidates[1:]
        if c[2] == text_sim and not (c[3] != win_is_field and _rects_overlap(win_rect, c[1]))
    )
    if runners and runners[0] - win_dist < _ARROW_TRANSFORM_MARGIN_PT:
        return None
    # Any nearer compatible label (e.g. the target reworded the option here
    # while another column keeps the exact text) makes the pick ambiguous:
    # defer to B, whose hits are flagged for review.
    if any(
        c[0] < win_dist
        and not (c[3] != win_is_field and _rects_overlap(win_rect, c[1]))
        for c in candidates[1:]
    ):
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
    """Guarded fuzzy_on_page (B, AHR-2): relaxed — runs regardless of whether
    the page has FieldRecords (the old zero-fields gate is gone). Among blocks
    scoring >= threshold, break ties by proximity to the parent's placed
    target_rect. Returns a fuzzy_on_page ArrowMatch or None.

    B has a known ~2/88 wrong-row rate (AHR-1) — the one lower-precision path.
    Its hits are surfaced review_recommended in QC (writer._write_arrows)."""
    query = arrow.head_text.strip()
    hits = [
        (fuzz.token_sort_ratio(query, b[4].strip()), b)
        for b in blocks
    ]
    hits = [(s, b) for s, b in hits if s >= threshold]
    if not hits:
        return None
    best_score = max(s for s, _ in hits)
    tied = [(s, b) for s, b in hits if s >= best_score - _ARROW_FUZZY_TIE_EPSILON]
    ref_center = _rect_center(parent_match.target_rect)
    tied.sort(key=lambda sb: _point_dist(_rect_center(sb[1]), ref_center))
    score, block = tied[0]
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
    """Return the set of annotation_ids that appear more than once in matches.

    Plan D8: a duplicate parent id makes "the" parent MatchRecord ambiguous;
    affected arrows must resolve unresolved with a QC-visible reason rather
    than silently picking the last one (the reference branch's behavior).
    """
    seen: set[str] = set()
    dupes: set[str] = set()
    for m in matches:
        if m.annotation_id in seen:
            dupes.add(m.annotation_id)
        seen.add(m.annotation_id)
    return dupes


def _best_fuzzy_block(
    query: str,
    blocks: list[tuple[float, float, float, float, str]],
    threshold: float,
) -> tuple[float, tuple[float, float, float, float]] | None:
    """Return (score, rect) of the best-scoring block >= threshold, else None.

    None too when two blocks tie for best (e.g. two "Yes" options of adjacent
    questions): text alone can't pick, so defer to Pass C, which uses position.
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
    """Return the parent MatchRecord an arrow can be resolved against, else None.

    position_only parents have no field but a real placement; once approved and
    written they keep their arrows (writer gates on D5).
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

    AHR-2 locked cascade (additive; D1 intact throughout):
      ``fuzzy_in_field → transformed_proximity (C) → fuzzy_on_page (B) → unresolved``

    For each ArrowRecord:
      1. Look up the parent annotation's MatchRecord (by tail_annotation_id)
         in `matches` — any status qualifies (permissive by design; Phase 4's
         write pass is the actual gate on whether the parent was written, via
         placed_rects — see src.writer._write_arrows). A duplicate
         annotation_id in `matches` makes the parent ambiguous and resolves
         unresolved with ArrowMatch.skip_reason=
         "duplicate_parent_annotation_id" (plan D8) — a QC-visible,
         distinguishing reason rather than the generic unresolved fallback.
      2. Pass A (fuzzy_in_field): fuzzy-match head_text (rapidfuzz
         token_sort_ratio) against target text blocks intersecting the
         parent's target_rect inflated by 30pt on each side.
      3. Pass C (transformed_proximity): map head_vertex through the parent's
         source-rect → placed target-rect translation (D1: only the
         transformed point is compared to target rects), then accept the
         nearest field/text candidate iff ALL guards hold — radius,
         text-compatibility, locality margin, and page/rect scale. Requires
         `annotations` (the parent's *source* rect); when omitted, C is
         silently skipped. Any guard failure defers to Pass B.
      4. Pass B (guarded fuzzy_on_page): relaxed — runs on every page (the old
         zero-fields gate is gone), fuzzy-matching head_text against every
         text block, tie-broken by proximity to the parent's target_rect. Its
         hits carry a known ~2/88 wrong-row rate and are surfaced
         review_recommended in QC (writer._write_arrows).
      5. Otherwise unresolved — with skip_reason "head_outside_radius_and_fuzzy"
         when C's guard and B's threshold both missed (plan D8).

    (Plan D1 is preserved: neither the removed reference-branch "proximity_field"
    pass nor anything here compares raw source coordinates to target rects — C
    only ever compares the *transformed* point.)

    head_target_rect is the matched candidate's bounding box (a text block, or
    a FieldRecord rect for a C hit). target_field_id and target_page are
    inherited from the parent MatchRecord.
    """
    if not arrows:
        return []

    threshold = profile.arrows.head_fuzzy_threshold * 100.0  # rapidfuzz uses 0-100

    duplicated_ids = _duplicated_annotation_ids(matches)
    annot_id_to_match: dict[str, MatchRecord] = {}
    for m in matches:
        if m.annotation_id not in duplicated_ids:
            annot_id_to_match[m.annotation_id] = m

    # Parent *source* rects for Pass C (transformed proximity). Absent →
    # C is disabled (backward-compatible with pre-AHR-3 call sites).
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
        if arrow.tail_annotation_id is None:
            results.append(_unresolved_arrow_match(arrow.arrow_id))
            continue

        if arrow.tail_annotation_id in duplicated_ids:
            results.append(
                _unresolved_arrow_match(
                    arrow.arrow_id,
                    skip_reason=_ARROW_SKIP_DUPLICATE_PARENT_ANNOTATION_ID,
                )
            )
            continue

        parent_match = _eligible_parent(arrow.tail_annotation_id, annot_id_to_match)
        if parent_match is None:
            results.append(_unresolved_arrow_match(arrow.arrow_id))
            continue

        query = arrow.head_text.strip()
        if not query:
            results.append(_unresolved_arrow_match(arrow.arrow_id))
            continue

        target_page = parent_match.target_page
        blocks = page_blocks_cache.get(target_page)
        if blocks is None:
            # target_page is out of the PDF's range (or 0/unknown) — nothing to
            # search. NOTE: an empty-but-present page (blocks == []) is NOT
            # short-circuited here: candidate C can still match a FieldRecord by
            # geometry on a page that has fields but no extracted text blocks.
            results.append(_unresolved_arrow_match(arrow.arrow_id))
            continue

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

        # Pass C: transformed proximity (D1-preserving). Only when the parent's
        # source rect is available; any guard failure falls through to B.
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

        # Pass B: guarded (relaxed) fuzzy_on_page + proximity tiebreak.
        b_match = _resolve_fuzzy_on_page(arrow, parent_match, blocks, threshold)
        if b_match is not None:
            results.append(b_match)
            continue

        # Plan D8: the residual reason literally names C's radius/guard AND B's
        # threshold, so only apply it when C actually ran (parent source rect
        # available) AND the page had something to evaluate (fields or blocks).
        # A C-disabled call, or an empty page with nothing to be "outside" of,
        # falls back to the generic head_unresolved (None).
        searched = bool(blocks) or bool(page_fields)
        residual = (
            _ARROW_SKIP_NO_HEAD_MATCH
            if parent_annot is not None and searched
            else None
        )
        results.append(_unresolved_arrow_match(arrow.arrow_id, skip_reason=residual))

    return results
