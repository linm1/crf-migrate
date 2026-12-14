"""Pure-function arrow endpoint geometry — no fitz or streamlit imports.

Mirrors the rule_engine.py boundary discipline: plain Python tuples only,
point = (x, y) and box = (x0, y0, x1, y1).
"""
from __future__ import annotations

import math
from typing import NamedTuple

# ---------------------------------------------------------------------------
# Type aliases (informational only — not enforced at runtime)
# ---------------------------------------------------------------------------
Point = tuple[float, float]
Box = tuple[float, float, float, float]


def is_finite_rect4(rect: list[float]) -> bool:
    """Return True iff rect has 4 finite coordinates."""
    return len(rect) == 4 and all(math.isfinite(v) for v in rect)


def is_valid_rect(rect: list[float]) -> bool:
    """Return True iff rect has 4 finite coords with positive width and height."""
    return is_finite_rect4(rect) and rect[2] > rect[0] and rect[3] > rect[1]


def snap_to_nearest_box_edge(point: Point, box: Box) -> Point:
    """Snap *point* (inside or outside *box*) to the nearest of the four box edges.

    The perpendicular coordinate is clamped to box bounds.
    """
    x, y = point
    x0, y0, x1, y1 = box

    # Clamp helpers for the perpendicular coordinate
    cx = max(x0, min(x1, x))
    cy = max(y0, min(y1, y))

    # Candidate nearest points on each of the 4 edge segments
    candidates: list[Point] = [
        (x0, cy),  # left edge
        (x1, cy),  # right edge
        (cx, y0),  # top edge
        (cx, y1),  # bottom edge
    ]

    def _dist2(p: Point) -> float:
        return (p[0] - x) ** 2 + (p[1] - y) ** 2

    return min(candidates, key=_dist2)


def relative_offset_on_box(point: Point, box: Box) -> Point:
    """Return ((x - x0) / width, (y - y0) / height); outside [0, 1] when outside box."""
    x, y = point
    x0, y0, x1, y1 = box
    width = x1 - x0
    height = y1 - y0
    return ((x - x0) / width, (y - y0) / height)


def apply_offset_to_box(offset: Point, box: Box) -> Point:
    """Inverse of relative_offset_on_box."""
    ox, oy = offset
    x0, y0, x1, y1 = box
    width = x1 - x0
    height = y1 - y0
    return (x0 + ox * width, y0 + oy * height)


def edge_midpoint_from_direction(
    other_endpoint: Point,
    target_box: Box,
    outward_offset: float = 1.0,
) -> Point:
    """Return the midpoint of the *target_box* edge that faces *other_endpoint*.

    The edge is picked from the direction other_endpoint -> box center, and the
    midpoint is pushed *outward_offset* pt outside the box so an arrowhead
    touches without overlapping.
    """
    x0, y0, x1, y1 = target_box
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    box_width = x1 - x0
    box_height = y1 - y0

    dx = cx - other_endpoint[0]
    dy = cy - other_endpoint[1]

    # Avoid zero-division when endpoint is exactly at center
    if dx == 0.0 and dy == 0.0:
        dx = 0.0
        dy = -1.0  # default: approach from top

    # Compare aspect ratios to decide left/right vs top/bottom
    # Use abs so direction sign doesn't matter for the comparison
    adx = abs(dx)
    ady = abs(dy)

    # Wider direction wins: |dx/dy| > width/height  ↔  |dx|*height > |dy|*width
    if box_height > 0 and box_width > 0 and adx * box_height > ady * box_width:
        # Approach via left or right edge
        if dx > 0:
            # center is to the RIGHT → other_endpoint is left → arrow enters LEFT edge
            return (x0 - outward_offset, cy)
        else:
            # center is to the LEFT → other_endpoint is right → arrow enters RIGHT edge
            return (x1 + outward_offset, cy)
    else:
        # Approach via top or bottom edge
        if dy > 0:
            # center is BELOW → other_endpoint is above → arrow enters TOP edge
            return (cx, y0 - outward_offset)
        else:
            # center is ABOVE → other_endpoint is below → arrow enters BOTTOM edge
            return (cx, y1 + outward_offset)


