"""Profile editor UI for CRF-Migrate."""
import copy
from pathlib import Path

import streamlit as st
import yaml

from src.profile_loader import list_profiles, load_profile, validate_profile_data
from src.profile_models import Profile
from src.rule_engine import RuleEngine

_EDITOR_LIST_FIELDS = ("domain_codes", "classification_rules", "visit_rules")
_EDITOR_DICT_FIELDS = ("form_name_rules", "matching_config", "style_defaults")
_RULE_CATEGORIES = ["sdtm_mapping", "domain_label", "not_submitted", "note", "_exclude"]
_MATCH_SLIDERS = (
    ("exact_threshold", "Exact Threshold", 1.0), ("fuzzy_same_form_threshold", "Fuzzy Same-Form Threshold", 0.80),
    ("fuzzy_cross_form_threshold", "Fuzzy Cross-Form Threshold", 0.90), ("position_fallback_confidence", "Position Fallback Confidence", 0.50),
)


def render_profile_editor(profiles_dir: Path) -> None:
    names = list_profiles(profiles_dir)
    if not names:
        st.warning("No profiles found in profiles/ directory.")
        return
    selected = st.session_state.get("profile_name", names[0])
    if selected not in names:
        selected = names[0]
    with st.container(key="page_toolbar"):
        title, tb_dup, tb_imp, tb_save = st.columns([5, 1, 1, 1])
        title.header("Profile Editor")
    with tb_dup:
        if st.button("Duplicate", key="pe_dup", help="Duplicate profile", use_container_width=True):
            _duplicate_profile(profiles_dir, selected)
            st.rerun()
    with tb_imp:
        if st.button("Import", key="pe_imp_toggle", help="Import YAML profile", use_container_width=True):
            st.session_state["pe_show_import"] = not st.session_state.get("pe_show_import", False)
    with tb_save:
        save_requested = st.button("Save", key="pe_save_top", help="Save profile", type="primary", use_container_width=True)
    if st.session_state.get("pe_show_import", False):
        if (uploaded := st.file_uploader("Upload YAML profile", type=["yaml", "yml"], key="profile_import", label_visibility="visible")) is not None:
            _import_yaml(profiles_dir, uploaded)
            st.session_state["pe_show_import"] = False
            st.rerun()
    if "draft_profile_data" not in st.session_state:
        _reset_draft(profiles_dir, selected)
    draft, tabs = st.session_state["draft_profile_data"], st.tabs(["Domains", "Classification", "Visits", "Form Name", "Matching", "Style", "YAML"])
    with tabs[0]:
        _render_domain_codes_tab(draft)
    with tabs[1]:
        _render_classification_rules_tab(draft, profiles_dir, selected)
        st.divider()
        _render_rule_tester()
    with tabs[2]:
        _render_visit_rules_tab(draft)
    with tabs[3]:
        _render_form_name_tab(draft)
    with tabs[4]:
        _render_matching_tab(draft)
    with tabs[5]:
        _render_style_tab(draft)
    with tabs[6]:
        _render_yaml_tab(draft, selected)
    if save_requested:
        _save_profile(profiles_dir, selected, draft)


def _reset_draft(profiles_dir: Path, name: str) -> None:
    try:
        dump = load_profile(profiles_dir / f"{name}.yaml", profiles_dir).model_dump()
    except Exception:
        dump = {}
    st.session_state["draft_profile_data"], st.session_state["original_profile_data"] = copy.deepcopy(dump), copy.deepcopy(dump)


def _select_new_profile(name: str, msg: str) -> None:
    st.session_state["profile_name"] = name
    st.session_state.pop("draft_profile_data", None)
    st.session_state.pop("original_profile_data", None)
    st.success(msg)


