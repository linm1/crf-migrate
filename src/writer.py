"""Phase 4: Write approved SDTM annotations and resolved arrows to target PDF."""
import re
from pathlib import Path

import fitz  # PyMuPDF

from src.arrow_geometry import clamp_to_page, edge_midpoint_from_direction, hybrid_endpoint_placement
from src.models import AnnotationRecord, ArrowMatch, ArrowRecord, MatchRecord
from src.pdf_utils import unrotated_size
from src.profile_models import Profile

_FALLBACK_FILL: tuple[float, float, float] = (0.75, 1.0, 1.0)
_FAMILY_TIMES = re.compile(r"(?i)(times|tiro|tiit|tibo|tibi)")
_FAMILY_COURIER = re.compile(r"(?i)(courier|cour|coit|cobo|cobi)")
_BOLD_RE = re.compile(r"(?i)(bold|hebo|hebi|cobo|cobi|tibo|tibi)")
_ITALIC_RE = re.compile(r"(?i)(italic|oblique|heit|hebi|coit|cobi|tiit|tibi)")
_STYLE_SUFFIX_RE = re.compile(r"(?i)[,\-\s]+(bold\s*italic|bold\s*oblique|italic|oblique|bold)\s*$")
_CL_LINE_RE = re.compile(r"/CL\s*\[[^\]]*\]\s*\n?")
_CSS_UNSAFE_RE = re.compile(r"""['";&<>]""")
_AP_RG_RE, _AP_HELV_RE = re.compile(rb"[\d.][\d. ]* RG\b"), re.compile(rb"/Helv\b")
_BASE14_MAP: dict[tuple[str, bool, bool], tuple[str, str]] = {
    ("helvetica", False, False): ("helv", "Helvetica"), ("helvetica", False, True): ("heit", "Helvetica-Oblique"),
    ("helvetica", True, False): ("hebo", "Helvetica-Bold"), ("helvetica", True, True): ("hebi", "Helvetica-BoldOblique"),
    ("times", False, False): ("tiro", "Times-Roman"), ("times", False, True): ("tiit", "Times-Italic"),
    ("times", True, False): ("tibo", "Times-Bold"), ("times", True, True): ("tibi", "Times-BoldItalic"),
    ("courier", False, False): ("cour", "Courier"), ("courier", False, True): ("coit", "Courier-Oblique"),
    ("courier", True, False): ("cobo", "Courier-Bold"), ("courier", True, True): ("cobi", "Courier-BoldOblique"),
}
_ARROW_SKIP_HEAD_UNRESOLVED, _ARROW_SKIP_PARENT_NOT_WRITTEN = "head_unresolved", "parent_not_written"
_ARROW_SKIP_INVALID_TARGET_PAGE, _ARROW_SKIP_WRITE_ERROR = "invalid_target_page", "write_error"


def _fmt_num(v: float) -> str:
    return f"{v:.6f}".rstrip("0").rstrip(".") or "0"


def _detect_family(raw: str) -> str:
    return "times" if _FAMILY_TIMES.search(raw) else "courier" if _FAMILY_COURIER.search(raw) else "helvetica"


def _display_family(raw: str) -> str:
    return _STYLE_SUFFIX_RE.sub("", raw).strip() or raw


def _normalise_font_name(raw: str) -> tuple[str, str, bool, bool]:
    is_bold, is_italic = bool(_BOLD_RE.search(raw)), bool(_ITALIC_RE.search(raw))
    return (*_BASE14_MAP[(_detect_family(raw), is_bold, is_italic)], is_bold, is_italic)


