"""Regression checks for responsive labels and the profile action controls."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import ui.components as components
import ui.phase3_review as review
import ui.profile_editor as editor


def test_domain_buttons_share_one_wrapping_group(monkeypatch):
    st = MagicMock()
    st.button.return_value = False
    st.text_input.return_value = ""
    st.columns.return_value = [MagicMock() for _ in range(3)]
    monkeypatch.setattr(editor, "st", st)
    codes = [f"DOMAIN_{n:02d}" for n in range(21)]
    editor._render_domain_codes_tab({"domain_codes": codes[::-1]})
    st.container.assert_any_call(horizontal=True, key="domain_codes")
    st.columns.assert_called_once()
    buttons = [call for call in st.button.call_args_list if call.kwargs["key"].startswith("del_code_")]
    assert [call.args[0] for call in buttons] == codes
    assert [call.kwargs["help"] for call in buttons] == [f"Remove {code}" for code in codes]


def test_rule_summary_keeps_conditions_after_the_third():
    conditions = {"regex": "DM", "starts_with": "D", "multi_line": True, "min_length": 42}
    assert "min_length=42" in editor._cond_summary(conditions)


def test_breakdown_preserves_order_and_zero_counts(monkeypatch):
    st = MagicMock()
    monkeypatch.setattr(components, "st", st)
    components.render_breakdown("By Type", ["position_only", "unmatched"], {"unmatched": 2})
    st.subheader.assert_called_once_with("By Type")
    markup = st.markdown.call_args.args[0]
    assert markup.index("position_only") < markup.index(">0<") < markup.index("unmatched") < markup.index(">2<")


def test_match_badge_escapes_text_without_shortening_it(monkeypatch):
    st = MagicMock()
    monkeypatch.setattr(components, "st", st)
    components.render_match_type_badge("position_only <review>")
    assert "position_only &lt;review&gt;" in st.markdown.call_args.args[0]


def test_collapsed_pattern_and_filter_inputs_have_accessible_names(monkeypatch):
    st = MagicMock()
    st.columns.return_value = [MagicMock(), MagicMock()]
    st.button.return_value = False
    monkeypatch.setattr(editor, "st", st)
    monkeypatch.setattr(review, "st", st)

    editor._render_visit_rules_tab({"visit_rules": [{"regex": "Screening"}]})
    editor._render_form_name_tab({"form_name_rules": {"exclude_patterns": ["Draft"]}})
    review._render_drawer_field_picker(
        SimpleNamespace(annotation_id="a0"), SimpleNamespace(form_name="Demo"), [], 0.0, 0.8
    )

    labels = {call.kwargs["key"]: call.args[0] for call in st.text_input.call_args_list}
    assert labels["vr_regex_0"] == "Visit pattern 1"
    assert labels["fnr_pat_0"] == "Exclude pattern 1"
    assert labels["p3_drawer_search_a0"] == "Filter fields"
