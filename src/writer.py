"""Phase 4: Write approved SDTM annotations to the target blank CRF PDF.

Turns matches into output_acrf.pdf plus a qc_report dict summarising what was
written, skipped, and left unmatched.
"""
import re
from pathlib import Path

import fitz  # PyMuPDF

from src.arrow_geometry import (
    clamp_to_page,
    edge_midpoint_from_direction,
    hybrid_endpoint_placement,
    is_valid_rect,
)
from src.models import AnnotationRecord, ArrowMatch, ArrowRecord, MatchRecord
from src.profile_models import Profile

_FALLBACK_FILL: tuple[float, float, float] = (0.75, 1.0, 1.0)  # cyan
_AP_BORDER_RG_RE = re.compile(rb"[\d.][\d. ]* RG\b")
_HELV_TOKEN_RE = re.compile(rb"/Helv\b")

# ---------------------------------------------------------------------------
# Font name normalisation — map arbitrary source font names to Base-14
# ---------------------------------------------------------------------------

# Font family detection patterns
_FAMILY_TIMES = re.compile(r"(?i)(times|tiro|tiit|tibo|tibi)")
_FAMILY_COURIER = re.compile(r"(?i)(courier|cour|coit|cobo|cobi)")
# Anything else (Arial, Helvetica, unknown) → Helvetica family

# Base-14 lookup: (family, bold, italic) → (pymupdf_alias, pdf_standard_name)
_BASE14_MAP: dict[tuple[str, bool, bool], tuple[str, str]] = {
    ("helvetica", False, False): ("helv", "Helvetica"),
    ("helvetica", False, True):  ("heit", "Helvetica-Oblique"),
    ("helvetica", True, False):  ("hebo", "Helvetica-Bold"),
    ("helvetica", True, True):   ("hebi", "Helvetica-BoldOblique"),
    ("times", False, False):     ("tiro", "Times-Roman"),
    ("times", False, True):      ("tiit", "Times-Italic"),
    ("times", True, False):      ("tibo", "Times-Bold"),
    ("times", True, True):       ("tibi", "Times-BoldItalic"),
    ("courier", False, False):   ("cour", "Courier"),
    ("courier", False, True):    ("coit", "Courier-Oblique"),
    ("courier", True, False):    ("cobo", "Courier-Bold"),
    ("courier", True, True):     ("cobi", "Courier-BoldOblique"),
}

_BOLD_RE = re.compile(r"(?i)(bold|hebo|hebi|cobo|cobi|tibo|tibi)")
_ITALIC_RE = re.compile(r"(?i)(italic|oblique|heit|hebi|coit|cobi|tiit|tibi)")

# Trailing bold/italic/oblique style token, for the *display* family name used
# only in /RC and /DS (e.g. "Arial,BoldItalic" -> "Arial"). Never affects the
# Base-14 family bucket below.
_STYLE_SUFFIX_RE = re.compile(r"(?i)[,\-\s]+(bold\s*italic|bold\s*oblique|italic|oblique|bold)\s*$")


def _detect_family(raw: str) -> str:
    """Bucket an arbitrary font name into a Base-14 family: times/courier/helvetica."""
    if _FAMILY_TIMES.search(raw):
        return "times"
    if _FAMILY_COURIER.search(raw):
        return "courier"
    return "helvetica"


def _display_family(raw: str) -> str:
    """Strip a trailing style token for /RC and /DS, e.g. "Arial,BoldItalic" -> "Arial"."""
    cleaned = _STYLE_SUFFIX_RE.sub("", raw).strip()
    return cleaned or raw


def _normalise_font_name(raw: str) -> tuple[str, str, bool, bool]:
    """Map an arbitrary font name to (pymupdf_alias, pdf_standard_name, is_bold, is_italic).

    Detects bold/italic from the name, determines the font family,
    and returns the closest Base-14 equivalent.
    """
    is_bold = bool(_BOLD_RE.search(raw))
    is_italic = bool(_ITALIC_RE.search(raw))
    family = _detect_family(raw)
    alias, pdf_name = _BASE14_MAP[(family, is_bold, is_italic)]
    return alias, pdf_name, is_bold, is_italic