def _resolve_text_style(annot: AnnotationRecord, profile: Profile):
    sd = profile.style_defaults
    if sd.use_source_style:
        alias, pdf_name, b, it = _normalise_font_name(annot.style.font)
        tc = annot.style.text_color
        return alias, pdf_name, annot.style.font_size, (tuple(tc[:3]) if len(tc) >= 3 else (0.0, 0.0, 0.0)), b, it, _display_family(annot.style.font)
    disp, bucket = _display_family(sd.font), _detect_family(sd.font)
    if annot.category == "domain_label":
        return (*_BASE14_MAP[(bucket, True, False)], sd.domain_label_font_size, (0.0, 0.0, 0.0), True, False, disp)
    color = (0.0, 1.0, 1.0) if annot.category == "cross_reference" else (0.0, 0.0, 0.0)
    return (*_BASE14_MAP[(bucket, False, False)], sd.font_size, color, False, False, disp)


def write_annotations(
    target_pdf_path: Path, output_pdf_path: Path, matches: list[MatchRecord], annotations: list[AnnotationRecord],
    profile: Profile, arrows: list[ArrowRecord] | None = None, arrow_matches: list[ArrowMatch] | None = None,
) -> dict:
    """Write approved annotations and resolved arrows to output_pdf_path; return QC report."""
    annot_by_id = {a.id: a for a in annotations}
    doc = fitz.open(str(target_pdf_path))
    page_cache, font_cache = {}, {}
    written_ids, skipped_ids, written_xrefs, placed_rects = [], [], [], {}
    for match in matches:
        annot = annot_by_id.get(match.annotation_id) if match.status == "approved" else None
        pidx = match.target_page - 1
        if annot is None or match.target_page <= 0 or pidx >= doc.page_count:
            skipped_ids.append(match.annotation_id)
            continue
        if pidx not in page_cache:
            page_cache[pidx] = doc[pidx]
        page = page_cache[pidx]
        written_xrefs.append(_write_single_annotation(page, match.target_rect, annot, profile, doc, font_cache))
        written_ids.append(match.annotation_id)
        placed_rects[match.annotation_id] = match.target_rect

    arrow_report = _write_arrows(doc, arrows or [], arrow_matches or [], annot_by_id, placed_rects, profile)
    for xref in written_xrefs:
        if doc.xref_get_key(xref, "CL")[0] != "null":
            raise RuntimeError(f"annotation xref {xref} still has /CL after stripping")
    doc.save(str(output_pdf_path), garbage=4, deflate=True)
    doc.close()
    return {**build_qc_report(matches, written_ids, skipped_ids), **arrow_report}


def build_qc_report(matches: list[MatchRecord], written_ids: list[str], skipped_ids: list[str]) -> dict:
    counts: dict[str, int] = {}
    for m in matches:
        counts[m.match_type] = counts.get(m.match_type, 0) + 1
    return {
        "total_matches": len(matches), "written": len(written_ids), "skipped": len(skipped_ids),
        "counts_by_match_type": counts,
        "unmatched_annotation_ids": [m.annotation_id for m in matches if m.match_type == "unmatched"],
        "re_pairing_annotation_ids": [m.annotation_id for m in matches if m.status == "re-pairing"],
        "placement_adjusted_ids": [m.annotation_id for m in matches if m.placement_adjusted],
    }


def _apply_font_style(
    doc: fitz.Document, page: fitz.Page, annot: fitz.Annot, fontsize: float, pdf_font_name: str,
    text_color: tuple[float, float, float] = (0.0, 0.0, 0.0), font_cache: dict[tuple[int, str], int] | None = None,
) -> None:
    key = (page.number, pdf_font_name)
    font_xref = font_cache.get(key) if font_cache is not None else None
    if font_xref is None:
        page.insert_font(fontname=pdf_font_name)
        font_xref = next(f[0] for f in page.get_fonts() if f[4] == pdf_font_name)
        if font_cache is not None:
            font_cache[key] = font_xref
    r, g, b = text_color
    doc.xref_set_key(annot.xref, "DA", f"({r} {g} {b} rg /{pdf_font_name} {fontsize} Tf)")
    n_num = int(doc.xref_get_key(annot.xref, "AP/N")[1].split()[0])
    doc.update_stream(n_num, _AP_HELV_RE.sub(f"/{pdf_font_name}".encode(), doc.xref_stream(n_num)))
    doc.xref_set_key(n_num, f"Resources/Font/{pdf_font_name}", f"{font_xref} 0 R")


