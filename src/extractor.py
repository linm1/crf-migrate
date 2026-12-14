"""Phase 1: Extract SDTM annotations from source aCRF PDF.

PyMuPDF does the extraction; the configured rule engine does classification,
form name extraction and visit detection.
"""
import functools
import hashlib
import html
import math
import re
import uuid
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import fitz  # PyMuPDF

from src import field_parser
from src.arrow_geometry import classify_endpoints, is_duplicate_arrow, nearest_annotation_to_point
from src.models import AnnotationRecord, ArrowRecord, ArrowStyle, FieldRecord, StyleInfo
from src.pdf_utils import (
    PreparedLabels,
    find_nearest_label_prepared,
    get_text_blocks,
    make_clean_page,
    open_clean_copy,
    prepare_label_candidates,
    strip_annotations,
)
from src.profile_models import Profile
from src.rule_engine import RuleEngine, TextBlock

# FreeText annotation subtype value in PyMuPDF
_FREETEXT_SUBTYPE = "FreeText"
_ANCHOR_CHECKBOX_RE = re.compile(
    r"^\s*(yes|no|y\s*/\s*n|yes\s*/\s*no)\s*$|[□☐☑✓✗]",
    re.IGNORECASE,
)
_DA_FONT_PATTERN = re.compile(r"/(\S+)\s+(\d+(?:\.\d+)?)\s+Tf")
_DEVICE_RGB_PATTERN = re.compile(
    r"(?<![\w.+-])([+-]?[\d.]+)\s+([+-]?[\d.]+)\s+([+-]?[\d.]+)\s+rg\b"
)
_RC_RGB_COLOR_PATTERN = re.compile(
    r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)",
    re.IGNORECASE,
)
_RC_COLOR_DECL_PATTERN = re.compile(
    r"(?<![-\w])color\s*:\s*([^;\"'<>{}]+)",
    re.IGNORECASE,
)
_RC_STYLE_ATTR_PATTERN = re.compile(r'style\s*=\s*"([^"]*)"', re.IGNORECASE)
_RC_FONT_FAMILY_DECL_PATTERN = re.compile(
    r"font-family\s*:\s*(?:'((?:\\.|[^'\\])*)'|\"((?:\\.|[^\"\\])*)\"|([^;,]+))",
    re.IGNORECASE,
)
_RC_FONT_SIZE_DECL_PATTERN = re.compile(r"font-size\s*:\s*(\d+(?:\.\d+)?)pt", re.IGNORECASE)
_RC_FONT_WEIGHT_DECL_PATTERN = re.compile(r"font-weight\s*:\s*([^;\s]+)", re.IGNORECASE)
_RC_FONT_STYLE_DECL_PATTERN = re.compile(r"font-style\s*:\s*([^;\s]+)", re.IGNORECASE)
_DEDUP_CATEGORY_PRIORITY: tuple[str, ...] = (
    "sdtm_mapping",
    "domain_label",
    "cross_reference",
    "note",
)
_DEDUP_HIGH_OVERLAP_IOU = 0.95
_DEDUP_HIGH_OVERLAP_SMALLER_COVERAGE = 0.96


@contextmanager
def _clean_block_reader(pdf_path: Path) -> Iterator[Callable[[int], list[TextBlock]]]:
    """Yield page_index -> annotation-free text blocks.

    The throwaway copy is opened on first use only and closed on exit; the last
    page read is cached.
    """
    clean_doc: fitz.Document | None = None

    @functools.lru_cache(maxsize=1)
    def read(page_index: int) -> list[TextBlock]:
        nonlocal clean_doc
        if clean_doc is None:
            clean_doc = open_clean_copy(pdf_path)
        return _clean_blocks(clean_doc, page_index)

    try:
        yield read
    finally:
        if clean_doc is not None:
            clean_doc.close()


def extract_annotations(
    pdf_path: Path,
    profile: Profile,
    rule_engine: RuleEngine,
) -> list[AnnotationRecord]:
    """Extract and classify all SDTM annotations from a source aCRF PDF.

    Annotations rejected by the annotation_filter or classified '_exclude' are
    left out; duplicates are removed.
    """
    doc = fitz.open(str(pdf_path))
    try:
        records: list[AnnotationRecord] = []
        with _clean_block_reader(pdf_path) as clean_blocks:
            for page_index in range(doc.page_count):
                page = doc[page_index]
                annots = _filtered_annots(page, profile)
                if not annots:
                    continue
                records.extend(_page_records(
                    page, page_index + 1, annots, clean_blocks(page_index),
                    profile, rule_engine,
                ))
    finally:
        doc.close()
    return _dedup_annotations(records)