def hybrid_endpoint_placement(
    source_box: Box,
    source_point: Point,
    target_box: Box,
    other_endpoint: Point,
    size_similarity_tolerance: float = 0.20,
) -> Point:
    """Place an arrow endpoint on or near the *target_box* edge.

    Width and height both within *size_similarity_tolerance* (fraction) of the
    source: keep *source_point*'s relative offset and snap it to the nearest
    edge. Otherwise use edge_midpoint_from_direction(*other_endpoint*, ...).
    """
    tol = size_similarity_tolerance
    sw = source_box[2] - source_box[0]
    sh = source_box[3] - source_box[1]
    tw = target_box[2] - target_box[0]
    th = target_box[3] - target_box[1]

    size_ok = (
        sw > 0 and sh > 0 and tw > 0 and th > 0
        and (1.0 - tol) <= (tw / sw) <= (1.0 + tol)
        and (1.0 - tol) <= (th / sh) <= (1.0 + tol)
    )

    if size_ok:
        offset = relative_offset_on_box(source_point, source_box)
        raw_pt = apply_offset_to_box(offset, target_box)
        return snap_to_nearest_box_edge(raw_pt, target_box)

    return edge_midpoint_from_direction(other_endpoint, target_box)


def clamp_to_page(point: Point, page_rect: Box) -> Point:
    """Clamp *point* so it stays within *page_rect* (x0, y0, x1, y1)."""
    x, y = point
    x0, y0, x1, y1 = page_rect
    return (max(x0, min(x1, x)), max(y0, min(y1, y)))


# ---------------------------------------------------------------------------
# classify_endpoints — replaces head_tail_from_line_ends (plan D4, D6, D7)
# ---------------------------------------------------------------------------

class ClassifyResult(NamedTuple):
    """Result of classifying which vertex is the tail (annotation-anchored end)
    and which is the head (field-text-anchored end) of a Line annotation.

    head_line_end / tail_line_end are the PyMuPDF line-end style codes for
    each resolved role (not the raw per-vertex order) — the writer calls
    ``set_line_ends(tail_line_end, head_line_end)`` directly with no further
    swapping (plan D4).
    """

    head_index: int | None
    tail_index: int | None
    tail_line_end: int
    head_line_end: int
    skip_reason: str | None  # neither_end_near_annotation | tail_ambiguous_tie | tail_head_same_annotation


def nearest_annotation_to_point(
    point: Point,
    candidates: list[tuple[str, Box]],
    radius: float,
) -> tuple[str, float] | None:
    """Return (annotation_id, distance) of the candidate box nearest *point*.

    Distance is to the nearest box edge (0.0 inside). Only candidates within
    *radius* qualify; None when none does.
    """
    best: tuple[str, float] | None = None
    best_dist = radius
    for annotation_id, box in candidates:
        x0, y0, x1, y1 = box
        cx = max(x0, min(point[0], x1))
        cy = max(y0, min(point[1], y1))
        dist = ((point[0] - cx) ** 2 + (point[1] - cy) ** 2) ** 0.5
        if dist <= best_dist and (best is None or dist < best_dist):
            best = (annotation_id, dist)
            best_dist = dist
    return best


