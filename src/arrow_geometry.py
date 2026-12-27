"""Pure-function arrow endpoint geometry — no PDF or UI dependencies."""
from __future__ import annotations

from typing import NamedTuple

Point = tuple[float, float]
Box = tuple[float, float, float, float]


def snap_to_nearest_box_edge(point: Point, box: Box) -> Point:
    """Snap point to the nearest of the four edges of box."""
    x, y = point
    x0, y0, x1, y1 = box
    cx, cy = max(x0, min(x1, x)), max(y0, min(y1, y))
    return min(
        ((x0, cy), (x1, cy), (cx, y0), (cx, y1)),
        key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2,
    )


def relative_offset_on_box(point: Point, box: Box) -> Point:
    """Return relative offset ((x - x0) / w, (y - y0) / h) within box."""
    x0, y0, x1, y1 = box
    return ((point[0] - x0) / (x1 - x0), (point[1] - y0) / (y1 - y0))


def apply_offset_to_box(offset: Point, box: Box) -> Point:
    """Inverse of relative_offset_on_box."""
    x0, y0, x1, y1 = box
    return (x0 + offset[0] * (x1 - x0), y0 + offset[1] * (y1 - y0))


def edge_midpoint_from_direction(
    other_endpoint: Point, target_box: Box, outward_offset: float = 1.0
) -> Point:
    """Return the midpoint of target_box's edge facing other_endpoint, offset outward."""
    x0, y0, x1, y1 = target_box
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    bw, bh = x1 - x0, y1 - y0
    dx, dy = cx - other_endpoint[0], cy - other_endpoint[1]
    if dx == 0.0 and dy == 0.0:
        dx, dy = 0.0, -1.0
    if bh > 0 and bw > 0 and abs(dx) * bh > abs(dy) * bw:
        return (x0 - outward_offset, cy) if dx > 0 else (x1 + outward_offset, cy)
    return (cx, y0 - outward_offset) if dy > 0 else (cx, y1 + outward_offset)


def hybrid_endpoint_placement(
    source_box: Box,
    source_point: Point,
    target_box: Box,
    other_endpoint: Point,
    size_similarity_tolerance: float = 0.20,
) -> Point:
    """Place endpoint via relative-offset snap when sizes match, else facing edge midpoint."""
    sw, sh = source_box[2] - source_box[0], source_box[3] - source_box[1]
    tw, th = target_box[2] - target_box[0], target_box[3] - target_box[1]
    if sw <= 0 or sh <= 0 or tw <= 0 or th <= 0:
        return edge_midpoint_from_direction(other_endpoint, target_box)
    tol = size_similarity_tolerance
    if (1.0 - tol) <= tw / sw <= (1.0 + tol) and (1.0 - tol) <= th / sh <= (1.0 + tol):
        return snap_to_nearest_box_edge(
            apply_offset_to_box(relative_offset_on_box(source_point, source_box), target_box),
            target_box,
        )
    return edge_midpoint_from_direction(other_endpoint, target_box)


def clamp_to_page(point: Point, page_rect: Box) -> Point:
    """Clamp point into [x0, x1] x [y0, y1]."""
    x0, y0, x1, y1 = page_rect
    return (max(x0, min(x1, point[0])), max(y0, min(y1, point[1])))


class ClassifyResult(NamedTuple):
    """Role-resolved head/tail indices and line-end codes for a 2-vertex Line."""

    head_index: int | None
    tail_index: int | None
    tail_line_end: int
    head_line_end: int
    skip_reason: str | None


def nearest_annotation_to_point(
    point: Point, candidates: list[tuple[str, Box]], radius: float
) -> tuple[str, float] | None:
    """Return (annotation_id, distance) of the nearest box within radius, or None."""
    best: tuple[str, float] | None = None
    best_dist = radius
    px, py = point
    for annotation_id, (x0, y0, x1, y1) in candidates:
        dx = px - max(x0, min(px, x1))
        dy = py - max(y0, min(py, y1))
        dist = (dx * dx + dy * dy) ** 0.5
        if dist <= best_dist and (best is None or dist < best_dist):
            best, best_dist = (annotation_id, dist), dist
    return best


def classify_endpoints(
    line_ends: tuple[int, int],
    vertex0_nearest: tuple[str, float] | None,
    vertex1_nearest: tuple[str, float] | None,
    tail_snap_radius: float,
    tie_epsilon: float,
) -> ClassifyResult:
    """Classify head/tail roles by arrowhead asymmetry, else nearest-annotation proximity."""
    le0, le1 = int(line_ends[0]), int(line_ends[1])

    def _pick(head_idx: int) -> ClassifyResult:
        tail_idx = 1 - head_idx
        return ClassifyResult(head_idx, tail_idx, (le0, le1)[tail_idx], (le0, le1)[head_idx], None)

    def _skip(reason: str) -> ClassifyResult:
        return ClassifyResult(None, None, 0, 0, reason)

    if (le0 == 0) != (le1 == 0):
        return _pick(0 if le0 != 0 else 1)
    if vertex0_nearest is None and vertex1_nearest is None:
        return _skip("neither_end_near_annotation")
    if vertex0_nearest is not None and vertex1_nearest is not None:
        if vertex0_nearest[0] == vertex1_nearest[0]:
            return _skip("tail_head_same_annotation")
        if abs(vertex0_nearest[1] - vertex1_nearest[1]) <= tie_epsilon:
            return _skip("tail_ambiguous_tie")
        return _pick(1 if vertex0_nearest[1] < vertex1_nearest[1] else 0)
    return _pick(1 if vertex0_nearest is not None else 0)


def is_duplicate_arrow(
    a: dict, b: dict, vertex_tolerance_pt: float = 0.75, color_decimals: int = 3
) -> bool:
    """Return True when two Line annotations match in page, color, vertices, and lockstep line_ends."""
    if a["page"] != b["page"]:
        return False
    if tuple(round(c, color_decimals) for c in a["color"]) != tuple(
        round(c, color_decimals) for c in b["color"]
    ):
        return False

    def _close(p1: Point, p2: Point) -> bool:
        return abs(p1[0] - p2[0]) <= vertex_tolerance_pt and abs(p1[1] - p2[1]) <= vertex_tolerance_pt

    av0, av1 = a["vertices"]
    bv0, bv1 = b["vertices"]
    le_a = tuple(a.get("line_ends", (0, 0)))
    le_b = tuple(b.get("line_ends", (0, 0)))
    return (
        (_close(av0, bv0) and _close(av1, bv1) and le_a == le_b)
        or (_close(av0, bv1) and _close(av1, bv0) and le_a == (le_b[1], le_b[0]))
    )
