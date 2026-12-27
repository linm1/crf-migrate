"""Core rule evaluation engine — no PDF or UI dependencies."""
import re
from typing import TypedDict

from src.profile_models import Profile, RuleCondition

_VISIT_GROUP_RE = re.compile(r"\{(\d+)\}")


class TextBlock(TypedDict):
    text: str
    font_size: float
    bold: bool
    rect: list[float]


class RuleEngine:
    """Evaluates immutable profile rules against annotation and page text data."""

    def __init__(self, profile: Profile) -> None:
        self._profile = profile
        self._domain_codes: frozenset[str] = frozenset(profile.domain_codes)
        self._form_name_excludes: list[re.Pattern[str]] = [
            re.compile(p, re.IGNORECASE) for p in profile.form_name_rules.exclude_patterns
        ]
        self._anchor_excludes: list[re.Pattern[str]] = self._form_name_excludes
        self._compiled_rules = [
            (
                rule.category,
                rule.conditions,
                re.compile(rule.conditions.regex, re.IGNORECASE) if rule.conditions.regex is not None else None,
                rule.conditions.contains.lower() if rule.conditions.contains is not None else None,
                rule.conditions.starts_with.lower() if rule.conditions.starts_with is not None else None,
                rule.conditions.subject_is.lower() if rule.conditions.subject_is is not None else None,
                self._describe_rule(i + 1, rule.conditions),
            )
            for i, rule in enumerate(profile.classification_rules)
        ]
        self._compiled_visits = [(re.compile(vr.regex, re.IGNORECASE), vr.value) for vr in profile.visit_rules]
        prefix = profile.form_name_rules.label_prefix
        self._prefix_pat = (
            re.compile(rf"^{re.escape(prefix.rstrip(':'))}\s*:\s*(.+)$", re.IGNORECASE)
            if prefix is not None else None
        )

    def _matches(
        self, cond: RuleCondition, content: str, content_low: str, content_len: int,
        has_nl: bool, subj_low: str, regex_pat: re.Pattern[str] | None,
        contains_low: str | None, starts_low: str | None, rule_subj_low: str | None,
    ) -> bool:
        if cond.max_length is not None and content_len > cond.max_length:
            return False
        if cond.min_length is not None and content_len < cond.min_length:
            return False
        if rule_subj_low is not None and subj_low != rule_subj_low:
            return False
        if contains_low is not None and contains_low not in content_low:
            return False
        if starts_low is not None and not content_low.startswith(starts_low):
            return False
        if cond.multi_line is not None and has_nl != cond.multi_line:
            return False
        regex_match = regex_pat.search(content) if regex_pat is not None else None
        if regex_pat is not None and not regex_match:
            return False
        if cond.domain_in is not None:
            groups = regex_match.groups() if regex_match is not None else ()
            if not groups or groups[0] not in self._domain_codes:
                return False
        return True

    def classify(self, content: str, subject: str) -> tuple[str, str]:
        """Return (category, matched_rule) for the first matching rule, or fallback."""
        c_low, s_low, c_len, has_nl = content.lower(), subject.lower(), len(content), ("\r" in content or "\n" in content)
        for category, cond, regex_pat, contains_low, starts_low, rule_subj_low, desc in self._compiled_rules:
            if self._matches(cond, content, c_low, c_len, has_nl, s_low, regex_pat, contains_low, starts_low, rule_subj_low):
                return category, desc
        return "sdtm_mapping", "Rule N: ultimate fallback (no rule matched)"

    def extract_form_name(self, text_blocks: list[TextBlock], page_height: float | None = None) -> str:
        """Identify the CRF form title using label_prefix, top region filter, and strategy."""
        cfg = self._profile.form_name_rules
        if self._prefix_pat is not None:
            for block in text_blocks:
                if m := self._prefix_pat.match(block["text"].strip()):
                    return m.group(1).strip()
        if cfg.top_region_fraction is not None and page_height and page_height > 0:
            cutoff = cfg.top_region_fraction * page_height
            eligible = [b for b in text_blocks if b["rect"][1] <= cutoff]
        else:
            eligible = list(text_blocks)
        if cfg.strategy == "top_left_block":
            return self._scan_top_left_block(eligible)
        for block in sorted(eligible, key=lambda b: (0 if b["bold"] else 1, -b["font_size"], b["rect"][1])):
            text = block["text"].strip()
            if text and block["font_size"] >= cfg.min_font_size and not any(p.search(text) for p in self._form_name_excludes):
                return text
        return ""

    def _scan_top_left_block(self, eligible: list[TextBlock]) -> str:
        if not eligible:
            return ""
        thr = min(b["rect"][0] for b in eligible) + self._profile.anchor_text_config.left_column_tolerance_px
        for block in sorted((b for b in eligible if b["rect"][0] <= thr), key=lambda b: b["rect"][1]):
            text = block["text"].strip()
            if text and not any(p.search(text) for p in self._form_name_excludes):
                return text
        return ""

    def extract_visit(self, page_text: str) -> str:
        """Return single-pass substituted value for the first matching visit rule, or ''."""
        for pattern, template in self._compiled_visits:
            if match := pattern.search(page_text):
                groups = match.groups()
                return _VISIT_GROUP_RE.sub(
                    lambda m: (groups[int(m.group(1)) - 1] or "") if 1 <= int(m.group(1)) <= len(groups) else m.group(0),
                    template,
                )
        return ""

    @property
    def anchor_exclude_patterns(self) -> list[re.Pattern[str]]:
        return self._anchor_excludes

    @property
    def form_name_exclude_patterns(self) -> list[re.Pattern[str]]:
        return self._form_name_excludes

    def _evaluate_conditions(self, cond: RuleCondition, content: str, subject: str) -> bool:
        return self._matches(
            cond, content, content.lower(), len(content), "\r" in content or "\n" in content, subject.lower(),
            re.compile(cond.regex, re.IGNORECASE) if cond.regex is not None else None,
            cond.contains.lower() if cond.contains is not None else None,
            cond.starts_with.lower() if cond.starts_with is not None else None,
            cond.subject_is.lower() if cond.subject_is is not None else None,
        )

    def _describe_rule(self, rule_num: int, cond: RuleCondition) -> str:
        parts = [
            *(["fallback"] if cond.fallback else []),
            *([f"subject_is='{cond.subject_is}'"] if cond.subject_is is not None else []),
            *([f"max_length={cond.max_length}"] if cond.max_length is not None else []),
            *([f"min_length={cond.min_length}"] if cond.min_length is not None else []),
            *([f"contains='{cond.contains}'"] if cond.contains is not None else []),
            *([f"starts_with='{cond.starts_with}'"] if cond.starts_with is not None else []),
            *(["multi_line"] if cond.multi_line else []),
            *([f"regex='{cond.regex}'"] if cond.regex is not None else []),
            *(["domain_in=domain_codes"] if cond.domain_in is not None else []),
        ]
        return f"Rule {rule_num}: {', '.join(parts) if parts else 'conditions'}"
