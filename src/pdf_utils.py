"""Shared PDF text extraction utilities used by extractor.py and field_parser.py."""
import re
from pathlib import Path

import fitz  # PyMuPDF

from src.rule_engine import TextBlock


def build_form_clusters_from_toc(
    pdf_path: Path,
) -> dict[str, list[list[int]]]:
    """Return {norm_form_name: [[page,...], ...]} using PDF outline bookmarks.

    Each top-level outline entry whose title repeats for the same form name
    marks the start of a separate visit cluster. Pages between consecutive
    entries (across all titles) belong to the cluster started by the most
    recent entry. The final cluster extends to the last document page.

    Why: a target CRF may have multiple visit instances of the same form
    occupying contiguous pages (e.g. scheduled + unscheduled visits of
    "Neurological Exam" both on pages 188-203). Page contiguity alone cannot
    split them; the PDF TOC encodes the visit boundary as a repeated bookmark.

    Returns an empty dict when the PDF has no usable outline or cannot be
    opened. Callers fall back to contiguity-based clustering in that case.
    """
    try:
        doc = fitz.open(pdf_path)
    except Exception:
        return {}
    try:
        toc = doc.get_toc(simple=True)
        page_count = doc.page_count
    finally:
        doc.close()

    entries = [
        (title.strip().lower(), int(page))
        for level, title, page in toc
        if isinstance(page, int) and page >= 1 and title and title.strip()
    ]
    if not entries:
        return {}

    entries.sort(key=lambda t: t[1])

    spans: list[tuple[str, int, int]] = []
    for idx, (title, start) in enumerate(entries):
        end = entries[idx + 1][1] - 1 if idx + 1 < len(entries) else page_count
        if end < start:
            continue
        spans.append((title, start, end))

    result: dict[str, list[list[int]]] = {}
    for title, start, end in spans:
        result.setdefault(title, []).append(list(range(start, end + 1)))
    return result


# (min-x0-filtered, exclude-filtered) label candidates as (rect, stripped text).
PreparedLabels = list[tuple[list[float], str]]


def prepare_label_candidates(
    text_blocks: list[TextBlock],
    left_column_tolerance_px: float,
    exclude_patterns: list[re.Pattern[str]] | None = None,
) -> PreparedLabels:
    """Do the marker-independent part of find_nearest_label once per page."""
    if not text_blocks:
        return []
    left_threshold = min(b["rect"][0] for b in text_blocks) + left_column_tolerance_px

    prepared: PreparedLabels = []
    for block in text_blocks:
        if block["rect"][0] > left_threshold:
            continue
        text = block["text"].strip()
        if not text:
            continue
        if exclude_patterns and any(p.search(text) for p in exclude_patterns):
            continue
        prepared.append((block["rect"], text))
    return prepared


def find_nearest_label_prepared(
    marker_rect: list[float],
    prepared: PreparedLabels,
    max_vert_distance_px: float | None = None,
) -> tuple[str, list[float] | None]:
    """Distance ranking half of find_nearest_label over prepared candidates."""
    _, y0, _, y1 = marker_rect

    candidates: list[tuple[float, float, str, list[float]]] = []
    for rect, text in prepared:
        block_y0, block_y1 = rect[1], rect[3]
        vert_dist = max(0.0, max(y0, block_y0) - min(y1, block_y1))
        if max_vert_distance_px is not None and vert_dist > max_vert_distance_px:
            continue
        center_dist = abs((block_y0 + block_y1) / 2.0 - y0)
        candidates.append((vert_dist, center_dist, text, rect))

    if not candidates:
        return "", None

    candidates.sort(key=lambda t: (t[0], t[1]))
    _, _, text, rect = candidates[0]
    return text, list(rect)


def find_nearest_label(
    marker_rect: list[float],
    text_blocks: list[TextBlock],
    left_column_tolerance_px: float,
    exclude_patterns: list[re.Pattern[str]] | None = None,
    max_vert_distance_px: float | None = None,
) -> tuple[str, list[float] | None]:
    """Find the nearest left-column label to a marker rectangle.

    Pure function — no PDF or fitz dependency. Accepts marker_rect as a plain
    list[float] so it can be called from field_parser.py without fitz.Rect.

    Algorithm:
      1. Compute left-column threshold: min(block x0) + left_column_tolerance_px.
      2. Filter to blocks whose x0 <= left_threshold (left column only).
      3. For each candidate compute vert_dist = max(0, max(marker_y0, block_y0)
         - min(marker_y1, block_y1)).  Zero when block overlaps annotation.
      4. When max_vert_distance_px is set, discard candidates with
         vert_dist > max_vert_distance_px.
      5. Tie-break by abs(block_center_y - marker_y0) — prefers labels near the top of the annotation.
      6. Skip blocks matching any of exclude_patterns.
      7. Return (stripped text, rect) of best candidate, or ("", None) when none remain.

    Args:
        marker_rect: [x0, y0, x1, y1] bounding box of the annotation/marker.
        text_blocks: Page text blocks, e.g. from get_text_blocks().
        left_column_tolerance_px: Width added to the leftmost x0 to define the
            left-column boundary.  Blocks with x0 beyond that boundary are ignored.
        exclude_patterns: Pre-compiled patterns; matching blocks are skipped.
            Pass None to apply no pattern filtering.
        max_vert_distance_px: When provided, candidates whose vert_dist exceeds
            this value are excluded.  Pass None (default) for no distance cap.

    Returns:
        (text, rect) where text is the label string and rect is its [x0,y0,x1,y1]
        bounding box. Both are ("", None) when no candidate is found.
    """
    prepared = prepare_label_candidates(text_blocks, left_column_tolerance_px, exclude_patterns)
    return find_nearest_label_prepared(marker_rect, prepared, max_vert_distance_px)