def extract_source_pdf(
    pdf_path: Path,
    profile: Profile,
    rule_engine: RuleEngine,
) -> tuple[list[AnnotationRecord], list[FieldRecord], list[ArrowRecord], list[str]]:
    """Extract annotations, source fields, and arrows in a single pass over pdf_path.

    Returns (annotations, src_fields, arrows, arrow_qc_issues), equal to calling
    extract_annotations, field_parser.extract_fields and extract_arrows.
    """
    doc = fitz.open(str(pdf_path))
    af = profile.annotation_filter
    arrows_enabled = profile.arrows.enabled

    try:
        annotations: list[AnnotationRecord] = []
        src_fields: list[FieldRecord] = []
        arrows: list[ArrowRecord] = []
        qc_issues: list[str] = []

        with _clean_block_reader(pdf_path) as clean_blocks:
            for page_index in range(doc.page_count):
                page = doc[page_index]
                page_num = page_index + 1

                ft_annot_rects: list[fitz.Rect] = []
                line_annots: list[fitz.Annot] = []
                filtered_annots: list[fitz.Annot] = []
                for annot in page.annots():
                    annot_type = annot.type
                    subtype = annot_type[1] if annot_type else ""
                    if subtype.lower() == "freetext":
                        ft_annot_rects.append(annot.rect)
                    if arrows_enabled and annot_type and annot_type[0] == _LINE_ANNOT_TYPE_CODE:
                        line_annots.append(annot)
                    if _keep_annot(annot, subtype, af):
                        filtered_annots.append(annot)

                page_recs: list[AnnotationRecord] = []
                if filtered_annots:
                    page_recs = _dedup_annotations(_page_records(
                        page, page_num, filtered_annots, clean_blocks(page_index),
                        profile, rule_engine,
                    ))
                    annotations.extend(page_recs)

                src_fields.extend(field_parser._process_page(
                    page, page_num, profile, rule_engine, ft_annot_rects=ft_annot_rects,
                ))

                if line_annots:
                    page_arrows, page_issues = _extract_page_arrows(
                        page_num, line_annots, page_recs, profile,
                        functools.partial(clean_blocks, page_index),
                    )
                    arrows.extend(page_arrows)
                    qc_issues.extend(page_issues)
    finally:
        doc.close()
    return annotations, src_fields, arrows, qc_issues


# Aliases: imported by tests.
_make_clean_page = make_clean_page
_get_text_blocks = get_text_blocks


def _clean_blocks(clean_doc: fitz.Document, page_index: int) -> list[TextBlock]:
    """Text blocks of one page of the throwaway copy, with its annotations removed.

    PyMuPDF puts FreeText content in the page text stream, so this keeps SDTM
    annotation content out of form-name, visit, anchor and head-text extraction.
    """
    page = clean_doc[page_index]
    strip_annotations(page)
    return _get_text_blocks(page)


def _keep_annot(annot: fitz.Annot, subtype: str, af) -> bool:
    """Return True iff an annotation passes profile.annotation_filter."""
    if af.include_types and subtype not in af.include_types:
        return False
    if af.exclude_empty and len(annot.info.get("content", "") or "") < af.min_content_length:
        return False
    return True


def _filtered_annots(page: fitz.Page, profile: Profile) -> list[fitz.Annot]:
    """Return the page's annotations that pass profile.annotation_filter."""
    af = profile.annotation_filter
    kept: list[fitz.Annot] = []
    for annot in page.annots():
        # annot.type is a tuple like (2, 'FreeText') or (0, 'Text')
        subtype = annot.type[1] if annot.type else ""
        if _keep_annot(annot, subtype, af):
            kept.append(annot)
    return kept


def _page_records(
    page: fitz.Page,
    page_num: int,
    annots: list[fitz.Annot],
    text_blocks: list[TextBlock],
    profile: Profile,
    rule_engine: RuleEngine,
) -> list[AnnotationRecord]:
    """Build records for one page's pre-filtered annotations (read from the original page)."""
    page_text = " ".join(b["text"] for b in text_blocks)
    form_name = rule_engine.extract_form_name(text_blocks, page_height=page.rect.height)
    visit = rule_engine.extract_visit(page_text)
    prepared_labels = _prepare_anchor_labels(
        profile, text_blocks, rule_engine.anchor_exclude_patterns
    )

    records: list[AnnotationRecord] = []
    for annot in annots:
        record = _process_annotation(
            annot, page_num, form_name, visit, profile, rule_engine, text_blocks,
            prepared_labels=prepared_labels,
        )
        if record is not None:
            records.append(record)
    return records