def _duplicate_profile(profiles_dir: Path, source_name: str) -> None:
    new_name, i = f"{source_name}_copy", 2
    dest = profiles_dir / f"{new_name}.yaml"
    while dest.exists():
        new_name, dest, i = f"{source_name}_copy{i}", profiles_dir / f"{source_name}_copy{i}.yaml", i + 1
    raw = yaml.safe_load((profiles_dir / f"{source_name}.yaml").read_text(encoding="utf-8")) or {}
    raw.setdefault("meta", {})["name"] = new_name
    dest.write_text(yaml.dump(raw, allow_unicode=True), encoding="utf-8")
    _select_new_profile(new_name, f"Duplicated to '{new_name}'")


def _import_yaml(profiles_dir: Path, uploaded) -> None:
    try:
        raw = yaml.safe_load(uploaded.read()) or {}
        name = raw.get("meta", {}).get("name", uploaded.name.replace(".yaml", "").replace(".yml", ""))
        (profiles_dir / f"{name}.yaml").write_text(yaml.dump(raw, allow_unicode=True), encoding="utf-8")
        _select_new_profile(name, f"Imported profile '{name}'")
    except Exception as exc:
        st.error(f"Import failed: {exc}")


def _render_domain_codes_tab(draft: dict) -> None:
    codes = sorted(draft.get("domain_codes", []))
    with st.container(key="domain_entry"):
        h_title, h_input, h_add = st.columns([3, 2, 1])
    with h_title:
        st.markdown('<p class="pe-section-title">Domain Codes</p>', unsafe_allow_html=True)
    with h_input:
        new_code = st.text_input("New domain code", placeholder="New domain code", key="new_domain_code", label_visibility="collapsed")
    with h_add:
        if st.button("Add", key="add_domain_code", help="Add domain code"):
            val = new_code.strip().upper()
            if val and val not in codes:
                draft["domain_codes"] = sorted(codes + [val])
                st.rerun()
    if not codes:
        st.markdown('<p class="pe-help-text">No domain codes defined.</p>', unsafe_allow_html=True)
        return
    to_delete = None
    with st.container(horizontal=True, key="domain_codes"):
        for idx, code in enumerate(codes):
            if st.button(code, key=f"del_code_{idx}", help=f"Remove {code}"):
                to_delete = idx
    if to_delete is not None:
        draft["domain_codes"] = sorted(c for i, c in enumerate(codes) if i != to_delete)
        st.rerun()


def _render_classification_rules_tab(draft: dict, profiles_dir: Path, selected: str) -> None:
    rules, to_delete, to_move_up = draft.get("classification_rules", []), None, None
    st.markdown('<p class="pe-section-title">Classification Rules</p>', unsafe_allow_html=True)
    for i, rule in enumerate(rules):
        cond, cat = rule.get("conditions", {}), rule.get("category", "sdtm_mapping")
        with st.container(key=f"rule_exp_{i}"), st.expander(f"**{cat}** · {_cond_summary(cond)}"):
            new_cond, (c1, c2) = {}, st.columns(2)
            with c1:
                for field in ("contains", "starts_with", "regex", "subject_is", "domain_in"):
                    val = st.text_input(field, value=cond.get(field) or "", key=f"rule_{i}_{field}")
                    new_cond[field] = val if val.strip() else None
            with c2:
                for field in ("max_length", "min_length"):
                    entered = st.text_input(field, value="" if cond.get(field) is None else str(cond[field]), key=f"rule_{i}_{field}")
                    try:
                        new_cond[field] = int(entered) if entered.strip() else None
                    except ValueError:
                        new_cond[field] = None
                new_cond["multi_line"] = st.checkbox("multi_line", value=bool(cond.get("multi_line")), key=f"rule_{i}_multi_line") or None
                new_cond["fallback"] = st.checkbox("fallback", value=bool(cond.get("fallback")), key=f"rule_{i}_fallback") or None
            new_cat = st.selectbox("Category", _RULE_CATEGORIES, index=_RULE_CATEGORIES.index(cat) if cat in _RULE_CATEGORIES else 0, key=f"rule_{i}_cat")
            rules[i] = {**rule, "category": new_cat, "conditions": new_cond}
            b_save, b_del, b_up, _ = st.columns([1, 1, 1, 3], gap="small")
            with b_save:
                if st.button("Save", key=f"rule_{i}_save", use_container_width=True):
                    draft["classification_rules"] = list(rules)
                    _save_profile(profiles_dir, selected, draft)
            with b_del:
                if st.button("Delete", key=f"rule_{i}_del", use_container_width=True):
                    to_delete = i
            with b_up:
                if i > 0 and st.button("Move up", key=f"rule_{i}_up", use_container_width=True):
                    to_move_up = i
    if to_delete is not None:
        draft["classification_rules"] = [r for j, r in enumerate(rules) if j != to_delete]
        st.rerun()
    elif to_move_up is not None:
        moved = list(rules)
        moved[to_move_up - 1], moved[to_move_up] = moved[to_move_up], moved[to_move_up - 1]
        draft["classification_rules"] = moved
        st.rerun()
    if st.button("Add Rule", key="add_rule_btn", use_container_width=True):
        draft["classification_rules"] = rules + [{"conditions": {"fallback": True}, "category": "sdtm_mapping"}]
        st.rerun()


