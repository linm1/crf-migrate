"""Phase 2: Extract CRF fields from the target blank CRF PDF.

Two passes per page: Pass A identifies marker blocks (date/checkbox/text-field
patterns); Pass B resolves each marker's nearest left-column label.
"""
import re
import uuid
from pathlib import Path

import fitz  # PyMuPDF

from src.models import FieldRecord
from src.pdf_utils import (
    find_nearest_label_prepared,
    get_annotation_rects,
    get_text_blocks,
    prepare_label_candidates,
)
from src.profile_models import Profile
from src.rule_engine import RuleEngine, TextBlock

# Sentinel pattern: pages whose top region contains this text are lookup/codelist
# tables, not fillable CRF forms.  They produce no FieldRecords.
_CODELIST_PAGE_RE = re.compile(r"^Codelist\b", re.IGNORECASE)

# Regex patterns for field-type heuristics
_DATE_RE = re.compile(
    r"^\s*(?:(?:MM|DD|MON|YYYY|YY)[\s/\-]*)+\s*$"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b",
    re.IGNORECASE,
)
_CHECKBOX_RE = re.compile(
    r"^\s*(yes|no|y\s*/\s*n|yes\s*/\s*no)\s*$|[□☐☑✓✗]",
    re.IGNORECASE,
)
_TEXT_FIELD_RE = re.compile(r"_{3,}")
_INLINE_PROMPT_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_INLINE_LABEL_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")
# Maximum vertical distance (px) for Pass B label search — approx 2.5 lines at 12pt
_MAX_LABEL_VERT_PX = 30.0
# Minimum top-edge delta (px) to treat a lower candidate as a helper row.
_HELPER_ROW_TOP_DELTA_PX = 4.0  # ~4pt at 72dpi — separates same-row jitter (<=1px) from a true helper row


def _text_field_has_inline_label(text: str) -> bool:
    """Return True when a text-field marker already carries its own prompt text.

    Only the first underscore run is examined; forms with a leading blank (e.g. '_____ _____ something') return False.
    """
    match = _TEXT_FIELD_RE.search(text)
    if match is None:
        return False
    prompt_prefix = text[:match.start()]
    prompt_suffix = text[match.end():]
    prefix_words = _INLINE_PROMPT_WORD_RE.findall(prompt_prefix)
    suffix_words = _INLINE_PROMPT_WORD_RE.findall(prompt_suffix)
    return bool(prefix_words and suffix_words) or len(prefix_words) >= 2


def _label_is_inline_stub(label: str, marker_text: str) -> bool:
    """Return True when a nearby label is only a stub of the inline marker text."""
    match = _TEXT_FIELD_RE.search(marker_text)
    if match is None:
        return False
    marker_prefix = marker_text[:match.start()]
    normalized_label = _INLINE_LABEL_NORMALIZE_RE.sub(" ", label.lower()).strip()
    normalized_prefix = _INLINE_LABEL_NORMALIZE_RE.sub(" ", marker_prefix.lower()).strip()
    if not normalized_label or not normalized_prefix:
        return False
    return normalized_prefix.startswith(normalized_label) and normalized_prefix != normalized_label


def extract_fields(
    pdf_path: Path,
    profile: Profile,
    rule_engine: RuleEngine,
) -> list[FieldRecord]:
    """Extract all form fields of a blank target CRF PDF, one FieldRecord per span."""
    doc = fitz.open(str(pdf_path))
    try:
        records: list[FieldRecord] = []
        for page_index in range(doc.page_count):
            page = doc[page_index]
            page_num = page_index + 1
            page_records = _process_page(page, page_num, profile, rule_engine)
            records.extend(page_records)
    finally:
        doc.close()
    return records