def _clamp_rgb(color: list[float] | tuple[float, ...], fallback: tuple[float, float, float]) -> tuple[float, float, float]:
    """Return a 3-tuple of floats clamped to [0.0, 1.0], or fallback if < 3 channels."""
    if not color or len(color) < 3:
        return fallback
    return (
        max(0.0, min(1.0, float(color[0]))),
        max(0.0, min(1.0, float(color[1]))),
        max(0.0, min(1.0, float(color[2]))),
    )


def _resolve_text_style(
    annot: AnnotationRecord,
    profile: Profile,
) -> tuple[str, str, float, tuple[float, float, float], bool, bool, str]:
    """Return (pymupdf_alias, pdf_standard_name, fontsize, text_color, is_bold,
    is_italic, display_family).

    display_family is the pre-normalisation family (e.g. "Arial"), used only for
    /RC + /DS (Kofax's resize regeneration reads font there); rendering (AP/DA)
    uses the Base-14 pdf_standard_name.

    use_source_style=True takes weight/style/size/color from the source StyleInfo.
    False (default) applies category rules with the profile font family.
    """
    sd = profile.style_defaults

    if sd.use_source_style:
        alias, pdf_name, is_bold, is_italic = _normalise_font_name(annot.style.font)
        fontsize = annot.style.font_size
        tc = annot.style.text_color
        text_color = _clamp_rgb(tc, (0.0, 0.0, 0.0))
        return alias, pdf_name, fontsize, text_color, is_bold, is_italic, _display_family(annot.style.font)

    display_family = _display_family(sd.font)
    family_bucket = _detect_family(sd.font)

    if annot.category == "domain_label":
        alias, pdf_name = _BASE14_MAP[(family_bucket, True, False)]
        return alias, pdf_name, sd.domain_label_font_size, (0.0, 0.0, 0.0), True, False, display_family
    if annot.category == "cross_reference":
        alias, pdf_name = _BASE14_MAP[(family_bucket, False, False)]
        return alias, pdf_name, sd.font_size, (0.0, 1.0, 1.0), False, False, display_family
    alias, pdf_name = _BASE14_MAP[(family_bucket, False, False)]
    return alias, pdf_name, sd.font_size, (0.0, 0.0, 0.0), False, False, display_family


_is_valid_rect = is_valid_rect


def _fmt_pdf_float(v: float) -> str:
    """Format a PDF number, trailing zeros stripped (PyMuPDF style)."""
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return s if s else "0"


def write_annotations(
    target_pdf_path: Path,
    output_pdf_path: Path,
    matches: list[MatchRecord],
    annotations: list[AnnotationRecord],
    profile: Profile,
    arrows: list[ArrowRecord] | None = None,
    arrow_matches: list[ArrowMatch] | None = None,
) -> dict:
    """Write approved annotations to target PDF. Returns qc_report dict.

    arrows / arrow_matches are optional; resolved connectors are written after
    the FreeText loop and before the /CL integrity check and save.
    """
    annot_by_id: dict[str, AnnotationRecord] = {a.id: a for a in annotations}

    doc = fitz.open(str(target_pdf_path))

    written_ids: list[str] = []
    skipped_ids: list[str] = []
    invalid_rect_ids: list[str] = []
    placed_rects: dict[str, list[float]] = {}
    page_cache: dict[int, fitz.Page] = {}  # every page written to, keyed by 0-based index
    font_cache: dict[tuple[int, str], int] = {}

    for match in matches:
        if match.status == "approved":
            annot = annot_by_id.get(match.annotation_id)
            if annot is None:
                skipped_ids.append(match.annotation_id)
                continue
            page_index = match.target_page - 1
            if match.target_page <= 0 or page_index >= doc.page_count:
                skipped_ids.append(match.annotation_id)
                continue
            if not _is_valid_rect(match.target_rect):
                skipped_ids.append(match.annotation_id)
                invalid_rect_ids.append(match.annotation_id)
                continue
            page = _cached_page(doc, page_index, page_cache)
            _write_single_annotation(page, match.target_rect, annot, profile, doc, font_cache)
            written_ids.append(match.annotation_id)
            placed_rects[match.annotation_id] = match.target_rect
        else:
            skipped_ids.append(match.annotation_id)

    arrow_report = _write_arrows(
        doc, arrows or [], arrow_matches or [], annot_by_id, placed_rects, profile, page_cache
    )

    # Only pages this call wrote to; untouched pages keep whatever the target had.
    for page_index in sorted(page_cache):
        for annot in page_cache[page_index].annots():
            if doc.xref_get_key(annot.xref, "CL")[0] != "null":
                raise RuntimeError(f"annotation xref {annot.xref} still has /CL after stripping")

    doc.save(str(output_pdf_path), garbage=4, deflate=True)
    doc.close()

    report = build_qc_report(matches, written_ids, skipped_ids, invalid_rect_ids)
    report.update(arrow_report)
    return report


