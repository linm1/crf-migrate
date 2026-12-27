"""Regression tests for the findings of the pre-merge review of feat/fast-lean-verified."""
import io
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock

import fitz
import pytest
import yaml

import ui.components as components
import ui.profile_editor as editor
from src.csv_handler import export_annotations_csv, export_matches_csv, import_annotations_csv, import_matches_csv
from src.extractor import _parse_richtext_typography
from src.field_parser import extract_fields
from src.matcher import match_annotations
from src.models import AnnotationRecord, FieldRecord, MatchRecord, StyleInfo
from src.pdf_utils import build_form_clusters_from_toc, get_clean_text_blocks, unrotated_size
from src.profile_loader import _deep_merge, list_profiles, load_profile
from src.profile_models import FormNameConfig, Profile, ProfileMeta, StyleDefaults
from src.rule_engine import RuleEngine
from src.writer import write_annotations

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ROOT / "profiles"


def _profile(**kw) -> Profile:
    return Profile(meta=ProfileMeta(name="t"), domain_codes=["DM"], classification_rules=[], **kw)


def _annot(aid: str, page: int = 1, **kw) -> AnnotationRecord:
    base = dict(id=aid, page=page, content="X", domain="DM", category="sdtm_mapping", matched_rule="r",
                rect=[200.0, 100.0, 300.0, 120.0], anchor_text="Age", form_name="F")
    return AnnotationRecord(**{**base, **kw})


def _field(fid: str, page: int = 1, **kw) -> FieldRecord:
    base = dict(id=fid, page=page, label="Age", form_name="F", rect=[50.0, 100.0, 150.0, 120.0],
                field_type="text_field", page_width=595.0, page_height=842.0)
    return FieldRecord(**{**base, **kw})


# M1 — subprocess, because other tests leave a stubbed streamlit in sys.modules
_BOOT = """
import sys
from pathlib import Path
from streamlit.testing.v1 import AppTest
from src.session import Session
ws = Session(Path(sys.argv[1])).workspace
if sys.argv[2] == "populated":
    (ws / "source_acrf.pdf").write_bytes(b"%PDF-1.4")
Session.latest = staticmethod(lambda base: Session.open(ws))
Session.list_sessions = staticmethod(lambda base: [])
at = AppTest.from_file("app.py", default_timeout=60).run()
assert not at.exception, at.exception
assert (at.session_state["source_pdf_path"] is not None) == (sys.argv[2] == "populated")
assert at.session_state["target_pdf_path"] is None
"""


@pytest.mark.parametrize("state", ["empty", "populated"])
def test_app_boots_with_a_workspace(tmp_path, state):
    done = subprocess.run([sys.executable, "-c", _BOOT, str(tmp_path), state], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr


# M3
# An exact match keeps its own page. A fuzzy one competes against the whole form, as on main.
@pytest.mark.parametrize("anchor, match_type, field_id", [("Age", "exact", "f3"), ("Agex", "fuzzy", "f1")])
def test_page_missing_from_bookmarks_still_matches(anchor, match_type, field_id):
    annots = [_annot("a1", 1, anchor_text="Other"), _annot("a3", 3, anchor_text=anchor)]
    matches = match_annotations(annots, [_field("f1", 1), _field("f3", 3)], _profile(), {}, {},
                                source_form_clusters={"f": [[1]]})
    by_id = {m.annotation_id: m for m in matches}
    assert (by_id["a3"].match_type, by_id["a3"].field_id) == (match_type, field_id)


def test_sibling_annotations_stay_on_their_own_page():
    annots = [_annot("a1", 1, anchor_text="Other"), _annot("a3", 3), _annot("b3", 3)]
    matches = match_annotations(annots, [_field("f1", 1), _field("f3", 3)], _profile(), {}, {},
                                source_form_clusters={"f": [[1]]})
    assert {m.annotation_id: m.field_id for m in matches if m.annotation_id != "a1"} == {"a3": "f3", "b3": "f3"}


# main took the topmost field for siblings and the nearest one for a single annotation
def test_sibling_annotations_take_the_field_nearest_their_anchor():
    anchor = [50.0, 400.0, 150.0, 420.0]
    annots = [_annot(i, anchor_rect=anchor) for i in ("a1", "a2")]
    fields = [_field("top", rect=[50.0, 100.0, 150.0, 120.0]), _field("near", rect=anchor)]
    assert [m.field_id for m in match_annotations(annots, fields, _profile(), {}, {})] == ["near", "near"]


# M4
def test_title_bookmarked_twice_on_a_page_is_one_visit(tmp_path):
    doc = fitz.open()
    for _ in range(3):
        doc.new_page()
    doc.set_toc([[1, "F", 1], [1, "F", 1], [1, "Other", 2], [1, "F", 3]])
    doc.save(str(tmp_path / "toc.pdf"))
    doc.close()
    assert build_form_clusters_from_toc(tmp_path / "toc.pdf")["f"] == [[1], [3]]


# M5
def test_csv_with_excel_bom_updates_existing_records(tmp_path):
    path = tmp_path / "a.csv"
    annots = [_annot("a1")]
    export_annotations_csv(annots, path)
    path.write_text("\ufeff" + path.read_text(encoding="utf-8").replace(",X,", ",EDITED,"), encoding="utf-8")
    updated, flagged = import_annotations_csv(path, annots)
    assert [r.content for r in updated] == ["EDITED"] and [r.id for r in updated] == ["a1"] and flagged == []

    match = MatchRecord(annotation_id="a1", field_id=None, match_type="unmatched", confidence=0.0,
                        target_rect=[0, 0, 1, 1], status="re-pairing")
    export_matches_csv([match], path)
    path.write_text("\ufeff" + path.read_text(encoding="utf-8").replace("re-pairing", "approved"), encoding="utf-8")
    assert import_matches_csv(path, [match])[0][0].status == "approved"


def test_csv_without_id_column_is_rejected(tmp_path):
    path = tmp_path / "a.csv"
    for text in ("", "content,domain\nX,DM\n"):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match="missing the 'id' column"):
            import_annotations_csv(path, [_annot("a1")])
    export_annotations_csv([], path)
    assert import_annotations_csv(path, [_annot("a1")])[1] == ["a1"]