def _cond_summary(cond: dict) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in cond.items() if v is not None and v is not False) or "(empty)"


def _render_list_row(index: int, content_fn, del_key: str, col_ratio: list | None = None, prefix: str = "row") -> bool:
    with st.container(key=f"list_row_{prefix}_{index}"):
        cols = st.columns(col_ratio or [20, 1], gap="small", vertical_alignment="center")
        with cols[0]:
            content_fn()
        with cols[-1]:
            return st.button("Remove row", key=del_key, help="Remove row")


def _render_visit_rules_tab(draft: dict) -> None:
    rules, orig, to_delete = draft.get("visit_rules", []), list(draft.get("visit_rules", [])), None
    st.markdown('<p class="pe-section-title">Visit Rules</p><p class="pe-help-text">Map regex patterns to visit names</p>', unsafe_allow_html=True)
    for i, rule in enumerate(orig):
        def _row(i=i, rule=rule):
            rules[i]["regex"] = st.text_input(f"Visit pattern {i + 1}", value=rule.get("regex", ""), key=f"vr_regex_{i}", label_visibility="collapsed")
        if _render_list_row(i, _row, del_key=f"del_row_vr_{i}", col_ratio=[20, 1], prefix="vr"):
            to_delete = i
    if to_delete is not None:
        draft["visit_rules"] = [r for i, r in enumerate(orig) if i != to_delete]
        st.rerun()
    draft["visit_rules"] = rules
    if st.button("Add Visit Rule", key="add_visit_rule", use_container_width=True):
        draft["visit_rules"] = rules + [{"regex": ""}]
        st.rerun()