def _cached_page(
    doc: fitz.Document, page_index: int, page_cache: dict[int, fitz.Page]
) -> fitz.Page:
    """Return doc[page_index], loading each page at most once."""
    page = page_cache.get(page_index)
    if page is None:
        page = page_cache[page_index] = doc[page_index]
    return page


def build_qc_report(
    matches: list[MatchRecord],
    written_ids: list[str],
    skipped_ids: list[str],
    invalid_rect_ids: list[str] | None = None,
) -> dict:
    """Construct the qc_report dict from match results."""
    counts_by_type: dict[str, int] = {}
    for m in matches:
        counts_by_type[m.match_type] = counts_by_type.get(m.match_type, 0) + 1

    return {
        "total_matches": len(matches),
        "written": len(written_ids),
        "skipped": len(skipped_ids),
        "invalid_rect_ids": list(invalid_rect_ids or []),
        "counts_by_match_type": counts_by_type,
        "unmatched_annotation_ids": [
            m.annotation_id for m in matches if m.match_type == "unmatched"
        ],
        "re_pairing_annotation_ids": [
            m.annotation_id for m in matches if m.status == "re-pairing"
        ],
        "placement_adjusted_ids": [
            m.annotation_id for m in matches if m.placement_adjusted
        ],
    }


def _apply_font_style(
    doc: fitz.Document,
    page: fitz.Page,
    annot: fitz.Annot,
    fontsize: float,
    pdf_font_name: str,
    text_color: tuple[float, float, float] = (0.0, 0.0, 0.0),
    font_cache: dict[tuple[int, str], int] | None = None,
) -> None:
    """Patch a FreeText annotation to use a specific Base-14 font variant.

    4-step pattern (documented in CLAUDE.md):
    1. Register font by standard PDF Base-14 name on the page.
    2. Rewrite /DA to reference the standard name.
    3. Patch AP stream content: /Helv → /FontName.
    4. Register font in the AP stream's own /Resources/Font dict.

    Must be called AFTER a.update() — update() overwrites /DA.
    """
    cache_key = (page.number, pdf_font_name)
    font_xref = font_cache.get(cache_key) if font_cache is not None else None
    if font_xref is None:
        font_xref = page.insert_font(fontname=pdf_font_name)
        if not isinstance(font_xref, int) or font_xref <= 0:
            font_xref = next(f[0] for f in page.get_fonts() if f[4] == pdf_font_name)
        if font_cache is not None:
            font_cache[cache_key] = font_xref

    r, g, b = text_color
    da_str = f"{r} {g} {b} rg /{pdf_font_name} {fontsize} Tf"
    doc.xref_set_key(annot.xref, "DA", f"({da_str})")

    n_num = int(doc.xref_get_key(annot.xref, "AP/N")[1].split()[0])
    stream = doc.xref_stream(n_num)
    patched = _HELV_TOKEN_RE.sub(f"/{pdf_font_name}".encode(), stream)
    doc.update_stream(n_num, patched)

    doc.xref_set_key(n_num, f"Resources/Font/{pdf_font_name}", f"{font_xref} 0 R")


def _patch_ap_border_color(
    doc: fitz.Document,
    annot: fitz.Annot,
    border_color: tuple[float, float, float],
) -> None:
    """Patch the AP stream RG operator to set the FreeText border stroke color.

    PyMuPDF 1.26.x raises ValueError when border_color is passed to update() for
    non-richtext FreeText, so rewriting the AP stream is the only reliable path.
    Must be called AFTER a.update() — update() regenerates the AP stream.
    """
    r, g, b = border_color
    n_key = doc.xref_get_key(annot.xref, "AP/N")
    if n_key[0] == "null":
        return
    n_num = int(n_key[1].split()[0])
    stream = doc.xref_stream(n_num)

    # AP stream: fill is ``R G B rg``, border stroke ``R G B RG``. Replace only the first RG.
    replacement = f"{_fmt_pdf_float(r)} {_fmt_pdf_float(g)} {_fmt_pdf_float(b)} RG".encode()
    patched = _AP_BORDER_RG_RE.sub(replacement, stream, count=1)
    doc.update_stream(n_num, patched)


