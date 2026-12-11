"""Architecture and PDF-writing guardrails.

These tests replace prose rules that used to live in CLAUDE.md / ORCHESTRATOR.md.
A failing test here means a project invariant broke, not a flaky behaviour.
"""
import ast
import re
import sys
from pathlib import Path

import fitz
import pytest

from src.models import AnnotationRecord, MatchRecord, StyleInfo
from src.profile_loader import list_profiles, load_profile
from src.writer import write_annotations

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PROFILES = ROOT / "profiles"

# PyMuPDF is AGPL-3.0; adding another PDF library needs explicit approval.
LOCKED_DEPS = {"pymupdf", "pdfplumber", "rapidfuzz", "pandas", "pyyaml",
               "streamlit", "pydantic", "openpyxl"}
# import name -> allowed. numpy comes with pandas; scipy is an optional speed-up in matcher.py.
ALLOWED_THIRD_PARTY = {"fitz", "pdfplumber", "rapidfuzz", "pandas", "numpy", "yaml",
                       "streamlit", "pydantic", "openpyxl", "scipy", "src", "ui"}
# "Helv" is the AcroForm default name PyMuPDF writes for regular text; style aliases (hebo/heit/hebi) break viewers.
BASE14_FONTS = {"Helv", *(f"{fam}{sfx}" for fam in ("Helvetica", "Courier")
                                  for sfx in ("", "-Bold", "-Oblique", "-BoldOblique")),
                "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


# --- Layering ---------------------------------------------------------------

@pytest.mark.parametrize("module", ["rule_engine.py", "profile_models.py", "profile_loader.py", "models.py"])
def test_pure_modules_have_no_pdf_or_ui_imports(module):
    assert not _imports(SRC / module) & {"fitz", "pdfplumber", "streamlit", "ui"}


@pytest.mark.parametrize("path", sorted(SRC.glob("*.py")), ids=lambda p: p.name)
def test_src_never_imports_ui_layer(path):
    assert not _imports(path) & {"streamlit", "ui"}


@pytest.mark.parametrize("path", sorted([*SRC.glob("*.py"), *(ROOT / "ui").glob("*.py"), ROOT / "app.py"]),
                         ids=lambda p: p.name)
def test_only_locked_third_party_imports(path):
    stdlib = set(sys.stdlib_module_names)
    third_party = {m for m in _imports(path) if m not in stdlib}
    assert third_party <= ALLOWED_THIRD_PARTY, f"unapproved dependency: {third_party - ALLOWED_THIRD_PARTY}"
    # rapidfuzz is the only string-similarity engine.
    assert "difflib" not in _imports(path)


def test_declared_dependencies_are_the_locked_set():
    tomllib = pytest.importorskip("tomllib")
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    names = {re.split(r"[<>=!~ ]", d, maxsplit=1)[0].lower() for d in deps}
    assert names == LOCKED_DEPS


def test_src_has_no_edc_specific_names():
    edc = re.compile(r"rave|medidata|veeva|taimi", re.IGNORECASE)
    hits = [f"{p.name}:{i}" for p in SRC.glob("*.py")
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if edc.search(line)]
    assert not hits, "EDC-specific logic belongs in profiles/*.yaml"


@pytest.mark.parametrize("name", list_profiles(PROFILES))
def test_every_shipped_profile_loads(name):
    load_profile(PROFILES / f"{name}.yaml", PROFILES)


@pytest.mark.parametrize("name", list_profiles(PROFILES))
def test_child_profiles_classify_cdisc_annotations_like_parent(name, sample_acrf_path):
    # Ablation finding: agents overriding classification_rules dropped parent rules (7 of 9 runs).
    # A child profile may add patterns but must keep the parent's behaviour on the CDISC sample aCRF.
    import yaml
    from src.rule_engine import RuleEngine
    parent = yaml.safe_load((PROFILES / f"{name}.yaml").read_text(encoding="utf-8"))["meta"].get("parent")
    if not parent:
        pytest.skip("no parent")
    child = RuleEngine(load_profile(PROFILES / f"{name}.yaml", PROFILES))
    base = RuleEngine(load_profile(PROFILES / f"{parent}.yaml", PROFILES))
    doc = fitz.open(str(sample_acrf_path))
    samples = {(a.info["content"], a.info["subject"]) for page in doc for a in page.annots()}
    diff = {c: (base.classify(c, s)[0], child.classify(c, s)[0]) for c, s in samples
            if base.classify(c, s)[0] != child.classify(c, s)[0]}
    assert not diff, f"{name} changes parent classification: {diff}"


# --- writer.py call order (PyMuPDF FreeText rules) ---------------------------

def _writer_tree() -> ast.Module:
    return ast.parse((SRC / "writer.py").read_text(encoding="utf-8"))


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def test_single_annotation_steps_run_in_required_order():
    fn = next(n for n in ast.walk(_writer_tree())
              if isinstance(n, ast.FunctionDef) and n.name == "_write_single_annotation")
    calls = [(n.lineno, _call_name(n)) for n in ast.walk(fn) if isinstance(n, ast.Call)]
    order = ["update", "_patch_ap_border_color", "_apply_font_style", "_strip_cl", "_write_rc_ds"]
    lines = {name: min(ln for ln, c in calls if c == name) for name in order}
    assert sorted(order, key=lines.get) == order
    # /RC + /DS must be written for every annotation, never behind a condition.
    assert any(isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and _call_name(n.value) == "_write_rc_ds"
               for n in fn.body)


def test_writer_never_sets_C_or_IC_keys_directly():
    for node in ast.walk(_writer_tree()):
        if isinstance(node, ast.Call) and _call_name(node) == "xref_set_key" and len(node.args) >= 2:
            key = node.args[1]
            assert not (isinstance(key, ast.Constant) and key.value in {"C", "IC"}), \
                f"line {node.lineno}: set fill via annot.update(fill_color=...), never /C or /IC"


def test_final_save_uses_garbage_collection_and_deflate():
    saves = [n for n in ast.walk(_writer_tree()) if isinstance(n, ast.Call) and _call_name(n) == "save"]
    assert saves
    for call in saves:
        kw = {k.arg: getattr(k.value, "value", None) for k in call.keywords}
        assert kw.get("garbage") == 4 and kw.get("deflate") is True


# --- writer.py output invariants --------------------------------------------

def _annot(i: int, category: str, font: str, text_color=None) -> AnnotationRecord:
    return AnnotationRecord(
        id=f"a{i}", page=1, content=f"DM=Demographics {i}" if category == "domain_label" else f"VAR{i}",
        domain="DM", category=category, matched_rule="t", rect=[0, 0, 100, 20],
        style=StyleInfo(font=font, font_size=10, text_color=text_color or [0, 0, 0],
                        border_color=[1, 0, 0], fill_color=[0.75, 1, 1]),
    )


@pytest.mark.parametrize("use_source_style", [False, True])
def test_every_written_annotation_is_viewer_safe(tmp_path, use_source_style, cdisc_profile):
    target = tmp_path / "t.pdf"
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.save(str(target))
    profile = cdisc_profile.model_copy(update={"style_defaults": cdisc_profile.style_defaults.model_copy(
        update={"use_source_style": use_source_style})})
    annots = [_annot(0, "domain_label", "Arial,Bold"), _annot(1, "cross_reference", "Arial"),
              _annot(2, "sdtm_mapping", "Arial,BoldItalic", [1, 0, 0]), _annot(3, "note", "Times-Italic")]
    matches = [MatchRecord(annotation_id=a.id, field_id=None, match_type="exact", confidence=1.0,
                           target_rect=[50, 50 + 40 * i, 250, 70 + 40 * i], target_page=1, status="approved")
               for i, a in enumerate(annots)]
    out = tmp_path / "o.pdf"
    write_annotations(target, out, matches, annots, profile)

    doc = fitz.open(str(out))
    page = doc[0]
    written = list(page.annots())
    assert len(written) == len(annots)
    for a in written:
        x = a.xref
        da = doc.xref_get_key(x, "DA")[1]
        fonts = set(re.findall(r"/([\w,-]+) [\d.]+ Tf", da))
        assert fonts <= BASE14_FONTS, f"/DA must use Base-14 names, got {fonts}"
        assert doc.xref_get_key(x, "IC")[0] == "null"
        assert doc.xref_get_key(x, "CL")[0] == "null"
        assert doc.xref_get_key(x, "RC")[0] != "null"
        assert doc.xref_get_key(x, "DS")[0] != "null"
        assert a.colors["stroke"] and max(a.colors["stroke"]) > 0, "fill (/C) lost"
