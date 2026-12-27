"""Shared PDF text extraction utilities used by extractor.py and field_parser.py."""
import re
from pathlib import Path

import fitz  # PyMuPDF

from src.rule_engine import TextBlock

PreparedLabel = tuple[float, float, float, str, list[float]]


def build_form_clusters_from_toc(pdf_path: Path) -> dict[str, list[list[int]]]:
    """Return {norm_form_name: [[page, ...], ...]} derived from PDF outline bookmarks."""
    try:
        with fitz.open(pdf_path) as doc:
            toc, page_count = doc.get_toc(simple=True), doc.page_count
    except Exception:
        return {}
    # A title bookmarked twice on one page is one visit, so dedupe on (title, start page).
    entries = sorted(
        dict.fromkeys((t.strip().lower(), int(p)) for _, t, p in toc if isinstance(p, int) and p >= 1 and t and t.strip()),
        key=lambda t: t[1],
    )
    starts = sorted({p for _, p in entries})
    next_start = dict(zip(starts, starts[1:] + [page_count + 1]))
    result: dict[str, list[list[int]]] = {}
    for title, start in entries:
        end = min(next_start[start] - 1, page_count)
        if end >= start:
            result.setdefault(title, []).append(list(range(start, end + 1)))
    return result


def prepare_left_column_blocks(
    text_blocks: list[TextBlock], left_column_tolerance_px: float, exclude_patterns: list[re.Pattern[str]] | None = None
) -> list[PreparedLabel]:
    """Pre-filter left-column candidate labels for repeated nearest-label lookups."""
    if not text_blocks:
        return []
    thr = min(b["rect"][0] for b in text_blocks) + left_column_tolerance_px
    out: list[PreparedLabel] = []
    for b in text_blocks:
        r, text = b["rect"], b["text"].strip()
        if r[0] <= thr and text and not (exclude_patterns and any(p.search(text) for p in exclude_patterns)):
            out.append((r[1], r[3], (r[1] + r[3]) / 2.0, text, r))
    return out


def find_nearest_in_prepared(
    marker_rect: list[float], prepared: list[PreparedLabel], max_vert_distance_px: float | None = None
) -> tuple[str, list[float] | None]:
    """Find nearest candidate in pre-filtered left-column labels."""
    y0, y1 = marker_rect[1], marker_rect[3]
    best_key, best = None, None
    for entry in prepared:
        vd = max(0.0, max(y0, entry[0]) - min(y1, entry[1]))
        if max_vert_distance_px is not None and vd > max_vert_distance_px:
            continue
        key = (vd, abs(entry[2] - y0))
        if best_key is None or key < best_key:
            best_key, best = key, entry
    return (best[3], list(best[4])) if best is not None else ("", None)


def find_nearest_label(
    marker_rect: list[float], text_blocks: list[TextBlock], left_column_tolerance_px: float,
    exclude_patterns: list[re.Pattern[str]] | None = None, max_vert_distance_px: float | None = None,
) -> tuple[str, list[float] | None]:
    """Find the nearest left-column label to marker_rect (pure function)."""
    return find_nearest_in_prepared(
        marker_rect, prepare_left_column_blocks(text_blocks, left_column_tolerance_px, exclude_patterns), max_vert_distance_px
    )


def unrotated_size(page: fitz.Page) -> tuple[float, float]:
    """Page width and height in the unrotated space used by text and annotation rects."""
    r = page.rect * page.derotation_matrix
    return r.width, r.height


def make_clean_page(page: fitz.Page) -> tuple[fitz.Document, fitz.Page]:
    """Create an in-memory single-page copy with all annotations removed."""
    temp_doc = fitz.open()
    temp_doc.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
    clean_page = temp_doc[0]
    for annot in list(clean_page.annots()):
        clean_page.delete_annot(annot)
    return temp_doc, clean_page


def get_annotation_rects(page: fitz.Page, types: list[str] | None = None) -> list[fitz.Rect]:
    try:
        annots = page.annots()
        if types is None:
            return [a.rect for a in annots]
        type_set = {t.lower() for t in types}
        return [a.rect for a in annots if a.type[1].lower() in type_set]
    except Exception:
        return []


def span_inside_annotation(bbox: list[float], annot_rects: list[fitz.Rect], threshold: float = 0.3) -> bool:
    x0, y0, x1, y1 = bbox
    area = (x1 - x0) * (y1 - y0)
    if not annot_rects or area <= 0.0:
        return False
    return any(
        (max(0.0, min(x1, r.x1) - max(x0, r.x0)) * max(0.0, min(y1, r.y1) - max(y0, r.y0))) / area >= threshold
        for r in annot_rects
    )


def _blocks_from_raw(raw: dict, annot_rects: list[fitz.Rect] | None) -> list[TextBlock]:
    blocks: list[TextBlock] = []
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "").strip()
                if not text:
                    continue
                bbox = list(span.get("bbox", [0.0, 0.0, 0.0, 0.0]))
                if annot_rects is not None and span_inside_annotation(bbox, annot_rects):
                    continue
                bold = bool(span.get("flags", 0) & 16) or ("bold" in span.get("font", "").lower())
                blocks.append(TextBlock(text=text, font_size=span.get("size", 10.0), bold=bold, rect=bbox))
    return blocks


def get_text_blocks(page: fitz.Page, annot_rects: list[fitz.Rect] | None = None) -> list[TextBlock]:
    try:
        return _blocks_from_raw(page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE), annot_rects)
    except Exception:
        return []


def get_clean_text_blocks(page: fitz.Page) -> list[TextBlock]:
    """Extract annotation-free text blocks via DisplayList when safe, else clean copy."""
    # get_displaylist(annots=False) also drops form-widget text, so widget pages take the copy path.
    if getattr(page, "rotation", 0) == 0 and not getattr(page, "first_widget", None):
        try:
            dl = page.get_displaylist(annots=False)
            return _blocks_from_raw(fitz.TextPage(dl.get_textpage(flags=fitz.TEXT_PRESERVE_WHITESPACE)).extractDICT(), None)
        except Exception:
            pass
    temp_doc, clean_page = make_clean_page(page)
    try:
        return get_text_blocks(clean_page)
    finally:
        temp_doc.close()