def _render_form_name_tab(draft: dict) -> None:
    cfg = draft.get("form_name_rules", {})
    st.markdown('<p class="pe-section-title">Form Name Rules</p>', unsafe_allow_html=True)
    cfg["strategy"] = st.selectbox("Strategy", ["largest_bold_text"], index=0, key="fnr_strategy")
    cfg["min_font_size"] = st.number_input("Min Font Size", value=float(cfg.get("min_font_size", 12.0)), min_value=1.0, step=0.5, key="fnr_min_font")
    st.divider()
    cfg["top_region_fraction"] = (
        st.number_input("Top Region Fraction", value=float(cfg.get("top_region_fraction") or 0.25), min_value=0.05, max_value=1.0, step=0.05, key="fnr_trf_value",
                        help="Fraction of page height (0.05–1.0). E.g. 0.25 = top quarter of page.")
        if st.checkbox("Restrict to top region of page", value=cfg.get("top_region_fraction") is not None, key="fnr_trf_enabled",
                       help="Only consider text blocks in the top N% of page height when selecting the form name.")
        else None
    )
    st.divider()
    entered = st.text_input("Label Prefix", value=cfg.get("label_prefix") or "", key="fnr_label_prefix", help='If set, scans blocks for "<prefix>: <value>" and returns the value.')
    cfg["label_prefix"] = entered if entered.strip() else None
    st.divider()
    orig, to_delete = list(cfg.get("exclude_patterns", [])), None
    patterns = list(orig)
    st.markdown('<p class="pe-field-label">Exclude Patterns</p>', unsafe_allow_html=True)
    for i, pat in enumerate(orig):
        def _pat(i=i, pat=pat):
            patterns[i] = st.text_input(f"Exclude pattern {i + 1}", value=pat, key=f"fnr_pat_{i}", label_visibility="collapsed")
        if _render_list_row(i, _pat, del_key=f"del_row_fnr_{i}", col_ratio=[6, 1], prefix="fnr"):
            to_delete = i
    cfg["exclude_patterns"] = [p for j, p in enumerate(orig) if j != to_delete] if to_delete is not None else patterns
    if st.button("Add Exclude Pattern", key="add_exclude_pat", use_container_width=True):
        cfg["exclude_patterns"] = patterns + [""]
        draft["form_name_rules"] = cfg
        st.rerun()
        return
    draft["form_name_rules"] = cfg


def _render_matching_tab(draft: dict) -> None:
    cfg = dict(draft.get("matching_config", {}))
    st.markdown('<p class="pe-section-title">Matching Configuration</p>', unsafe_allow_html=True)
    for key, label, default in _MATCH_SLIDERS:
        val = float(st.session_state.get(f"mc_{key}", cfg.get(key, default)))
        st.markdown(f'<div class="pe-slider-label"><span class="pe-field-label">{label}</span><span class="pe-slider-badge">{val:.2f}</span></div>', unsafe_allow_html=True)
        cfg[key] = st.slider(label, 0.0, 1.0, value=val, step=0.01, key=f"mc_{key}", label_visibility="collapsed")
    draft["matching_config"] = cfg


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, round(c * 255))) for c in (r, g, b)))


def _render_rgb_picker(label: str, raw: list, key_prefix: str, disabled: bool) -> list[float]:
    rgb = (list(raw) + [0.0, 0.0, 0.0])[:3]
    st.markdown(f'{label}: <span class="pe-swatch" style="background:{_rgb_to_hex(float(rgb[0]), float(rgb[1]), float(rgb[2]))}"></span>', unsafe_allow_html=True)
    cols = st.columns(3)
    return [cols[i].number_input(ch, 0.0, 1.0, float(rgb[i]), 0.01, key=f"{key_prefix}_{ch.lower()}", disabled=disabled) for i, ch in enumerate("RGB")]


def _render_style_tab(draft: dict) -> None:
    cfg = dict(draft.get("style_defaults", {}))
    st.markdown('<p class="pe-section-title">Style Defaults</p>', unsafe_allow_html=True)
    disabled = cfg["use_source_style"] = st.toggle("Use source annotation style", value=bool(cfg.get("use_source_style", False)), key="style_use_source", help="Replicate source aCRF font, size, color, and weight instead of unified defaults.")
    cfg["font"] = cfg.get("font", "Arial,BoldItalic")
    cfg["font_size"] = st.number_input("Font Size", 4.0, 72.0, float(cfg.get("font_size", 18.0)), 0.5, key="style_font_size", disabled=disabled)
    cfg["domain_label_font_size"] = st.number_input("Domain Label Font Size", 4.0, 72.0, float(cfg.get("domain_label_font_size", 14.0)), 0.5, key="style_domain_label_font_size", disabled=disabled)
    cfg["text_color"] = _render_rgb_picker("Text Color (R, G, B)", cfg.get("text_color", [0.0, 0.0, 0.0]), "style_tc", disabled)
    cfg["border_color"] = _render_rgb_picker("Border Color (R, G, B)", cfg.get("border_color", [0.75, 1.0, 1.0]), "style_bc", disabled)
    draft["style_defaults"] = cfg