@pytest.mark.parametrize("old, new", [
    (",1.0,", ",NaN,"), (",1.0,", ",inf,"), ('"[0.0, 0.0, 1.0, 1.0]"', '"[0.0, 0.0, NaN, 1.0]"'),
])
def test_csv_with_non_finite_numbers_is_rejected(tmp_path, old, new):
    path = tmp_path / "m.csv"
    match = MatchRecord(annotation_id="a1", field_id=None, match_type="exact", confidence=1.0,
                        target_rect=[0, 0, 1, 1], status="approved")
    export_matches_csv([match], path)
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError):
        import_matches_csv(path, [match])


# M6
def test_form_widget_text_is_kept_in_clean_blocks():
    doc = fitz.open()
    page = doc.new_page()
    widget = fitz.Widget()
    widget.field_type, widget.field_name, widget.field_value = fitz.PDF_WIDGET_TYPE_TEXT, "age", "WidgetAge"
    widget.rect = fitz.Rect(50, 100, 200, 120)
    page.add_widget(widget)
    page.add_freetext_annot(fitz.Rect(300, 100, 400, 120), "SDTMNOTE").update()
    text = " ".join(b["text"] for b in get_clean_text_blocks(page))
    assert "WidgetAge" in text and "SDTMNOTE" not in text
    doc.close()


# M7
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_rotated_page_fields_stay_inside_their_recorded_page(tmp_path, rotation):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 700), "Age: __________", fontsize=10)
    page.set_rotation(rotation)
    assert unrotated_size(page) == (595.0, 842.0)
    doc.save(str(tmp_path / "t.pdf"))
    doc.close()
    profile = load_profile(PROFILES / "cdisc_standard.yaml", PROFILES)
    fields = extract_fields(tmp_path / "t.pdf", profile, RuleEngine(profile))
    assert fields
    for f in fields:
        assert 0 <= f.rect[1] < f.rect[3] <= f.page_height and 0 <= f.rect[0] < f.rect[2] <= f.page_width


def _fake_st(**state) -> MagicMock:
    """Streamlit stand-in whose widgets return exactly the value they were given."""
    st = MagicMock()
    st.session_state = dict(state)
    st.button.return_value = False
    st.form_submit_button.return_value = False
    st.text_input.side_effect = lambda label, *a, value="", **k: value
    st.checkbox.side_effect = lambda label, *a, value=False, **k: value
    st.toggle.side_effect = lambda label, *a, value=False, **k: value
    st.selectbox.side_effect = lambda label, options, index=0, **k: options[index]
    st.number_input.side_effect = lambda label, *a, value=None, **k: a[2] if value is None else value
    st.slider.side_effect = lambda label, *a, value=None, **k: value
    st.columns.side_effect = lambda spec, **k: [st] * (spec if isinstance(spec, int) else len(spec))
    return st


