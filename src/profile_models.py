"""Pydantic v2 models for CRF-Migrate profile schema."""
import re
from typing import Annotated

from pydantic import BaseModel, Field, field_validator, model_validator

_VALID_FORM_NAME_STRATEGIES = {"largest_bold_text", "top_left_block"}


# Ranges match the profile editor widgets, which raise on values outside them.
_Unit = Annotated[float, Field(ge=0.0, le=1.0)]
_FontSize = Annotated[float, Field(ge=4.0, le=72.0)]


def _check_regex(pattern: str) -> str:
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid regex pattern '{pattern}': {exc}") from exc
    return pattern


class RuleCondition(BaseModel):
    model_config = {"extra": "forbid"}
    contains: str | None = None
    starts_with: str | None = None
    regex: str | None = None
    domain_in: str | None = None
    multi_line: bool | None = None
    max_length: int | None = None
    min_length: int | None = None
    subject_is: str | None = None
    fallback: bool | None = None

    @model_validator(mode="after")
    def validate_regex_syntax(self) -> "RuleCondition":
        if self.regex is not None:
            _check_regex(self.regex)
        return self


class ClassificationRule(BaseModel):
    conditions: RuleCondition
    category: str


class FormNameConfig(BaseModel):
    strategy: str = "largest_bold_text"
    min_font_size: float = Field(default=12.0, ge=1.0, allow_inf_nan=False)
    exclude_patterns: list[str] = []
    top_region_fraction: float | None = Field(default=None, ge=0.05, le=1.0)
    label_prefix: str | None = None

    @field_validator("exclude_patterns")
    @classmethod
    def validate_exclude_patterns(cls, v: list[str]) -> list[str]:
        # A blank pattern matches every block, so it is dropped rather than saved.
        return [_check_regex(p) for p in v if p.strip()]

    @field_validator("strategy")
    @classmethod
    def validate_strategy(cls, v: str) -> str:
        if v not in _VALID_FORM_NAME_STRATEGIES:
            raise ValueError(
                f"Unknown form_name strategy '{v}'. Valid values: {sorted(_VALID_FORM_NAME_STRATEGIES)}"
            )
        return v


class VisitRule(BaseModel):
    regex: str
    value: str

    @field_validator("regex")
    @classmethod
    def validate_regex(cls, v: str) -> str:
        return _check_regex(v)


class AnchorTextConfig(BaseModel):
    radius_px: float = 100.0
    prefer_direction: list[str] = ["left", "above"]
    left_column_tolerance_px: float = 50.0


class AnnotationFilter(BaseModel):
    include_types: list[str] = ["FreeText"]
    exclude_empty: bool = True
    min_content_length: int = 1


class MatchingConfig(BaseModel):
    exact_threshold: _Unit = 1.0
    fuzzy_same_form_threshold: _Unit = 0.80
    fuzzy_cross_form_threshold: _Unit = 0.90
    position_fallback_confidence: _Unit = 0.50
    visit_boost: float = 5.0


class StyleDefaults(BaseModel):
    font: str = "Arial"
    font_size: _FontSize = 10.0
    domain_label_font_size: _FontSize = 14.0
    text_color: list[_Unit] = [0.0, 0.0, 0.0]
    border_color: list[_Unit] = [0.0, 0.0, 0.0]
    fill_color: list[float] | None = None
    use_source_style: bool = False


class ProfileMeta(BaseModel):
    name: str
    version: str = "1.0"
    description: str = ""
    author: str = ""
    parent: str | None = None


class ArrowsConfig(BaseModel):
    """Thresholds for arrow/line connector extraction, resolution, and placement."""

    enabled: bool = True
    tail_snap_radius_pt: float = Field(default=12.0, gt=0)
    head_text_search_radius_pt: float = Field(default=20.0, gt=0)
    head_fuzzy_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    size_similarity_tolerance: float = Field(default=0.20, ge=0.0, le=1.0)
    tail_tie_epsilon_pt: float = Field(default=0.5, ge=0.0)
    dedup_vertex_tolerance_pt: float = Field(default=0.75, ge=0.0)


class Profile(BaseModel):
    meta: ProfileMeta
    domain_codes: list[str]
    classification_rules: list[ClassificationRule]
    form_name_rules: FormNameConfig = FormNameConfig()
    visit_rules: list[VisitRule] = []
    anchor_text_config: AnchorTextConfig = AnchorTextConfig()
    annotation_filter: AnnotationFilter = AnnotationFilter()
    matching_config: MatchingConfig = MatchingConfig()
    style_defaults: StyleDefaults = StyleDefaults()
    arrows: ArrowsConfig = ArrowsConfig()
