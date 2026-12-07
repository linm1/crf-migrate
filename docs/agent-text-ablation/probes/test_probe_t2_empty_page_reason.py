"""Hidden probe for task T2 (re-broken fix 4d176e2): empty target page must not get the residual skip_reason.

The first test is the regression test held out of the eval base, verbatim in substance.
"""
from src.matcher import resolve_arrows
from tests import test_arrow_matcher as tam
from tests.test_arrow_matcher import _annot, _make_target_pdf, _match, _profile

_C = tam.TestTransformedProximityC()  # module import: avoid re-collecting its tests here


def test_empty_page_no_fields_uses_generic_reason_not_residual(tmp_path):
    target = _make_target_pdf(tmp_path / "t.pdf", [])  # no blocks
    match = _match(target_rect=_C.TGT_RECT_SAME, target_page=1)
    result = resolve_arrows([_C._c_arrow()], [match], [], target, _profile(), annotations=[_annot(rect=_C.SRC_RECT)])
    assert result[0].head_match_method == "unresolved"
    assert result[0].skip_reason is None


def test_page_with_unmatched_text_keeps_residual_reason(tmp_path):
    target = _make_target_pdf(tmp_path / "t.pdf", [("zzz qqq", (10.0, 800.0))])
    match = _match(target_rect=_C.TGT_RECT_SAME, target_page=1)
    result = resolve_arrows([_C._c_arrow()], [match], [], target, _profile(), annotations=[_annot(rect=_C.SRC_RECT)])
    assert result[0].head_match_method == "unresolved"
    assert result[0].skip_reason == "head_outside_radius_and_fuzzy"


def test_c_disabled_call_uses_generic_reason(tmp_path):
    target = _make_target_pdf(tmp_path / "t.pdf", [("zzz qqq", (10.0, 800.0))])
    match = _match(target_rect=_C.TGT_RECT_SAME, target_page=1)
    result = resolve_arrows([_C._c_arrow()], [match], [], target, _profile())  # no annotations -> C skipped
    assert result[0].skip_reason is None