# ---------------------------------------------------------------------------
# Kofax Power PDF compatibility — /CL removal, /RC + /DS rich-content styling
# ---------------------------------------------------------------------------
# add_freetext_annot() always emits a spec-malformed /CL (callout geometry with
# no /IT), which Kofax treats as a locked callout (no drag/resize). Kofax's
# resize regeneration also reads font weight/style/family from /RC and /DS, not
# /DA.

_CL_LINE_RE = re.compile(r"/CL\s*\[[^\]]*\]\s*\n?")


def _pdf_string_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _css_single_quoted_escape(s: str) -> str:
    """Escape a font family name for use inside a CSS single-quoted string ('...')."""
    return (
        s.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", "")
        .replace("\n", "")
        .replace("\f", "")
        .replace("\x00", "")
    )


def _build_rc(
    content: str,
    family: str,
    size: float,
    is_bold: bool,
    is_italic: bool,
    text_color: tuple[float, float, float],
) -> str:
    """XHTML fragment Kofax reads for font weight/style/family on resize-triggered
    AP regeneration. Matches tests/fixtures/generate_kofax_rc_variant.py:_build_rc.
    """
    css_family = _css_single_quoted_escape(family)
    style_parts = [f"font-size:{size:.2f}pt", f"font-family:'{_xml_escape(css_family)}'"]
    if is_bold:
        style_parts.append("font-weight:bold")
    if is_italic:
        style_parts.append("font-style:italic")
    r, g, b = (max(0, min(255, round(c * 255))) for c in text_color)
    style_parts.append(f"color:#{r:02X}{g:02X}{b:02X}")
    style = ";".join(style_parts)
    return (
        '<?xml version="1.0" ?> <body xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:xfa="http://www.xfa.org/schema/xfa-data/1.0/" xfa:APIVersion="Acrobat:7.0.0" '
        "xfa:spec=\"2.0.2\" style=\"font-family:'Helvetica'\">"
        f'<p><span style="{style}">{_xml_escape(content)}</span></p></body>'
    )


def _build_ds(family: str, size: float) -> str:
    safe_family = _css_single_quoted_escape(family)
    return f"text-decoration:;font-size:{size:.2f}pt;font-family:'{safe_family}'"


def _write_rc_ds(
    doc: fitz.Document,
    annot: fitz.Annot,
    content: str,
    family: str,
    fontsize: float,
    text_color: tuple[float, float, float],
    is_bold: bool,
    is_italic: bool,
) -> None:
    """Set /RC + /DS unconditionally so Kofax's resize keeps font weight/style/family.

    update() never touches these keys, so their order relative to update() does
    not matter (unlike _apply_font_style/_patch_ap_border_color).
    """
    rc = _build_rc(content, family, fontsize, is_bold, is_italic, text_color)
    ds = _build_ds(family, fontsize)
    doc.xref_set_key(annot.xref, "RC", f"({_pdf_string_escape(rc)})")
    doc.xref_set_key(annot.xref, "DS", f"({_pdf_string_escape(ds)})")


def _strip_cl(doc: fitz.Document, annot: fitz.Annot) -> None:
    """Remove /CL entirely (Kofax reads it as a locked callout, ticket #4).

    Must run BEFORE _write_rc_ds() so the regex never scans the large /RC string.
    xref_set_key(xref, "CL", "null") is not enough (the key survives a save), so
    the object's raw text is rewritten with update_object().
    """
    text = doc.xref_object(annot.xref)
    new_text, n_subs = _CL_LINE_RE.subn("", text)
    if n_subs:
        doc.update_object(annot.xref, new_text)


