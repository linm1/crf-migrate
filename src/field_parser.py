"""Phase 2: Extract CRF fields from the target blank CRF PDF."""
import re
import uuid
from pathlib import Path

import fitz  # PyMuPDF

from src.models import FieldRecord
from src.pdf_utils import (
    find_nearest_in_prepared, get_annotation_rects, get_text_blocks, prepare_left_column_blocks, unrotated_size,
)
from src.profile_models import Profile
from src.rule_engine import RuleEngine, TextBlock

_CODELIST_PAGE_RE = re.compile(r"^Codelist\b", re.IGNORECASE)
_DATE_RE = re.compile(r"^\s*(?:(?:MM|DD|MON|YYYY|YY)[\s/\-]*)+\s*$|\b\d{1,2}/\d{1,2}/\d{2,4}\b", re.IGNORECASE)
_CHECKBOX_RE = re.compile(r"^\s*(yes|no|y\s*/\s*n|yes\s*/\s*no)\s*$|[□☐☑✓✗]", re.IGNORECASE)
_TEXT_FIELD_RE = re.compile(r"_{3,}")
_INLINE_PROMPT_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_INLINE_LABEL_NORM_RE = re.compile(r"[^a-z0-9]+")
_MAX_LABEL_VERT_PX = 30.0
_HELPER_ROW_TOP_DELTA_PX = 4.0


def _text_field_has_inline_label(text: str) -> bool:
    """Return True when a text-field marker carries its own prompt text."""
    if (m := _TEXT_FIELD_RE.search(text)) is None:
        return False
    pre = _INLINE_PROMPT_WORD_RE.findall(text[:m.start()])
    return bool(pre and _INLINE_PROMPT_WORD_RE.findall(text[m.end():])) or len(pre) >= 2


def _label_is_inline_stub(label: str, marker_text: str) -> bool:
    if (m := _TEXT_FIELD_RE.search(marker_text)) is None:
        return False
    nl = _INLINE_LABEL_NORM_RE.sub(" ", label.lower()).strip()
    np = _INLINE_LABEL_NORM_RE.sub(" ", marker_text[:m.start()].lower()).strip()
    return bool(nl and np and np.startswith(nl) and np != nl)


def extract_fields(pdf_path: Path, profile: Profile, rule_engine: RuleEngine) -> list[FieldRecord]:
    """Extract and classify all form fields from a blank target CRF PDF."""
    with fitz.open(str(pdf_path)) as doc:
        return [r for i in range(doc.page_count) for r in _process_page(doc[i], i + 1, profile, rule_engine)]


def _process_page(page: fitz.Page, page_num: int, profile: Profile, rule_engine: RuleEngine) -> list[FieldRecord]:
    text_blocks = _get_text_blocks(page)
    if page.rect.height > 0:
        cutoff = (profile.form_name_rules.top_region_fraction or 0.35) * page.rect.height
        if any(b["rect"][1] <= cutoff and _CODELIST_PAGE_RE.search(b["text"]) for b in text_blocks):
            return []
    visit = rule_engine.extract_visit(" ".join(b["text"] for b in text_blocks)) or ""
    markers: list[tuple[TextBlock, str]] = []
    non_markers: list[TextBlock] = []
    for block in text_blocks:
        t = block["text"]
        if _DATE_RE.search(t):
            markers.append((block, "date_field"))
        elif _CHECKBOX_RE.search(t):
            markers.append((block, "checkbox"))
        elif _TEXT_FIELD_RE.search(t):
            markers.append((block, "text_field"))
        else:
            non_markers.append(block)
    excl = rule_engine.anchor_exclude_patterns
    page_w, page_h = unrotated_size(page)
    records = _collect_section_headers(
        non_markers, page_num, "", visit, profile.form_name_rules.min_font_size, excl, page_w, page_h
    ) + _resolve_marker_labels(
        markers, non_markers, page_num, "", visit, profile.anchor_text_config.left_column_tolerance_px, excl, page_w, page_h
    )
    if not records:
        return []
    fn_excl = rule_engine.form_name_exclude_patterns
    form_name = next((r.label for r in sorted(records, key=lambda r: (r.rect[1], r.rect[0]))
                      if not any(p.search(r.label) for p in fn_excl)), "")
    return [r.model_copy(update={"form_name": form_name}) for r in records]


def _collect_section_headers(
    non_marker_blocks: list[TextBlock], page_num: int, form_name: str, visit: str,
    min_header_size: float, exclude_patterns: list[re.Pattern[str]], page_width: float, page_height: float,
) -> list[FieldRecord]:
    return [
        FieldRecord(id=str(uuid.uuid4()), page=page_num, label=b["text"].strip(), form_name=form_name,
                    visit=visit, rect=b["rect"], field_type="section_header", page_width=page_width, page_height=page_height)
        for b in non_marker_blocks
        if (b["bold"] or b["font_size"] >= min_header_size) and not any(p.search(b["text"].strip()) for p in exclude_patterns)
    ]


def _resolve_marker_labels(
    marker_blocks: list[tuple[TextBlock, str]], non_marker_blocks: list[TextBlock], page_num: int,
    form_name: str, visit: str, left_col_tolerance: float, exclude_patterns: list[re.Pattern[str]],
    page_width: float, page_height: float,
) -> list[FieldRecord]:
    prepared = prepare_left_column_blocks(non_marker_blocks, left_col_tolerance, exclude_patterns)
    records: list[FieldRecord] = []
    for block, field_type in marker_blocks:
        marker_text = block["text"].strip()
        label, label_rect = find_nearest_in_prepared(block["rect"], prepared, max_vert_distance_px=_MAX_LABEL_VERT_PX)
        if field_type == "text_field" and _text_field_has_inline_label(marker_text):
            delta = (label_rect[1] - block["rect"][1]) if label_rect else 0.0
            if not label or (label_rect and (delta > _HELPER_ROW_TOP_DELTA_PX or (abs(delta) <= _HELPER_ROW_TOP_DELTA_PX and _label_is_inline_stub(label, marker_text)))):
                label = marker_text
        records.append(FieldRecord(
            id=str(uuid.uuid4()), page=page_num, label=label or marker_text, form_name=form_name,
            visit=visit, rect=block["rect"], field_type=field_type, page_width=page_width, page_height=page_height,
        ))
    return records


def _get_text_blocks(page: fitz.Page) -> list[TextBlock]:
    """Extract text blocks excluding spans inside FreeText annotation rects only."""
    return get_text_blocks(page, annot_rects=get_annotation_rects(page, types=["FreeText"]) or None)