def _process_annotation(
    annot: fitz.Annot,
    page_num: int,
    form_name: str,
    visit: str,
    profile: Profile,
    rule_engine: RuleEngine,
    text_blocks: list[TextBlock],
    prepared_labels: PreparedLabels | None = None,
) -> AnnotationRecord | None:
    """Process a single pre-filtered annotation; returns None for '_exclude'.

    Classification runs first so excluded annotations skip style/xref reads.
    """
    info = annot.info
    content = info.get("content", "") or ""
    subject = info.get("subject", "") or ""

    # --- classification ---
    classify_content = content.strip()
    category, matched_rule = rule_engine.classify(classify_content, subject)
    if category == "_exclude":
        return None

    style = _parse_style(annot, profile)
    rect = list(annot.rect)  # [x0, y0, x1, y1]
    rotation = _safe_rotation(annot)

    anchor_text, anchor_rect = _extract_anchor_text(
        annot.rect, profile, text_blocks,
        exclude_patterns=rule_engine.anchor_exclude_patterns,
        prepared_labels=prepared_labels,
    )

    return AnnotationRecord(
        id=str(uuid.uuid4()),
        page=page_num,
        content=classify_content,
        domain=subject,
        category=category,
        matched_rule=matched_rule,
        rect=rect,
        anchor_text=anchor_text,
        anchor_rect=anchor_rect,
        form_name=form_name,
        visit=visit,
        style=style,
        rotation=rotation,
    )


def _safe_rotation(annot: fitz.Annot) -> int:
    """Return annotation rotation as int, defaulting to 0 on any error."""
    try:
        rot = annot.rotation
        return int(rot) if rot is not None else 0
    except Exception:
        return 0


def _rect_area(rect: list[float]) -> float:
    """Return the area of a PDF rect, clamped to zero for invalid dimensions."""
    return max(0.0, rect[2] - rect[0]) * max(0.0, rect[3] - rect[1])


def _rect_intersection_area(left: list[float], right: list[float]) -> float:
    """Return the overlapping area between two rects."""
    x0 = max(left[0], right[0])
    y0 = max(left[1], right[1])
    x1 = min(left[2], right[2])
    y1 = min(left[3], right[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0)


def _rects_highly_overlap(left: list[float], right: list[float]) -> bool:
    """Return True when two rects are effectively the same annotation footprint."""
    intersection = _rect_intersection_area(left, right)
    if intersection == 0.0:
        return False

    left_area = _rect_area(left)
    right_area = _rect_area(right)
    if left_area == 0.0 or right_area == 0.0:
        return False

    smaller_coverage = intersection / min(left_area, right_area)
    if smaller_coverage >= _DEDUP_HIGH_OVERLAP_SMALLER_COVERAGE:
        return True
    union = left_area + right_area - intersection
    return (intersection / union) >= _DEDUP_HIGH_OVERLAP_IOU


def _warn_duplicate_group(
    page: int,
    detail: str,
    group_size: int,
    winner: AnnotationRecord,
) -> None:
    """Emit a stable duplicate warning for a deduped annotation group."""
    warnings.warn(
        "Duplicate annotations at "
        f"page={page}; {detail}; group_size={group_size}; "
        f"keeping category={winner.category!r} with content={winner.content!r}.",
        UserWarning,
        stacklevel=3,
    )


def _filter_winning_records(
    records: list[AnnotationRecord],
    winning_ids: set[str],
) -> list[AnnotationRecord]:
    """Preserve original extraction order while keeping only chosen winners."""
    return [record for record in records if record.id in winning_ids]


def _overlap_signature(record: AnnotationRecord) -> tuple[int | str, ...]:
    """Return the narrow signature used for overlap-based duplicate detection."""
    return (
        record.page,
        record.content,
        record.category,
        record.domain,
        record.anchor_text,
        record.form_name,
        record.visit,
    )


def _dedup_annotations(records: list[AnnotationRecord]) -> list[AnnotationRecord]:
    """Remove exact and near-identical duplicate annotations."""
    from collections import defaultdict

    def _rect_key(record: AnnotationRecord) -> tuple[int, float, float, float, float]:
        return (
            record.page,
            round(record.rect[0], 2),
            round(record.rect[1], 2),
            round(record.rect[2], 2),
            round(record.rect[3], 2),
        )

    def _category_rank(category: str) -> int:
        try:
            return _DEDUP_CATEGORY_PRIORITY.index(category)
        except ValueError:
            return len(_DEDUP_CATEGORY_PRIORITY)

    def _winner_key(record_index: int, record: AnnotationRecord) -> tuple[int, int, int]:
        return (-len(record.content), _category_rank(record.category), record_index)

    exact_groups: dict[
        tuple[int, float, float, float, float],
        list[tuple[int, AnnotationRecord]],
    ] = defaultdict(list)
    for record_index, record in enumerate(records):
        exact_groups[_rect_key(record)].append((record_index, record))

    winning_ids: set[str] = set()
    for key, group in exact_groups.items():
        if len(group) == 1:
            winning_ids.add(group[0][1].id)
            continue

        _, winner = min(group, key=lambda entry: _winner_key(*entry))
        winning_ids.add(winner.id)
        _warn_duplicate_group(
            page=key[0],
            detail=f"rect=({key[1]}, {key[2]}, {key[3]}, {key[4]})",
            group_size=len(group),
            winner=winner,
        )

    exact_deduped = _filter_winning_records(records, winning_ids)

    overlap_groups: dict[
        tuple[int | str, ...],
        list[tuple[int, AnnotationRecord]],
    ] = defaultdict(list)
    for record_index, record in enumerate(exact_deduped):
        overlap_groups[_overlap_signature(record)].append((record_index, record))

    winning_ids = set()
    for group in overlap_groups.values():
        if len(group) == 1:
            winning_ids.add(group[0][1].id)
            continue

        visited: set[int] = set()
        for start_index in range(len(group)):
            if start_index in visited:
                continue

            stack = [start_index]
            cluster_indices: set[int] = {start_index}
            visited.add(start_index)

            unvisited = [i for i in range(len(group)) if i not in visited]
            while stack:
                current_index = stack.pop()
                current_record = group[current_index][1]
                still_unvisited = []
                for other_index in unvisited:
                    if _rects_highly_overlap(current_record.rect, group[other_index][1].rect):
                        visited.add(other_index)
                        cluster_indices.add(other_index)
                        stack.append(other_index)
                    else:
                        still_unvisited.append(other_index)
                unvisited = still_unvisited

            cluster = [group[index] for index in sorted(cluster_indices)]
            if len(cluster) == 1:
                winning_ids.add(cluster[0][1].id)
                continue

            _, winner = min(cluster, key=lambda entry: _winner_key(*entry))
            winning_ids.add(winner.id)
            _warn_duplicate_group(
                page=winner.page,
                detail="reason='high_overlap'",
                group_size=len(cluster),
                winner=winner,
            )

    return _filter_winning_records(exact_deduped, winning_ids)


def _parse_device_rgb(raw: str) -> list[float] | None:
    """Extract a PDF DeviceRGB color (``r g b rg``) from a content string."""
    color_match = _DEVICE_RGB_PATTERN.search(raw)
    if not color_match:
        return None
    try:
        values = [float(color_match.group(i)) for i in range(1, 4)]
    except ValueError:
        return None
    if all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in values):
        return values
    return None