def _write_single_annotation(
    page: fitz.Page,
    target_rect: list[float],
    annot: AnnotationRecord,
    profile: Profile,
    doc: fitz.Document,
    font_cache: dict[tuple[int, str], int] | None = None,
) -> None:
    """Add a FreeText annotation to the given page at target_rect.

    Font, size and text color follow SDTM guideline (category) rules. Fill comes
    from the source annotation (cyan when absent); border width and dashes are
    preserved.

    IMPORTANT: never xref_set_key /C after update(). /C is the FreeText fill color
    (ISO 32000 Table 177); update(fill_color=...) sets it, and overwriting it
    breaks fill and border color on viewer re-render.
    """
    alias, pdf_name, fontsize, text_color, is_bold, is_italic, display_family = _resolve_text_style(annot, profile)
    fill = _clamp_rgb(annot.style.fill_color, _FALLBACK_FILL)
    style = annot.style
    border_color = _clamp_rgb(annot.style.border_color, (0.0, 0.0, 0.0))
    rect = fitz.Rect(target_rect)

    a = page.add_freetext_annot(
        rect=rect,
        text=annot.content,
        fontsize=fontsize,
        fontname="helv",  # PyMuPDF only supports helv here; bold/italic patched below
        text_color=text_color,
        fill_color=fill,
    )
    # PyMuPDF returns -1.0 for border width when no border is set on the source
    # annotation; clamp to 1.0 so the output always has a visible border.
    border_width = style.border_width if style.border_width > 0 else 1.0
    a.set_border(width=border_width, dashes=style.border_dashes)
    a.set_info(content=annot.content, subject=annot.domain)
    if annot.rotation:
        a.set_rotation(annot.rotation)
    a.update(fill_color=fill, text_color=text_color)
    _patch_ap_border_color(doc, a, border_color)
    if pdf_name != "Helvetica":
        _apply_font_style(doc, page, a, fontsize, pdf_name, text_color, font_cache)
    _strip_cl(doc, a)
    _write_rc_ds(doc, a, annot.content, display_family, fontsize, text_color, is_bold, is_italic)


# ---------------------------------------------------------------------------
# Arrow/line connector writing (Arrow/Line Connector Migration feature)
# ---------------------------------------------------------------------------
# Runs after the FreeText loop has filled placed_rects. A Line annot needs none
# of the FreeText gymnastics: set_colors(stroke=...) is its visible color.

_ARROW_SKIP_HEAD_UNRESOLVED = "head_unresolved"
_ARROW_SKIP_PARENT_NOT_WRITTEN = "parent_not_written"
_ARROW_SKIP_INVALID_TARGET_PAGE = "invalid_target_page"
_ARROW_SKIP_WRITE_ERROR = "write_error"


def _write_single_arrow(
    doc: fitz.Document,
    arrow: ArrowRecord,
    arrow_match: ArrowMatch,
    annot_by_id: dict[str, AnnotationRecord],
    placed_rects: dict[str, list[float]],
    profile: Profile,
) -> tuple[bool, str | None]:
    """Write one resolved arrow as a Line annotation. Returns (written, skip_reason)."""
    if arrow_match.head_match_method == "unresolved" or arrow_match.head_target_rect is None:
        return False, arrow_match.skip_reason or _ARROW_SKIP_HEAD_UNRESOLVED

    # D5: no raw-tail-vertex fallback. The parent annotation must have been
    # actually written (present in placed_rects) — there is no fallback path.
    if arrow.tail_annotation_id is None or arrow.tail_annotation_id not in placed_rects:
        return False, _ARROW_SKIP_PARENT_NOT_WRITTEN

    if arrow_match.target_page is None:
        return False, _ARROW_SKIP_INVALID_TARGET_PAGE

    page_index = arrow_match.target_page - 1
    if page_index < 0 or page_index >= doc.page_count:
        return False, _ARROW_SKIP_INVALID_TARGET_PAGE

    target_annot_rect = placed_rects[arrow.tail_annotation_id]
    source_annot = annot_by_id.get(arrow.tail_annotation_id)
    source_annot_rect = tuple(source_annot.rect) if source_annot is not None else tuple(target_annot_rect)

    # other_endpoint must be in TARGET space (the boxes below are target
    # boxes): the head's placed box center, and for the head the placed tail.
    head_target_rect = arrow_match.head_target_rect
    tail_pt = hybrid_endpoint_placement(
        source_box=source_annot_rect,
        source_point=arrow.tail_vertex,
        target_box=tuple(target_annot_rect),
        other_endpoint=(
            (head_target_rect[0] + head_target_rect[2]) / 2.0,
            (head_target_rect[1] + head_target_rect[3]) / 2.0,
        ),
        size_similarity_tolerance=profile.arrows.size_similarity_tolerance,
    )

    if arrow.head_source_rect is not None:
        head_pt = hybrid_endpoint_placement(
            source_box=arrow.head_source_rect,
            source_point=arrow.head_vertex,
            target_box=head_target_rect,
            other_endpoint=tail_pt,
            size_similarity_tolerance=profile.arrows.size_similarity_tolerance,
        )
    else:
        head_pt = edge_midpoint_from_direction(
            other_endpoint=tail_pt,
            target_box=head_target_rect,
        )

    page = doc[page_index]
    page_rect = (0.0, 0.0, float(page.rect.width), float(page.rect.height))
    tail_pt = clamp_to_page(tail_pt, page_rect)
    head_pt = clamp_to_page(head_pt, page_rect)

    style = arrow.style
    a = page.add_line_annot(fitz.Point(*tail_pt), fitz.Point(*head_pt))
    a.set_colors(stroke=list(style.stroke_color))
    a.set_border(width=style.width, dashes=list(style.dashes))
    a.set_line_ends(style.tail_line_end, style.head_line_end)
    # Dashes must be patched BEFORE update(): update() regenerates /AP/N from
    # /BS, so a later patch leaves the appearance stream solid.
    _patch_line_dashes(doc, a, style.width, style.dashes)
    a.update(opacity=style.opacity)

    return True, None