# M8
def test_uploaded_csv_is_imported_once(monkeypatch, tmp_path):
    upload = MagicMock()
    upload.read.return_value = b"x"
    st = _fake_st()
    # Like Streamlit: the file belongs to the widget key, and a new key starts empty.
    st.file_uploader.side_effect = lambda *a, key, **k: upload if key.endswith("_0") else None
    monkeypatch.setattr(components, "st", st)
    commits: list = []
    session = MagicMock(workspace=tmp_path)
    for _ in range(2):
        components.render_csv_topbar("T", "p3", [_annot("a1")], session, export_annotations_csv,
                                     lambda p, recs: (recs, []), "m.csv", commits.append, [4], confirm_delete=False)
    assert len(commits) == 1


def test_unreadable_csv_shows_an_error(monkeypatch, tmp_path):
    upload = MagicMock()
    upload.read.return_value = b"nope\n1\n"
    st = _fake_st()
    st.file_uploader.return_value = upload
    monkeypatch.setattr(components, "st", st)
    commits: list = []
    components.render_csv_topbar("T", "p1", [_annot("a1")], MagicMock(workspace=tmp_path), export_annotations_csv,
                                 import_annotations_csv, "a.csv", commits.append, [3])
    assert commits == [] and "missing the 'id' column" in st.error.call_args.args[0]


# M9
def test_paginator_clamps_a_stale_page(monkeypatch):
    st = _fake_st(_pgnav_x=5)
    monkeypatch.setattr(components, "st", st)
    assert components.render_page_navigator_windowed(2, key="x") == 2


# M10
def _render_all_tabs(draft: dict, tmp_path: Path) -> None:
    editor._render_domain_codes_tab(draft)
    editor._render_classification_rules_tab(draft, tmp_path, "t")
    editor._render_visit_rules_tab(draft)
    editor._render_form_name_tab(draft)
    editor._render_matching_tab(draft)
    editor._render_style_tab(draft)


_HARD_PROFILE = dict(
    meta={"name": "t"}, domain_codes=["DM"],
    classification_rules=[{"conditions": {"multi_line": False, "fallback": False}, "category": "my_category"}],
    form_name_rules={"strategy": "top_left_block", "label_prefix": "Form:", "top_region_fraction": 0.2},
    visit_rules=[{"regex": "Visit (\\d)", "value": "V{1}"}],
)
_BLANKS_PROFILE = dict(
    meta={"name": "t"}, domain_codes=["DM"], form_name_rules={"label_prefix": ""},
    classification_rules=[{"conditions": {"subject_is": "", "contains": "  "}, "category": "_exclude"}],
)


@pytest.mark.parametrize("name", [_HARD_PROFILE, _BLANKS_PROFILE, *list_profiles(PROFILES)])
def test_opening_the_editor_does_not_change_the_profile(monkeypatch, tmp_path, name):
    profile = Profile.model_validate(name) if isinstance(name, dict) else load_profile(PROFILES / f"{name}.yaml", PROFILES)
    draft = profile.model_dump()
    monkeypatch.setattr(editor, "st", _fake_st())
    _render_all_tabs(draft, tmp_path)
    assert draft == profile.model_dump()


# Real Streamlit: only it keeps widget state between runs. Subprocess for the same reason as the boot test.
_SAVE_TWICE = """
import sys
from pathlib import Path
import yaml
from streamlit.testing.v1 import AppTest
profiles = Path(sys.argv[1])
(profiles / "p.yaml").write_text(yaml.dump({"meta": {"name": "p"}, "domain_codes": [], "classification_rules": [],
    "form_name_rules": {"exclude_patterns": ["A", "B", "C"]}}), encoding="utf-8")
at = AppTest.from_string(
    "from pathlib import Path\\nfrom ui.profile_editor import render_profile_editor\\n"
    f"render_profile_editor(Path({str(profiles)!r}))", default_timeout=60).run()
next(t for t in at.text_input if t.label == "Exclude pattern 1").set_value("").run()
for _ in range(2):
    at.button(key="pe_save_top").click().run()
    assert not at.exception, at.exception
saved = yaml.safe_load((profiles / "p.yaml").read_text(encoding="utf-8"))
assert saved["form_name_rules"]["exclude_patterns"] == ["B", "C"], saved
"""