_AP_STROKE_RGB_PATTERN = re.compile(
    r"(?<![\w.+-])([+-]?[\d.]+)\s+([+-]?[\d.]+)\s+([+-]?[\d.]+)\s+RG\b"
)


def _parse_ap_border_color(doc: fitz.Document, annot: fitz.Annot) -> list[float] | None:
    """Extract border stroke color from the AP stream (R G B RG operator).

    PDF graphics operators execute in order; the LAST ``RG`` before paint is the
    active stroke color, so we take the last match rather than the first.
    """
    try:
        ap_ref = doc.xref_get_key(annot.xref, "AP/N")
        if not ap_ref or ap_ref[1] == "null":
            return None
        n_num = int(ap_ref[1].split()[0])
        stream = doc.xref_stream(n_num)
        if not stream:
            return None
        text = stream.decode("latin-1", errors="replace")
        matches = _AP_STROKE_RGB_PATTERN.findall(text)
        if matches:
            r, g, b = matches[-1]
            values = [float(r), float(g), float(b)]
            if all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in values):
                return values
    except Exception:
        pass
    return None


def _parse_css_color_value(raw_value: str) -> list[float] | None:
    """Parse a CSS color value into normalized RGB floats."""
    value = raw_value.strip()

    if value.startswith("#"):
        hex_value = value[1:]
        if not re.fullmatch(r"[0-9a-fA-F]{3}|[0-9a-fA-F]{6}", hex_value):
            return None
        if len(hex_value) == 3:
            hex_value = "".join(ch * 2 for ch in hex_value)
        return [int(hex_value[index:index + 2], 16) / 255.0 for index in (0, 2, 4)]

    rgb_match = _RC_RGB_COLOR_PATTERN.fullmatch(value)
    if rgb_match:
        return [
            max(0, min(int(rgb_match.group(i)), 255)) / 255.0
            for i in range(1, 4)
        ]

    return None


