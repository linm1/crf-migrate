"""Pydantic v2 data models for CRF-Migrate."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

_BOLD_PATTERN = re.compile(r"(?i)(bold|hebo|hebi|cobo|cobi|tibo|tibi)")
_ITALIC_PATTERN = re.compile(r"(?i)(italic|oblique|heit|hebi|coit|cobi|tiit|tibi)")


class StyleInfo(BaseModel):
    """Font and color styling for a PDF FreeText annotation."""

    model_config = {"frozen": True}
    font: str = "Arial"
    font_size: float = 10.0
    text_color: list[float] = [0.0, 0.0, 0.0]
    border_color: list[float] = [0.0, 0.0, 0.0]
    fill_color: list[float] | None = None
    border_width: float = 1.0
    border_dashes: list[int] | None = None

    @property
    def is_bold(self) -> bool:
        return bool(_BOLD_PATTERN.search(self.font))

    @property
    def is_italic(self) -> bool:
        return bool(_ITALIC_PATTERN.search(self.font))


class AnnotationRecord(BaseModel):
    """A single SDTM annotation extracted from the source aCRF (Phase 1)."""

    model_config = {"frozen": True}
    id: str
    page: int
    content: str
    domain: str
    category: str
    matched_rule: str
    rect: list[float]
    anchor_text: str = ""
    anchor_rect: list[float] | None = None
    form_name: str = ""
    visit: str = ""
    style: StyleInfo = StyleInfo()
    rotation: int = 0


class FieldRecord(BaseModel):
    """An identifiable field extracted from the target blank CRF (Phase 2)."""

    model_config = {"frozen": True}
    id: str
    page: int
    label: str
    form_name: str = ""
    visit: str = ""
    rect: list[float]
    field_type: str
    page_width: float = 0.0
    page_height: float = 0.0


class MatchRecord(BaseModel):
    """Links a source annotation to a target field with match metadata (Phase 3)."""

    model_config = {"frozen": True}
    annotation_id: str
    field_id: str | None
    match_type: str
    confidence: float
    target_rect: list[float]
    target_page: int = 0
    status: Literal["pending", "approved", "re-pairing"] = "re-pairing"
    user_notes: str = ""
    placement_adjusted: bool = False


class ArrowStyle(BaseModel):
    """Stroke, width, dash, and role-resolved line-end styling for a Line annotation."""

    stroke_color: tuple[float, float, float]
    width: float = Field(gt=0)
    dashes: list[float]
    tail_line_end: int
    head_line_end: int
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)


class ArrowRecord(BaseModel):
    """An extracted arrow/line connector from the source aCRF (Phase 1)."""

    arrow_id: str
    source_page: int
    tail_vertex: tuple[float, float]
    head_vertex: tuple[float, float]
    head_source_rect: tuple[float, float, float, float] | None = None
    tail_annotation_id: str | None
    head_text: str
    style: ArrowStyle


class ArrowMatch(BaseModel):
    """Arrow head-resolution result computed at Phase 4 against final matches."""

    arrow_id: str
    target_page: int | None
    target_field_id: str | None
    head_target_rect: tuple[float, float, float, float] | None
    head_match_method: Literal[
        "fuzzy_in_field", "transformed_proximity", "fuzzy_on_page", "unresolved"
    ]
    head_confidence: float = Field(ge=0.0, le=1.0)
    skip_reason: str | None = None