def _patch_ap_border_color(doc: fitz.Document, annot: fitz.Annot, border_color: tuple[float, float, float]) -> None:
    if (n_key := doc.xref_get_key(annot.xref, "AP/N"))[0] == "null":
        return
    n_num = int(n_key[1].split()[0])
    repl = f"{_fmt_num(border_color[0])} {_fmt_num(border_color[1])} {_fmt_num(border_color[2])} RG".encode()
    doc.update_stream(n_num, _AP_RG_RE.sub(repl, doc.xref_stream(n_num), count=1))


def _pdf_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _xml_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "&#39;")


def _write_rc_ds(
    doc: fitz.Document, annot: fitz.Annot, content: str, family: str, fontsize: float,
    text_color: tuple[float, float, float], is_bold: bool, is_italic: bool,
) -> None:
    r, g, b = (max(0, min(255, round(c * 255))) for c in text_color)
    family = _CSS_UNSAFE_RE.sub("", family)
    parts = [f"font-size:{fontsize:.2f}pt", f"font-family:'{family}'"]
    if is_bold:
        parts.append("font-weight:bold")
    if is_italic:
        parts.append("font-style:italic")
    parts.append(f"color:#{r:02X}{g:02X}{b:02X}")
    rc = (
        '<?xml version="1.0" ?> <body xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:xfa="http://www.xfa.org/schema/xfa-data/1.0/" xfa:APIVersion="Acrobat:7.0.0" '
        f'xfa:spec="2.0.2" style="font-family:\'Helvetica\'"><p><span style="{";".join(parts)}">{_xml_escape(content)}</span></p></body>'
    )
    ds = f"text-decoration:;font-size:{fontsize:.2f}pt;font-family:'{family}'"
    doc.xref_set_key(annot.xref, "RC", f"({_pdf_escape(rc)})")
    doc.xref_set_key(annot.xref, "DS", f"({_pdf_escape(ds)})")


def _strip_cl(doc: fitz.Document, annot: fitz.Annot) -> None:
    new_text, n_subs = _CL_LINE_RE.subn("", doc.xref_object(annot.xref))
    if n_subs:
        doc.update_object(annot.xref, new_text)


def _write_single_annotation(
    page: fitz.Page, target_rect: list[float], annot: AnnotationRecord, profile: Profile,
    doc: fitz.Document, font_cache: dict[tuple[int, str], int] | None = None,
) -> int:
    _, pdf_name, fontsize, text_color, is_bold, is_italic, disp = _resolve_text_style(annot, profile)
    style = annot.style
    fill = tuple(style.fill_color[:3]) if style.fill_color and len(style.fill_color) >= 3 else _FALLBACK_FILL
    bc = tuple(style.border_color[:3]) if len(style.border_color) >= 3 else (0.0, 0.0, 0.0)
    a = page.add_freetext_annot(rect=fitz.Rect(target_rect), text=annot.content, fontsize=fontsize, fontname="helv", text_color=text_color, fill_color=fill)
    a.set_border(width=style.border_width if style.border_width > 0 else 1.0, dashes=style.border_dashes)
    a.set_info(content=annot.content, subject=annot.domain)
    if annot.rotation:
        a.set_rotation(annot.rotation)
    a.update(fill_color=fill, text_color=text_color)
    _patch_ap_border_color(doc, a, bc)
    if pdf_name != "Helvetica":
        _apply_font_style(doc, page, a, fontsize, pdf_name, text_color, font_cache)
    _strip_cl(doc, a)
    _write_rc_ds(doc, a, annot.content, disp, fontsize, text_color, is_bold, is_italic)
    return a.xref