def _parse_richtext_color(raw_rc: str) -> list[float] | None:
    """Extract a CSS text color from a FreeText RC XHTML payload."""
    text_color: list[float] | None = None
    for match in _RC_COLOR_DECL_PATTERN.finditer(raw_rc):
        parsed = _parse_css_color_value(match.group(1))
        if parsed is not None:
            text_color = parsed
    return text_color


def _parse_richtext_typography(raw_rc: str) -> tuple[str | None, float | None, bool, bool]:
    """Return (font_family, font_size_pt, is_bold, is_italic) from RC XHTML CSS.

    style="..." attributes are read in document order and the LAST declaration wins
    (CSS cascade, as in _parse_richtext_color). Absent values are None/False.
    """
    font_family: str | None = None
    font_size: float | None = None
    is_bold: bool = False
    is_italic: bool = False

    for style_match in _RC_STYLE_ATTR_PATTERN.finditer(raw_rc):
        style_text = html.unescape(style_match.group(1))

        family_match = _RC_FONT_FAMILY_DECL_PATTERN.search(style_text)
        if family_match:
            quoted = (
                family_match.group(1)
                if family_match.group(1) is not None
                else family_match.group(2)
            )
            if quoted is not None:
                first_family = re.sub(r"\\(.)", r"\1", quoted).strip()
            else:
                first_family = family_match.group(3).strip().strip("'\"")
            if first_family:
                font_family = first_family

        size_match = _RC_FONT_SIZE_DECL_PATTERN.search(style_text)
        if size_match:
            font_size = float(size_match.group(1))

        weight_match = _RC_FONT_WEIGHT_DECL_PATTERN.search(style_text)
        if weight_match:
            weight_val = weight_match.group(1).lower()
            if weight_val in ("bold", "bolder"):
                is_bold = True
            elif weight_val in ("normal", "lighter"):
                is_bold = False
            else:
                try:
                    is_bold = int(weight_val) >= 600
                except ValueError:
                    is_bold = False

        fstyle_match = _RC_FONT_STYLE_DECL_PATTERN.search(style_text)
        if fstyle_match:
            fstyle_val = fstyle_match.group(1).lower()
            is_italic = fstyle_val in ("italic", "oblique")

    return font_family, font_size, is_bold, is_italic


def _xref_str(doc: fitz.Document, xref: int, key: str) -> str:
    """Return an annotation dict entry as a string, "" when absent or unreadable."""
    try:
        _, value = doc.xref_get_key(xref, key)
    except Exception:
        return ""
    return value if value and value != "null" else ""


def _parse_style(annot: fitz.Annot, profile: Profile) -> StyleInfo:
    """Extract font and color styling from the annotation, with profile defaults.

    - Font/size come from the DA string, overridden by rich text (RC) typography.
    - Text color prefers RC (DA can hold a stale fallback color), then DA.
    - Fill is the PDF /C key, which PyMuPDF exposes as annot.colors["stroke"];
      colors["fill"] is always empty for FreeText.
    - Border color comes from the AP stream (black if absent); width and dashes
      from annot.border.
    """
    defaults = profile.style_defaults

    font: str = defaults.font
    font_size: float = defaults.font_size
    text_color: list[float] = list(defaults.text_color)
    fill_color: list[float] | None = list(defaults.fill_color) if defaults.fill_color else None
    border_width: float = 1.0
    border_dashes: list[int] | None = None

    doc = annot.parent.parent

    # annot.info["da"] is always empty for FreeText, so read DA/RC from the xref.
    da = _xref_str(doc, annot.xref, "DA")
    rc = _xref_str(doc, annot.xref, "RC")

    # Parse font name and size: "/FontName Size Tf"
    font_match = _DA_FONT_PATTERN.search(da)
    if font_match:
        font = font_match.group(1)
        font_size = float(font_match.group(2))

    rc_text_color = _parse_richtext_color(rc) if rc else None
    if rc_text_color is not None:
        text_color = rc_text_color
    else:
        da_text_color = _parse_device_rgb(da)
        if da_text_color is not None:
            text_color = da_text_color

    rc_family, rc_size, rc_bold, rc_italic = (
        _parse_richtext_typography(rc) if rc else (None, None, False, False)
    )
    if rc_family is not None:
        suffix_parts = []
        if rc_bold:
            suffix_parts.append("Bold")
        if rc_italic:
            suffix_parts.append("Italic")
        font = f"{rc_family},{''.join(suffix_parts)}" if suffix_parts else rc_family
    if rc_size is not None:
        font_size = rc_size

    # FreeText fill (/C) is colors["stroke"]; colors["fill"] is always empty.
    try:
        colors = annot.colors
        if colors:
            stroke = colors.get("stroke")
            if stroke:
                fill_color = list(float(c) for c in stroke)
    except Exception:
        pass

    # Border width and dash pattern
    try:
        border = annot.border
        if border:
            border_width = float(border.get("width") or 1.0)
            border_dashes = border.get("dashes") or None
    except Exception:
        pass

    # Extract real border color from AP stream; fall back to black only if absent
    ap_border_color = _parse_ap_border_color(doc, annot)
    border_color = ap_border_color if ap_border_color is not None else [0.0, 0.0, 0.0]

    return StyleInfo(
        font=font,
        font_size=font_size,
        text_color=text_color,
        border_color=border_color,
        fill_color=fill_color,
        border_width=border_width,
        border_dashes=border_dashes,
    )