def _patch_line_dashes(
    doc: fitz.Document,
    annot: fitz.Annot,
    width: float,
    dashes: list[float],
) -> None:
    """Patch a Line annotation's /BS dict to include the /D dash array.

    PyMuPDF 1.26.4's set_border(dashes=...) silently drops /D for Line annots.
    Call BEFORE annot.update() so the regenerated /AP/N carries the dash operator.
    """
    if not dashes:
        return
    dash_str = " ".join(_fmt_pdf_float(d) for d in dashes)
    bs_value = f"<< /W {_fmt_pdf_float(width)} /S /D /D [{dash_str}] >>"
    doc.xref_set_key(annot.xref, "BS", bs_value)


def _write_arrows(
    doc: fitz.Document,
    arrows: list[ArrowRecord],
    arrow_matches: list[ArrowMatch],
    annot_by_id: dict[str, AnnotationRecord],
    placed_rects: dict[str, list[float]],
    profile: Profile,
    page_cache: dict[int, fitz.Page] | None = None,
) -> dict:
    """Write all resolved arrows as Line annotations; return additive QC keys.

    The keys are present even with no arrows, so the report shape is stable. Each
    arrow has its own try/except so one bad arrow never aborts the pass.
    """
    arrows_by_id = {a.arrow_id: a for a in arrows}
    written = 0
    skipped = 0
    skipped_ids: list[dict] = []
    written_ids: set[str] = set()

    for arrow_match in arrow_matches:
        arrow = arrows_by_id.get(arrow_match.arrow_id)
        if arrow is None:
            skipped += 1
            skipped_ids.append({"arrow_id": arrow_match.arrow_id, "reason": _ARROW_SKIP_HEAD_UNRESOLVED})
            continue

        try:
            was_written, reason = _write_single_arrow(
                doc, arrow, arrow_match, annot_by_id, placed_rects, profile
            )
        except Exception:
            was_written, reason = False, _ARROW_SKIP_WRITE_ERROR

        if was_written:
            if page_cache is not None:
                _cached_page(doc, arrow_match.target_page - 1, page_cache)
            written += 1
            written_ids.add(arrow_match.arrow_id)
        else:
            skipped += 1
            skipped_ids.append({"arrow_id": arrow_match.arrow_id, "reason": reason})

    # Method counts are per *resolution* (a C hit skipped at write still counts).
    # fuzzy_on_page (B) has a ~2/88 wrong-row rate, so its written arrows are
    # flagged for human review (AHR-2 §3).
    arrow_head_methods = {
        method: sum(1 for am in arrow_matches if am.head_match_method == method)
        for method in ("fuzzy_in_field", "transformed_proximity", "fuzzy_on_page", "unresolved")
    }
    arrow_review_recommended_ids = [
        am.arrow_id for am in arrow_matches
        if am.head_match_method == "fuzzy_on_page" and am.arrow_id in written_ids
    ]

    return {
        "arrows_total": len(arrow_matches),
        "arrows_written": written,
        "arrows_skipped": skipped,
        "arrow_skipped_ids": skipped_ids,
        "arrow_head_methods": arrow_head_methods,
        "arrow_review_recommended_ids": arrow_review_recommended_ids,
    }