def _process_page(
    page: fitz.Page,
    page_num: int,
    profile: Profile,
    rule_engine: RuleEngine,
    ft_annot_rects: list[fitz.Rect] | None = None,
) -> list[FieldRecord]:
    """Extract fields from a single page using a two-pass spatial algorithm.

    Pass A: blocks matching _DATE_RE, _CHECKBOX_RE or _TEXT_FIELD_RE are markers.
    Bold or large-font non-markers become section_header records.
    Pass B: each marker takes its nearest label, else its own text.

    form_name is the label of the topmost-leftmost non-excluded record; running
    extract_form_name() on raw blocks was prone to cross-page contamination and
    font/bold heuristic failures.
    """
    text_blocks = (
        _get_text_blocks(page) if ft_annot_rects is None
        else get_text_blocks(page, annot_rects=ft_annot_rects)
    )

    # Extract page dimensions for field bounds tracking
    page_w = page.rect.width
    page_h = page.rect.height

    # --- Codelist page sentinel: skip lookup-table pages entirely ---
    # Their data rows (e.g. "SCREENING (SV1)", "DAY 1") would otherwise be picked
    # up as spurious form names.
    if page.rect.height > 0:
        top_cutoff = (profile.form_name_rules.top_region_fraction or 0.35) * page.rect.height
        for block in text_blocks:
            if block["rect"][1] <= top_cutoff and _CODELIST_PAGE_RE.search(block["text"]):
                return []

    page_text = " ".join(b["text"] for b in text_blocks)
    visit = rule_engine.extract_visit(page_text) or ""

    min_header_size = profile.form_name_rules.min_font_size
    left_col_tol = profile.anchor_text_config.left_column_tolerance_px
    exclude_patterns = rule_engine.anchor_exclude_patterns

    # --- Pass A: partition blocks into markers vs non-markers ---
    marker_blocks: list[tuple[TextBlock, str]] = []  # (block, field_type)
    non_marker_blocks: list[TextBlock] = []

    # Priority order is deliberate: date_field > checkbox > text_field
    # A date placeholder (MM/DD/YYYY) must not be downgraded to a plain text_field.
    for block in text_blocks:
        text = block["text"]
        if _DATE_RE.search(text):
            marker_blocks.append((block, "date_field"))
        elif _CHECKBOX_RE.search(text):
            marker_blocks.append((block, "checkbox"))
        elif _TEXT_FIELD_RE.search(text):
            marker_blocks.append((block, "text_field"))
        else:
            non_marker_blocks.append(block)

    # Build all records with form_name="" — filled in after all records exist
    headers = _collect_section_headers(
        non_marker_blocks, page_num, form_name="", visit=visit,
        min_header_size=min_header_size, exclude_patterns=exclude_patterns,
        page_width=page_w, page_height=page_h,
    )
    markers = _resolve_marker_labels(
        marker_blocks, non_marker_blocks, page_num, form_name="", visit=visit,
        left_col_tolerance=left_col_tol, exclude_patterns=exclude_patterns,
        page_width=page_w, page_height=page_h,
    )
    records = headers + markers

    if not records:
        return []

    # Skipping excluded labels keeps boilerplate ("CDISC", "Page 1 of 109") out.
    form_name_excludes = rule_engine.form_name_exclude_patterns
    sorted_records = sorted(records, key=lambda r: (r.rect[1], r.rect[0]))
    form_name = ""
    for r in sorted_records:
        if not any(pat.search(r.label) for pat in form_name_excludes):
            form_name = r.label
            break

    return [r.model_copy(update={"form_name": form_name}) for r in records]


def _collect_section_headers(
    non_marker_blocks: list[TextBlock],
    page_num: int,
    form_name: str,
    visit: str,
    min_header_size: float,
    exclude_patterns: list[re.Pattern[str]],
    page_width: float,
    page_height: float,
) -> list[FieldRecord]:
    """Return a section_header record for every non-marker block that is bold or at
    least min_header_size and matches no exclude pattern.
    """
    records: list[FieldRecord] = []
    for block in non_marker_blocks:
        # Classify as section header if bold OR large font
        if not block["bold"] and block["font_size"] < min_header_size:
            continue
        text = block["text"].strip()
        if any(p.search(text) for p in exclude_patterns):
            continue
        records.append(
            FieldRecord(
                id=str(uuid.uuid4()),
                page=page_num,
                label=text,
                form_name=form_name,
                visit=visit,
                rect=block["rect"],
                field_type="section_header",
                page_width=page_width,
                page_height=page_height,
            )
        )
    return records


def _resolve_marker_labels(
    marker_blocks: list[tuple[TextBlock, str]],
    non_marker_blocks: list[TextBlock],
    page_num: int,
    form_name: str,
    visit: str,
    left_col_tolerance: float,
    exclude_patterns: list[re.Pattern[str]],
    page_width: float,
    page_height: float,
) -> list[FieldRecord]:
    """Pass B: resolve the nearest human-readable label for each marker block.

    All non-marker blocks, large-font headers included, are candidates. The
    _MAX_LABEL_VERT_PX cap stops a distant section header being used as a label.
    """
    records: list[FieldRecord] = []
    prepared = prepare_label_candidates(non_marker_blocks, left_col_tolerance, exclude_patterns)
    for block, field_type in marker_blocks:
        marker_text = block["text"].strip()
        label, label_rect = find_nearest_label_prepared(
            block["rect"], prepared, max_vert_distance_px=_MAX_LABEL_VERT_PX
        )
        if field_type == "text_field" and _text_field_has_inline_label(marker_text):
            # Inline prompt+marker spans should keep their own text when the
            # nearest candidate is a helper line below, not the true label.
            helper_below = bool(
                label_rect and (label_rect[1] - block["rect"][1]) > _HELPER_ROW_TOP_DELTA_PX
            )
            same_row_stub = bool(
                label_rect
                and abs(label_rect[1] - block["rect"][1]) <= _HELPER_ROW_TOP_DELTA_PX
                and _label_is_inline_stub(label, marker_text)
            )
            if not label or helper_below or same_row_stub:
                label = marker_text
        if not label:
            # Graceful degradation: use the marker text itself
            label = marker_text
        records.append(
            FieldRecord(
                id=str(uuid.uuid4()),
                page=page_num,
                label=label,
                form_name=form_name,
                visit=visit,
                rect=block["rect"],
                field_type=field_type,
                page_width=page_width,
                page_height=page_height,
            )
        )
    return records


def _get_text_blocks(page: fitz.Page) -> list[TextBlock]:
    """Extract text blocks, excluding spans inside FreeText annotation boxes.

    A target may be an annotated aCRF, whose SDTM FreeText appearances surface as
    ordinary text. Filter ONLY FreeText, never AcroForm Widget rects: filtering
    widgets silently dropped adjacent label text.
    """
    annot_rects = get_annotation_rects(page, types=["FreeText"])
    return get_text_blocks(page, annot_rects=annot_rects)