def _prepare_anchor_labels(
    profile: Profile,
    text_blocks: list[TextBlock],
    exclude_patterns: list[re.Pattern[str]],
) -> PreparedLabels:
    """Anchor-label candidates for a page: profile excludes plus checkbox markers."""
    return prepare_label_candidates(
        text_blocks,
        profile.anchor_text_config.left_column_tolerance_px,
        exclude_patterns=list(exclude_patterns) + [_ANCHOR_CHECKBOX_RE],
    )


def _extract_anchor_text(
    annot_rect: fitz.Rect,
    profile: Profile,
    text_blocks: list[TextBlock],
    exclude_patterns: list[re.Pattern[str]] | None = None,
    prepared_labels: PreparedLabels | None = None,
) -> tuple[str, list[float] | None]:
    """Find the anchor text of an annotation (left column + vertical distance).

    exclude_patterns default to the profile's form_name exclude_patterns. With
    prepared_labels (_prepare_anchor_labels output for the page), text_blocks and
    exclude_patterns are not rescanned.

    Returns (anchor_text, anchor_rect), or ("", None) when no anchor is found.
    """
    if prepared_labels is None:
        if exclude_patterns is None:
            exclude_patterns = [
                re.compile(p, re.IGNORECASE) for p in profile.form_name_rules.exclude_patterns
            ]
        prepared_labels = _prepare_anchor_labels(profile, text_blocks, exclude_patterns)
    marker_rect = [annot_rect.x0, annot_rect.y0, annot_rect.x1, annot_rect.y1]
    return find_nearest_label_prepared(marker_rect, prepared_labels)


# ---------------------------------------------------------------------------
# Arrow/line connector extraction
# ---------------------------------------------------------------------------
# Line annotations are the only connector geometry handled (Square connectors
# are explicitly excluded per plan decision).

_LINE_ANNOT_TYPE_CODE = 3  # fitz.Annot.type[0] for Line subtype


def _line_vertices(annot: fitz.Annot) -> list[tuple[float, float]]:
    """Return the vertices as plain float tuples (PyMuPDF versions differ), so the
    fitz-free geometry code never sees a fitz type.
    """
    raw = annot.vertices or []
    result: list[tuple[float, float]] = []
    for v in raw:
        if hasattr(v, "x"):
            result.append((float(v.x), float(v.y)))
        else:
            result.append((float(v[0]), float(v[1])))
    return result


_HEAD_ROW_TOLERANCE_PT = 4.0   # vertical slack for "the block is on the point's row"
_HEAD_OFF_ROW_REACH_PT = 12.0  # box-edge reach when no text shares the point's row


def _rect_edge_dist(point: tuple[float, float], rect) -> float:
    """Distance from *point* to the nearest edge of *rect* (0 when inside)."""
    dx = max(rect[0] - point[0], 0.0, point[0] - rect[2])
    dy = max(rect[1] - point[1], 0.0, point[1] - rect[3])
    return (dx * dx + dy * dy) ** 0.5


def _vertical_gap(y: float, rect) -> float:
    return max(rect[1] - y, 0.0, y - rect[3])