def _render_yaml_tab(draft: dict, name: str) -> None:
    yaml_text = yaml.dump(draft, allow_unicode=True, sort_keys=False)
    st.markdown('<p class="pe-section-title">YAML View</p>', unsafe_allow_html=True)
    st.caption(f"{name}.yaml")
    st.code(yaml_text, language="yaml")
    st.download_button("Download YAML", data=yaml_text.encode("utf-8"), file_name=f"{name}.yaml", mime="text/yaml", use_container_width=True, key="yaml_download")


def _render_rule_tester() -> None:
    st.subheader("Rule Tester")
    c1, c2 = st.columns(2)
    content, subject = c1.text_area("Content", key="rt_content", height=80), c2.text_input("Subject (domain)", key="rt_subject")
    if not st.button("TEST", key="rt_test_btn"):
        return
    if (engine := st.session_state.get("rule_engine")) is None:
        st.warning("No profile loaded. Save a profile first.")
        return
    try:
        cat, rule = engine.classify(content, subject)
        st.success(f"**Category:** {cat}")
        st.info(f"**Matched Rule:** {rule}")
    except Exception as exc:
        st.error(f"Error: {exc}")


def _serialize_list_field(field: str, current_raw: dict, values: list, profiles_dir: Path):
    if (parent_name := current_raw.get("meta", {}).get("parent")) is None:
        return copy.deepcopy(values)
    pv = copy.deepcopy(load_profile(profiles_dir / f"{parent_name}.yaml", profiles_dir).model_dump().get(field, []))
    return None if values == pv else {"_append": copy.deepcopy(values[len(pv):])} if values[:len(pv)] == pv else {"_replace": copy.deepcopy(values)}


def _merge_changed_editor_fields(current_raw: dict, validated_dump: dict, original_dump: dict, profiles_dir: Path) -> dict:
    merged = copy.deepcopy(current_raw)
    for field in _EDITOR_LIST_FIELDS:
        if validated_dump.get(field) != original_dump.get(field):
            ser = _serialize_list_field(field, current_raw, validated_dump.get(field), profiles_dir)
            merged.pop(field, None) if ser is None else merged.__setitem__(field, ser)
    for field in _EDITOR_DICT_FIELDS:
        vs, os_ = validated_dump.get(field, {}), original_dump.get(field, {})
        if changed := [k for k, v in vs.items() if v != os_.get(k)]:
            sec = copy.deepcopy(merged[field]) if isinstance(merged.get(field), dict) else {}
            for k in changed:
                sec[k] = copy.deepcopy(vs[k])
            merged[field] = sec
    return merged


def _save_profile(profiles_dir: Path, name: str, draft: dict) -> None:
    try:
        profile = Profile.model_validate(draft)
    except Exception as exc:
        st.error(f"Validation error: {exc}")
        return
    path = profiles_dir / f"{name}.yaml"
    raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
    if isinstance(raw.get("anchor_text_config"), dict):
        raw["anchor_text_config"].pop("exclude_patterns", None)
    vd = profile.model_dump()
    try:
        merged = _merge_changed_editor_fields(raw or copy.deepcopy(vd), vd, st.session_state.get("original_profile_data") or {}, profiles_dir)
        validate_profile_data(merged, profiles_dir)
    except Exception as exc:
        st.error(f"Validation error: {exc}")
        return
    path.write_text(yaml.dump(merged, allow_unicode=True, sort_keys=False), encoding="utf-8")
    profile = load_profile(path, profiles_dir)
    dump = profile.model_dump()
    st.session_state["profile"], st.session_state["rule_engine"] = profile, RuleEngine(profile)
    st.session_state["draft_profile_data"], st.session_state["original_profile_data"] = copy.deepcopy(dump), copy.deepcopy(dump)
    st.success(f"Profile '{name}' saved.")
    st.rerun()