def _write_single_arrow(
    doc: fitz.Document, arrow: ArrowRecord, arrow_match: ArrowMatch,
    annot_by_id: dict[str, AnnotationRecord], placed_rects: dict[str, list[float]], profile: Profile,
) -> tuple[bool, str | None]:
    if arrow_match.head_match_method == "unresolved" or arrow_match.head_target_rect is None:
        return False, arrow_match.skip_reason or _ARROW_SKIP_HEAD_UNRESOLVED
    if arrow.tail_annotation_id is None or arrow.tail_annotation_id not in placed_rects:
        return False, _ARROW_SKIP_PARENT_NOT_WRITTEN
    pidx = (arrow_match.target_page - 1) if arrow_match.target_page is not None else -1
    if pidx < 0 or pidx >= doc.page_count:
        return False, _ARROW_SKIP_INVALID_TARGET_PAGE
    tgt_r = tuple(placed_rects[arrow.tail_annotation_id])
    src_a = annot_by_id.get(arrow.tail_annotation_id)
    src_r, head_r, tol = (tuple(src_a.rect) if src_a is not None else tgt_r), arrow_match.head_target_rect, profile.arrows.size_similarity_tolerance
    tail_pt = hybrid_endpoint_placement(src_r, arrow.tail_vertex, tgt_r, ((head_r[0] + head_r[2]) / 2.0, (head_r[1] + head_r[3]) / 2.0), tol)
    head_pt = hybrid_endpoint_placement(arrow.head_source_rect, arrow.head_vertex, head_r, tail_pt, tol) if arrow.head_source_rect is not None else edge_midpoint_from_direction(tail_pt, head_r)
    page, s = doc[pidx], arrow.style
    pr = (0.0, 0.0, *unrotated_size(page))
    a = page.add_line_annot(fitz.Point(*clamp_to_page(tail_pt, pr)), fitz.Point(*clamp_to_page(head_pt, pr)))
    a.set_colors(stroke=list(s.stroke_color))
    a.set_border(width=s.width, dashes=list(s.dashes))
    a.set_line_ends(s.tail_line_end, s.head_line_end)
    if s.dashes:
        doc.xref_set_key(a.xref, "BS", f"<< /W {_fmt_num(s.width)} /S /D /D [{' '.join(_fmt_num(d) for d in s.dashes)}] >>")
    a.update(opacity=s.opacity)
    return True, None


def _write_arrows(
    doc: fitz.Document, arrows: list[ArrowRecord], arrow_matches: list[ArrowMatch],
    annot_by_id: dict[str, AnnotationRecord], placed_rects: dict[str, list[float]], profile: Profile,
) -> dict:
    by_id, written, skipped = {a.arrow_id: a for a in arrows}, set(), []
    for am in arrow_matches:
        if (arrow := by_id.get(am.arrow_id)) is None:
            skipped.append({"arrow_id": am.arrow_id, "reason": _ARROW_SKIP_HEAD_UNRESOLVED})
            continue
        try:
            ok, reason = _write_single_arrow(doc, arrow, am, annot_by_id, placed_rects, profile)
        except Exception:
            ok, reason = False, _ARROW_SKIP_WRITE_ERROR
        written.add(am.arrow_id) if ok else skipped.append({"arrow_id": am.arrow_id, "reason": reason})
    methods = ("fuzzy_in_field", "transformed_proximity", "fuzzy_on_page", "unresolved")
    return {
        "arrows_total": len(arrow_matches), "arrows_written": len(written), "arrows_skipped": len(skipped),
        "arrow_skipped_ids": skipped,
        "arrow_head_methods": {m: sum(1 for am in arrow_matches if am.head_match_method == m) for m in methods},
        "arrow_review_recommended_ids": [am.arrow_id for am in arrow_matches if am.head_match_method == "fuzzy_on_page" and am.arrow_id in written],
    }