def _nearest_text_block_to_point(
    point: tuple[float, float],
    blocks: list[TextBlock],
    radius: float,
) -> tuple[str, tuple[float, float, float, float] | None]:
    """Return (text, rect) of the text block the arrowhead at *point* refers to.

    Stacked options have unequal widths and arrowheads land in the blank space
    right of them, so center distance snaps short labels to a longer neighbour.
    Instead: among blocks whose vertical band holds the point's y (+/-
    _HEAD_ROW_TOLERANCE_PT) and within *radius*, take the smallest vertical gap
    then box-edge distance. With none on the row, only a block within
    min(radius, _HEAD_OFF_ROW_REACH_PT) of its edge counts; otherwise ("", None),
    and the arrow resolves unresolved and is flagged in QC.

    blocks are clean-page TextBlocks (plan D3), never raw get_text("blocks")
    tuples, which can anchor a head to FreeText content.
    """
    tol = _HEAD_ROW_TOLERANCE_PT
    same_row = [
        b for b in blocks
        if b["rect"][1] - tol <= point[1] <= b["rect"][3] + tol
        and _rect_edge_dist(point, b["rect"]) <= radius
    ]
    # Vertical gap first: a point just below a label's band belongs to that label,
    # not to the wider neighbour whose tolerance band it also falls in.
    best = min(
        same_row,
        key=lambda b: (_vertical_gap(point[1], b["rect"]), _rect_edge_dist(point, b["rect"])),
        default=None,
    )
    if best is None:
        # Nothing usable on the row: only a block hugging the point counts.
        best = min(blocks, key=lambda b: _rect_edge_dist(point, b["rect"]), default=None)
        if best is None or _rect_edge_dist(point, best["rect"]) > min(radius, _HEAD_OFF_ROW_REACH_PT):
            return "", None
    rect = best["rect"]
    return best["text"].strip(), (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))


def _stroke_to_rgb(stroke) -> tuple[float, float, float]:
    """Normalize a PDF /C stroke array (1=gray, 3=RGB, 4=CMYK) to RGB; black if absent."""
    c = [float(v) for v in (stroke or ())]
    if len(c) == 1:
        return (c[0], c[0], c[0])
    if len(c) == 3:
        return (c[0], c[1], c[2])
    if len(c) == 4:
        k = 1.0 - c[3]
        return ((1.0 - c[0]) * k, (1.0 - c[1]) * k, (1.0 - c[2]) * k)
    return (0.0, 0.0, 0.0)


def _dedup_arrows(
    candidates: list[dict],
    vertex_tolerance_pt: float,
    qc_issues: list[str],
) -> list[dict]:
    """Drop near-identical overlay-duplicate Line annotations (plan D7).

    candidates are dicts with "page", "vertices", "color" plus any extra keys.
    The first in document order is kept; later duplicates are logged to qc_issues.

    is_duplicate_arrow is a tolerance test, so it is NOT transitive: with A, B, C
    0.6pt apart and tol 0.75pt, [A, B, C] keeps [A, C] but [B, A, C] keeps [B].
    Document-order first-winner is intentional, for determinism.
    """
    kept: list[dict] = []
    for candidate in candidates:
        if any(
            is_duplicate_arrow(candidate, existing, vertex_tolerance_pt=vertex_tolerance_pt)
            for existing in kept
        ):
            qc_issues.append(
                f"Page {candidate['page']}: duplicate overlay Line annotation at "
                f"vertices={candidate['vertices']} — dropped."
            )
            continue
        kept.append(candidate)
    return kept


def extract_arrows(
    pdf_path: Path,
    annotations: list[AnnotationRecord],
    profile: Profile,
) -> tuple[list[ArrowRecord], list[str]]:
    """Extract Line arrow/connector annotations from the source aCRF PDF.

    annotations (from extract_annotations) are the tail-snap targets. Returns
    (records, qc_issues); no PDF is opened when profile.arrows.enabled is False.
    """
    if not profile.arrows.enabled:
        return [], []

    doc = fitz.open(str(pdf_path))
    try:
        with _clean_block_reader(pdf_path) as clean_blocks:
            return _arrows_from_doc(doc, annotations, profile, clean_blocks)
    finally:
        doc.close()