def test_saving_twice_keeps_the_remaining_exclude_patterns(tmp_path):
    done = subprocess.run([sys.executable, "-c", _SAVE_TWICE, str(tmp_path)], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("section, value", [
    ("style_defaults", {"font_size": 3.5}), ("style_defaults", {"domain_label_font_size": 80}),
    ("style_defaults", {"text_color": [0, 0, 255]}), ("matching_config", {"exact_threshold": 1.5}),
    ("form_name_rules", {"min_font_size": 0}), ("form_name_rules", {"top_region_fraction": 0}),
])
def test_values_the_editor_cannot_show_are_rejected(section, value):
    with pytest.raises(ValueError, match=next(iter(value))):
        Profile.model_validate({"meta": {"name": "t"}, "domain_codes": [], "classification_rules": [], section: value})


# M11
def _upload(name: str, data: dict) -> io.BytesIO:
    buf = io.BytesIO(yaml.dump(data).encode("utf-8"))
    buf.name = name
    return buf


@pytest.mark.parametrize("bad", [
    {"meta": {"name": "../escape"}, "domain_codes": [], "classification_rules": []},
    {"meta": {"name": "x"}, "domain_codes": [], "classification_rules": [], "form_name_rules": {"exclude_patterns": ["("]}},
    {"meta": {"name": "x", "parent": "../secret"}},
    {"meta": {"name": "keep"}, "domain_codes": [], "classification_rules": []},
])
def test_rejected_import_writes_and_activates_nothing(monkeypatch, tmp_path, bad):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "keep.yaml").write_text("original", encoding="utf-8")
    st = _fake_st(profile_name="keep")
    monkeypatch.setattr(editor, "st", st)
    assert editor._import_yaml(profiles, _upload("u.yaml", bad)) is False
    assert sorted(p.name for p in tmp_path.rglob("*.yaml")) == ["keep.yaml"]
    assert (profiles / "keep.yaml").read_text(encoding="utf-8") == "original"
    assert st.session_state == {"profile_name": "keep"}


def test_import_and_duplicate_activate_the_new_rule_engine(monkeypatch, tmp_path):
    st = _fake_st(rule_engine="stale")
    monkeypatch.setattr(editor, "st", st)
    good = {"meta": {"name": "new"}, "domain_codes": ["DM"], "classification_rules": []}
    assert editor._import_yaml(tmp_path, _upload("u.yaml", good))
    assert st.session_state["profile_name"] == "new" and isinstance(st.session_state["rule_engine"], RuleEngine)
    st.session_state["rule_engine"] = "stale"
    assert editor._duplicate_profile(tmp_path, "new")
    assert st.session_state["profile_name"] == "new_copy" and isinstance(st.session_state["rule_engine"], RuleEngine)


def test_blank_exclude_pattern_is_not_saved():
    assert FormNameConfig(exclude_patterns=["", " ", "Draft"]).exclude_patterns == ["Draft"]


@pytest.mark.parametrize("directive", [{"_append": "DM"}, {"_append": [], "_replace": []}, {"_apend": []}])
def test_malformed_list_directive_is_rejected(directive):
    with pytest.raises(ValueError, match="_append or _replace"):
        _deep_merge({"domain_codes": ["AE"]}, {"domain_codes": directive})


# M12
def test_row_widgets_are_keyed_by_record_and_import_revision(monkeypatch):
    st = _fake_st()
    monkeypatch.setattr(components, "st", st)

    def label_keys() -> list[str]:
        st.text_input.reset_mock()
        components.render_field_editor_list([_field("rec-7")], 1, "p2", MagicMock(), MagicMock())
        return [c.kwargs["key"] for c in st.text_input.call_args_list if c.args[0] == "Label"]

    before = label_keys()
    st.session_state["_p2_csv_rev"] = 1
    assert "rec-7" in before[0] and before != label_keys()


def test_profile_widget_keys_change_when_the_draft_is_reloaded(monkeypatch, tmp_path):
    monkeypatch.setattr(editor, "st", _fake_st())
    editor._reset_draft(tmp_path, "missing")
    first = editor._wk("fnr_pat_0")
    editor._reset_draft(tmp_path, "missing")
    assert first != editor._wk("fnr_pat_0")


# M13
@pytest.mark.parametrize("font", ["Font'A", 'Font"B', "A&B", "Semi;Colon"])
def test_awkward_font_names_keep_rich_text_well_formed(tmp_path, font):
    doc = fitz.open()
    doc.new_page()
    doc.save(str(tmp_path / "t.pdf"))
    doc.close()
    content = "O'Brien \"q\" & <x>"
    annot = _annot("a1", content=content, style=StyleInfo(font=font, font_size=10))
    match = MatchRecord(annotation_id="a1", field_id=None, match_type="exact", confidence=1.0,
                        target_rect=[50, 50, 250, 90], target_page=1, status="approved")
    write_annotations(tmp_path / "t.pdf", tmp_path / "o.pdf", [match], [annot],
                      _profile(style_defaults=StyleDefaults(use_source_style=True)))
    out = fitz.open(str(tmp_path / "o.pdf"))
    xref = next(out[0].annots()).xref
    rich = out.xref_get_key(xref, "RC")[1]
    body = ET.fromstring(rich.split("?>", 1)[1].strip())
    assert "".join(body.itertext()) == content
    assert _parse_richtext_typography(rich)[0] == font.translate(str.maketrans("", "", "'\";&<>"))
    out.close()