def make_clean_page(page: fitz.Page) -> tuple[fitz.Document, fitz.Page]:
    """Create an in-memory single-page copy with all annotations removed.

    PyMuPDF includes FreeText annotation content in the page text stream.
    Deleting annotations from a temporary copy is the only reliable way to
    obtain pure CRF text (form names, field labels) without annotation
    contamination — geometric bbox heuristics are fragile because rendered
    span boundaries do not reliably align with annotation rect boundaries.

    Returns (temp_doc, clean_page). Caller MUST close temp_doc when done.
    The original page and its parent document are never mutated.
    """
    temp_doc = fitz.open()
    temp_doc.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
    clean_page = temp_doc[0]
    strip_annotations(clean_page)
    return temp_doc, clean_page


def strip_annotations(page: fitz.Page) -> None:
    """Delete every annotation from an in-memory page that will never be saved."""
    for annot in list(page.annots()):
        page.delete_annot(annot)


def open_clean_copy(pdf_path: Path) -> fitz.Document:
    """Open a second, throwaway copy of the PDF for strip_annotations().

    The layer config is dropped so hidden layers extract as they do in
    make_clean_page's insert_pdf copy, which does not carry it over.
    """
    doc = fitz.open(str(pdf_path))
    # Not doc.get_ocgs(): that loads the layer config, and removing it afterwards is too late.
    if doc.is_pdf and doc.xref_get_key(doc.pdf_catalog(), "OCProperties")[0] != "null":
        doc.xref_set_key(doc.pdf_catalog(), "OCProperties", "null")
    return doc


def get_annotation_rects(
    page: fitz.Page,
    types: list[str] | None = None,
) -> list[fitz.Rect]:
    """Return bounding rects for annotations on the page.

    Used to suppress spans that originate from annotation appearance streams
    rather than native page content. Returns [] on any failure.

    Args:
        page: The page to inspect.
        types: Optional list of annotation subtype strings to include (e.g.
            ``["FreeText"]``).  When None, all annotation types are included.
            Pass ``["FreeText"]`` to exclude AcroForm Widget rects so that
            field labels near widget boundaries are not inadvertently filtered.
    """
    try:
        annots = page.annots()
        if types is not None:
            type_set = {t.lower() for t in types}
            return [
                annot.rect for annot in annots
                if annot.type[1].lower() in type_set
            ]
        return [annot.rect for annot in annots]
    except Exception:
        return []


def span_inside_annotation(
    bbox: list[float],
    annot_rects: list[fitz.Rect],
    threshold: float = 0.3,
) -> bool:
    """Return True if >= threshold of the span's area overlaps any annotation rect.

    FreeText annotation appearance text scores ~1.0 (fully inside its rect).
    Native page text at a different position scores 0.0.
    Uses arithmetic intersection to avoid fitz operator version differences.
    """
    if not annot_rects:
        return False
    x0, y0, x1, y1 = bbox
    span_area = (x1 - x0) * (y1 - y0)
    if span_area <= 0.0:
        return False
    for arect in annot_rects:
        inter_area = (
            max(0.0, min(x1, arect.x1) - max(x0, arect.x0))
            * max(0.0, min(y1, arect.y1) - max(y0, arect.y0))
        )
        if inter_area / span_area >= threshold:
            return True
    return False


def get_text_blocks(
    page: fitz.Page,
    annot_rects: list[fitz.Rect] | None = None,
) -> list[TextBlock]:
    """Extract all non-empty text spans from a page as TextBlock dicts.

    Uses PyMuPDF's 'dict' text extraction mode to capture per-span font
    metadata. Silently returns an empty list on extraction failure.

    Args:
        page: The page to extract text from.
        annot_rects: When provided, spans whose area overlaps any of these
            rects by >= 30% are excluded. Pass the result of
            get_annotation_rects(page) to suppress FreeText annotation
            appearance text that PyMuPDF surfaces as ordinary text blocks.
            When None, no filtering is applied (use on clean pages produced
            by make_clean_page()).
    """
    blocks: list[TextBlock] = []
    try:
        raw = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
        for block in raw.get("blocks", []):
            if block.get("type") != 0:  # 0 = text block; 1 = image block
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "").strip()
                    if not text:
                        continue
                    bbox = list(span.get("bbox", [0.0, 0.0, 0.0, 0.0]))
                    if annot_rects and span_inside_annotation(bbox, annot_rects):
                        continue
                    flags = span.get("flags", 0)
                    font_name = span.get("font", "")
                    bold = bool(flags & 16) or ("bold" in font_name.lower())
                    blocks.append(
                        TextBlock(
                            text=text,
                            font_size=span.get("size", 10.0),
                            bold=bold,
                            rect=bbox,
                        )
                    )
    except Exception:
        pass
    return blocks