def _extract_page_arrows(
    page_num: int,
    line_annots: list[fitz.Annot],
    page_annotations: list[AnnotationRecord],
    profile: Profile,
    get_page_clean_blocks: Callable[[], list[TextBlock]],
) -> tuple[list[ArrowRecord], list[str]]:
    """Extract and deduplicate Line arrow connectors for a single page."""
    arrow_cfg = profile.arrows
    qc_issues: list[str] = []
    records: list[ArrowRecord] = []

    # Clean-page text blocks for head-text snap (plan D3): must never see
    # FreeText content, only printed CRF text. Fetched on first use.
    clean_blocks: list[TextBlock] | None = None
    page_annots = [(a.id, tuple(a.rect)) for a in page_annotations]

    raw_candidates: list[dict] = []
    for annot in line_annots:
        vertices = _line_vertices(annot)
        if len(vertices) != 2:
            qc_issues.append(
                f"Page {page_num}: Line annotation has {len(vertices)} vertices "
                "(expected 2) — skipped."
            )
            continue

        raw_line_ends = annot.line_ends
        line_ends = (
            (int(raw_line_ends[0]), int(raw_line_ends[1]))
            if raw_line_ends
            else (0, 0)
        )

        colors = annot.colors or {}
        stroke_color = _stroke_to_rgb(colors.get("stroke"))

        raw_candidates.append({
            "page": page_num,
            "vertices": (vertices[0], vertices[1]),
            "color": stroke_color,
            "annot": annot,
            "line_ends": line_ends,
        })

    deduped = _dedup_arrows(
        raw_candidates, arrow_cfg.dedup_vertex_tolerance_pt, qc_issues
    )

    for candidate in deduped:
        annot = candidate["annot"]
        vertices = candidate["vertices"]
        line_ends = candidate["line_ends"]

        v0_nearest = nearest_annotation_to_point(
            vertices[0], page_annots, arrow_cfg.tail_snap_radius_pt
        )
        v1_nearest = nearest_annotation_to_point(
            vertices[1], page_annots, arrow_cfg.tail_snap_radius_pt
        )

        classified = classify_endpoints(
            line_ends,
            v0_nearest,
            v1_nearest,
            arrow_cfg.tail_snap_radius_pt,
            arrow_cfg.tail_tie_epsilon_pt,
        )
        if classified.skip_reason is not None:
            qc_issues.append(
                f"Page {page_num}: arrow at vertices={vertices} skipped "
                f"({classified.skip_reason})."
            )
            continue

        tail_vertex = vertices[classified.tail_index]
        head_vertex = vertices[classified.head_index]

        tail_nearest = v0_nearest if classified.tail_index == 0 else v1_nearest
        tail_annotation_id = tail_nearest[0] if tail_nearest else None

        if clean_blocks is None:
            clean_blocks = get_page_clean_blocks()
        head_text, head_source_rect = _nearest_text_block_to_point(
            head_vertex, clean_blocks, arrow_cfg.head_text_search_radius_pt
        )
        if not head_text:
            off_row_reach = min(
                arrow_cfg.head_text_search_radius_pt, _HEAD_OFF_ROW_REACH_PT
            )
            qc_issues.append(
                f"Page {page_num}: arrow head at {head_vertex} has no text "
                f"on its row within {arrow_cfg.head_text_search_radius_pt}pt "
                f"or hugging it within {off_row_reach}pt — kept "
                "unresolved (head_text='')."
            )

        border = annot.border or {}
        _w = border.get("width")
        width = float(_w) if _w is not None and float(_w) > 0 else 1.0
        dashes = [float(d) for d in (border.get("dashes") or ())]
        raw_opacity = annot.opacity
        opacity = (
            1.0 if (raw_opacity is None or raw_opacity < 0)
            else max(0.0, min(1.0, float(raw_opacity)))
        )

        vertices_str = ",".join(f"{x:.4f}:{y:.4f}" for x, y in vertices)
        arrow_id = hashlib.sha1(
            f"{page_num}:{vertices_str}:{annot.xref}".encode()
        ).hexdigest()[:16]

        records.append(
            ArrowRecord(
                arrow_id=arrow_id,
                source_page=page_num,
                tail_vertex=tail_vertex,
                head_vertex=head_vertex,
                head_source_rect=head_source_rect,
                tail_annotation_id=tail_annotation_id,
                head_text=head_text,
                style=ArrowStyle(
                    stroke_color=candidate["color"],
                    width=width,
                    dashes=dashes,
                    tail_line_end=classified.tail_line_end,
                    head_line_end=classified.head_line_end,
                    opacity=opacity,
                ),
            )
        )

    return records, qc_issues


def _arrows_from_doc(
    doc: fitz.Document,
    annotations: list[AnnotationRecord],
    profile: Profile,
    get_clean_blocks: Callable[[int], list[TextBlock]],
) -> tuple[list[ArrowRecord], list[str]]:
    """extract_arrows over an already-open document.

    get_clean_blocks(page_index) is only called for pages with a classified arrow.
    """
    qc_issues: list[str] = []
    records: list[ArrowRecord] = []

    annots_by_page: dict[int, list[AnnotationRecord]] = {}
    for a in annotations:
        annots_by_page.setdefault(a.page, []).append(a)

    for page_index in range(doc.page_count):
        page = doc[page_index]
        line_annots = [
            annot for annot in page.annots()
            if annot.type and annot.type[0] == _LINE_ANNOT_TYPE_CODE
        ]
        if not line_annots:
            continue
        page_num = page_index + 1  # 1-indexed, matches AnnotationRecord.page
        page_recs, page_issues = _extract_page_arrows(
            page_num,
            line_annots,
            annots_by_page.get(page_num, []),
            profile,
            lambda idx=page_index: get_clean_blocks(idx),
        )
        records.extend(page_recs)
        qc_issues.extend(page_issues)

    return records, qc_issues