def classify_endpoints(
    line_ends: tuple[int, int],
    vertex0_nearest: tuple[str, float] | None,
    vertex1_nearest: tuple[str, float] | None,
    tail_snap_radius: float,
    tie_epsilon: float,
) -> ClassifyResult:
    """Classify a 2-vertex Line annotation's head/tail roles (plan D4 / D6).

    line_ends are the PyMuPDF (le0, le1) codes, non-zero = arrowhead at that
    vertex. vertexN_nearest is (annotation_id, distance) or None; the caller has
    already applied tail_snap_radius, so it is not re-checked here.

    - Exactly one non-zero code: that vertex is the head, unconditionally.
    - Both zero (plain connector) or both non-zero (double arrow): the vertex
      nearer an annotation is the tail. Ties within tie_epsilon, both ends
      nearest the same annotation, or neither end near any annotation skip with
      a QC reason. Double arrows keep each vertex's original code.
    """
    le0, le1 = int(line_ends[0]), int(line_ends[1])
    both_zero = le0 == 0 and le1 == 0
    both_nonzero = le0 != 0 and le1 != 0

    if not both_zero and not both_nonzero:
        # Exactly one non-zero code: that vertex is the head, unconditionally.
        if le0 != 0:
            return ClassifyResult(
                head_index=0, tail_index=1,
                tail_line_end=le1, head_line_end=le0,
                skip_reason=None,
            )
        return ClassifyResult(
            head_index=1, tail_index=0,
            tail_line_end=le0, head_line_end=le1,
            skip_reason=None,
        )

    # both_zero or both_nonzero: proximity decides tail (D6).
    if vertex0_nearest is None and vertex1_nearest is None:
        return ClassifyResult(
            head_index=None, tail_index=None,
            tail_line_end=0, head_line_end=0,
            skip_reason="neither_end_near_annotation",
        )

    if vertex0_nearest is not None and vertex1_nearest is not None:
        if vertex0_nearest[0] == vertex1_nearest[0]:
            return ClassifyResult(
                head_index=None, tail_index=None,
                tail_line_end=0, head_line_end=0,
                skip_reason="tail_head_same_annotation",
            )
        if abs(vertex0_nearest[1] - vertex1_nearest[1]) <= tie_epsilon:
            return ClassifyResult(
                head_index=None, tail_index=None,
                tail_line_end=0, head_line_end=0,
                skip_reason="tail_ambiguous_tie",
            )
        if vertex0_nearest[1] < vertex1_nearest[1]:
            return ClassifyResult(
                head_index=1, tail_index=0,
                tail_line_end=le0, head_line_end=le1,
                skip_reason=None,
            )
        return ClassifyResult(
            head_index=0, tail_index=1,
            tail_line_end=le1, head_line_end=le0,
            skip_reason=None,
        )

    # Exactly one of the two vertices is near an annotation -> that one is tail.
    if vertex0_nearest is not None:
        return ClassifyResult(
            head_index=1, tail_index=0,
            tail_line_end=le0, head_line_end=le1,
            skip_reason=None,
        )
    return ClassifyResult(
        head_index=0, tail_index=1,
        tail_line_end=le1, head_line_end=le0,
        skip_reason=None,
    )


def is_duplicate_arrow(
    a: dict,
    b: dict,
    vertex_tolerance_pt: float = 0.75,
    color_decimals: int = 3,
) -> bool:
    """True when two extracted Line annotations are overlay duplicates (plan D7).

    a, b: dicts with "page", "vertices" (two points), "color" (RGB floats) and
    optional "line_ends" (per-vertex codes, default (0, 0)). Duplicates share
    page, rounded color and vertex pair (within vertex_tolerance_pt per
    coordinate), in either vertex order. line_ends is compared in lockstep with
    the order that matched: (4, 6) and (6, 4) are equal only when the vertex
    pairing was itself reversed.
    """
    if a["page"] != b["page"]:
        return False

    color_a = tuple(round(c, color_decimals) for c in a["color"])
    color_b = tuple(round(c, color_decimals) for c in b["color"])
    if color_a != color_b:
        return False

    def _close(p1: Point, p2: Point) -> bool:
        return abs(p1[0] - p2[0]) <= vertex_tolerance_pt and abs(p1[1] - p2[1]) <= vertex_tolerance_pt

    av0, av1 = a["vertices"]
    bv0, bv1 = b["vertices"]

    le_a = tuple(a.get("line_ends", (0, 0)))
    le_b = tuple(b.get("line_ends", (0, 0)))

    same_order = _close(av0, bv0) and _close(av1, bv1) and le_a == le_b
    reversed_order = (
        _close(av0, bv1) and _close(av1, bv0) and le_a == (le_b[1], le_b[0])
    )
    return same_order or reversed_order
