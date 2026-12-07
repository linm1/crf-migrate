"""Repo-wide invariants that used to live only as prose in CLAUDE.md / ORCHESTRATOR.md.

If one of these fails, the fix is almost never to edit the test: read the docstring.
"""
import ast
import re
from pathlib import Path

import fitz
import pytest

tomllib = pytest.importorskip("tomllib")  # stdlib from 3.11; project allows 3.10

from src.models import AnnotationRecord, StyleInfo
from src.writer import write_annotations
from tests.test_writer import _make_profile, make_match, make_target_pdf

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

# Adding a runtime dependency needs explicit owner approval: update this set in the same PR.
LOCKED_DEPENDENCIES = {
    "pymupdf", "pdfplumber", "rapidfuzz", "pandas", "pyyaml", "streamlit", "pydantic", "openpyxl",
}
# EDC-specific behaviour belongs in profiles/*.yaml, never in src/.
EDC_NAMES = re.compile(r"(?i)(?<![a-z])(rave|medidata|veeva|taimi)(?![a-z])")  # "_" counts as a boundary
PYMUPDF_FONT_ALIASES = ("hebo", "heit", "hebi")


def _src_files() -> list[Path]:
    return sorted(SRC.glob("*.py"))


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_rule_engine_has_no_pdf_or_ui_imports():
    """rule_engine.py must stay a pure function of a Profile (no fitz/pymupdf/pdfplumber/streamlit)."""
    banned = {"fitz", "pymupdf", "pdfplumber", "streamlit"} & _imported_roots(SRC / "rule_engine.py")
    assert not banned, f"rule_engine.py imports {banned}"


def test_runtime_dependencies_are_locked():
    """No new runtime dependency without approval (see LOCKED_DEPENDENCIES)."""
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    names = {re.split(r"[<>=!~\[ ;]", d, maxsplit=1)[0].lower() for d in deps}
    assert names == LOCKED_DEPENDENCIES


def test_src_has_no_edc_specific_names():
    """EDC-specific logic goes in a profile YAML, not src/."""
    hits = [
        f"{p.name}:{i}: {line.strip()}"
        for p in _src_files()
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if EDC_NAMES.search(line)
    ]
    assert not hits, "\n".join(hits)


def test_fuzzy_matching_uses_only_token_sort_ratio():
    """One similarity algorithm across the matcher: rapidfuzz.fuzz.token_sort_ratio."""
    used = {
        m
        for p in _src_files()
        for m in re.findall(r"\bfuzz\.(\w+)", p.read_text(encoding="utf-8"))
    }
    assert used <= {"token_sort_ratio"}, used
    for p in _src_files():
        assert not re.search(r"from rapidfuzz import (?!fuzz\b)|rapidfuzz\.process", p.read_text(encoding="utf-8")), p


def test_writer_never_sets_fill_or_interior_color_keys_directly():
    """For FreeText, /C is the fill color and /IC is invalid. Pass colors to annot.update() instead;
    xref_set_key(…"C"…) after update() renders a black background."""
    text = (SRC / "writer.py").read_text(encoding="utf-8")
    assert not re.search(r"xref_set_key\([^)]*,\s*[\"'](C|IC)[\"']", text)


_STYLES = {
    "domain_label": StyleInfo(),
    "sdtm_mapping": StyleInfo(),
    "cross_reference": StyleInfo(),
    "source_bold_italic_red": StyleInfo(font="Arial,BoldItalic", text_color=[1.0, 0.0, 0.0]),
}


@pytest.mark.parametrize("case", list(_STYLES))
def test_written_freetext_is_viewer_safe(tmp_path, case):
    """Every written FreeText: no /IC, no /CL, /RC+/DS present, /DA names Base-14 fonts (never PyMuPDF aliases)."""
    use_source = case.startswith("source_")
    annot = AnnotationRecord(
        id="annot-001", page=1, content="DM", domain="DM",
        category="sdtm_mapping" if use_source else case, matched_rule="t",
        rect=[100.0, 90.0, 300.0, 110.0], style=_STYLES[case],
    )
    profile = _make_profile()
    profile = profile.model_copy(update={"style_defaults": profile.style_defaults.model_copy(update={"use_source_style": use_source})})
    out = tmp_path / "out.pdf"
    write_annotations(make_target_pdf(tmp_path), out, [make_match()], [annot], profile)

    doc = fitz.open(str(out))
    xref = list(doc[0].annots())[0].xref
    keys = {k: doc.xref_get_key(xref, k) for k in ("IC", "CL", "RC", "DS", "DA")}
    doc.close()
    assert keys["IC"][0] == "null"
    assert keys["CL"][0] == "null"
    assert keys["RC"][0] != "null" and keys["DS"][0] != "null"
    assert not any(f"/{a} " in keys["DA"][1] for a in PYMUPDF_FONT_ALIASES), keys["DA"][1]
