# tests/test_ui_previews.py
"""Tests for the boxed page preview (phase 3) and the QC summary (phase 4)."""
import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import fitz

from ui.components import render_page_with_box

FIXTURE = Path(__file__).parent / "fixtures" / "sample_acrf.pdf"


def test_render_page_with_box_returns_png_and_leaves_pdf_untouched():
    before = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    png = render_page_with_box(FIXTURE, 1, [100.0, 100.0, 200.0, 150.0], width_px=200)
    assert png is not None and png.startswith(b"\x89PNG")
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == before


def test_render_page_with_box_out_of_range_page_returns_none():
    assert render_page_with_box(FIXTURE, 0, [0, 0, 1, 1]) is None
    assert render_page_with_box(FIXTURE, 999, [0, 0, 1, 1]) is None


def _red_pixels(png: bytes) -> int:
    pix = fitz.Pixmap(png)
    data = pix.samples
    n = pix.n
    return sum(
        1 for i in range(0, len(data), n)
        if data[i] > 180 and data[i + 1] < 80 and data[i + 2] < 80
    )


def test_render_page_with_box_draws_the_box_only_for_a_real_rect():
    boxed = render_page_with_box(FIXTURE, 1, [100.0, 300.0, 300.0, 400.0], width_px=1200)
    empty = render_page_with_box(FIXTURE, 1, [0, 0, 0, 0], width_px=1200)
    assert _red_pixels(boxed) > 100
    assert _red_pixels(empty) == 0


def test_render_page_with_box_damaged_pdf_returns_none(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    assert render_page_with_box(bad, 1, [0, 0, 1, 1]) is None
    assert render_page_with_box(tmp_path / "missing.pdf", 1, [0, 0, 1, 1]) is None


def _fake_st(n_cols=5):
    st = MagicMock()
    st.columns.return_value = [MagicMock() for _ in range(n_cols)]
    return st


def test_qc_summary_shows_counts_and_download(monkeypatch):
    import ui.phase4_review as p4

    st = _fake_st()
    monkeypatch.setattr(p4, "st", st)
    report = {
        "written": 3,
        "skipped": 2,
        "unmatched_annotation_ids": ["a1"],
        "re_pairing_annotation_ids": ["a2", "a3"],
        "placement_adjusted_ids": [],
    }
    p4._render_qc_summary(report)

    shown = [c.metric.call_args.args for c in st.columns.return_value]
    assert shown == [
        ("Written", 3),
        ("Skipped", 2),
        ("Unmatched", 1),
        ("Still re-pairing", 2),
        ("Placement adjusted", 0),
    ]
    kwargs = st.download_button.call_args.kwargs
    assert json.loads(kwargs["data"]) == report
    assert kwargs["file_name"] == "qc_report.json"


def test_qc_summary_renders_nothing_without_report(monkeypatch):
    import ui.phase4_review as p4

    st = _fake_st()
    monkeypatch.setattr(p4, "st", st)
    p4._render_qc_summary(None)
    st.columns.assert_not_called()
    st.download_button.assert_not_called()


def test_render_page_with_box_zoom_crops_to_a_band_that_keeps_the_box():
    rect = [100.0, 300.0, 300.0, 340.0]
    full = render_page_with_box(FIXTURE, 1, rect, width_px=600)
    band = render_page_with_box(FIXTURE, 1, rect, width_px=600, zoom_to_box=True)
    assert fitz.Pixmap(band).height < fitz.Pixmap(full).height
    assert _red_pixels(band) > 100


def test_render_page_with_box_zoom_without_a_box_shows_the_full_page():
    full = render_page_with_box(FIXTURE, 1, [0, 0, 0, 0])
    assert render_page_with_box(FIXTURE, 1, [0, 0, 0, 0], zoom_to_box=True) == full
    off_page = [9000, 9000, 9100, 9100]
    assert render_page_with_box(FIXTURE, 1, off_page, zoom_to_box=True) == render_page_with_box(FIXTURE, 1, off_page)


def test_render_page_with_box_zoom_follows_the_box_on_a_rotated_page(tmp_path):
    doc = fitz.open(FIXTURE)
    doc[0].set_rotation(90)
    rotated = tmp_path / "rotated.pdf"
    doc.save(rotated)
    doc.close()
    rect = [100.0, 700.0, 300.0, 740.0]
    full = render_page_with_box(rotated, 1, rect, width_px=600)
    band = render_page_with_box(rotated, 1, rect, width_px=600, zoom_to_box=True)
    assert fitz.Pixmap(band).height < fitz.Pixmap(full).height
    assert _red_pixels(band) > 100
