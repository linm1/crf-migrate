"""Phase 1: Extract SDTM annotations and Line arrows from source aCRF PDF."""
import hashlib
import re
import uuid
import warnings
from collections import defaultdict
from pathlib import Path

import fitz  # PyMuPDF

from src.arrow_geometry import classify_endpoints, is_duplicate_arrow, nearest_annotation_to_point
from src.models import AnnotationRecord, ArrowRecord, ArrowStyle, StyleInfo
from src.pdf_utils import (
    PreparedLabel, find_nearest_in_prepared, find_nearest_label,
    get_clean_text_blocks, get_text_blocks, make_clean_page, prepare_left_column_blocks,
)
from src.profile_models import Profile
from src.rule_engine import RuleEngine, TextBlock

_ANCHOR_CHECKBOX_RE = re.compile(r"^\s*(yes|no|y\s*/\s*n|yes\s*/\s*no)\s*$|[□☐☑✓✗]", re.IGNORECASE)
_DA_FONT_RE = re.compile(r"/(\S+)\s+(\d+(?:\.\d+)?)\s+Tf")
_DEVICE_RGB_RE = re.compile(r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+rg")
_AP_STROKE_RGB_PATTERN = re.compile(r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+RG\b")
_RC_RGB_RE = re.compile(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", re.IGNORECASE)
_RC_COLOR_RE = re.compile(r"(?<![-\w])color\s*:\s*(#[0-9a-fA-F]{3}\b|#[0-9a-fA-F]{6}\b|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\))", re.IGNORECASE)
_RC_STYLE_ATTR_RE = re.compile(r'style\s*=\s*"([^"]*)"', re.IGNORECASE)
_RC_FAMILY_RE = re.compile(r"font-family\s*:\s*([^;]+)", re.IGNORECASE)
_RC_SIZE_RE = re.compile(r"font-size\s*:\s*(\d+(?:\.\d+)?)pt", re.IGNORECASE)
_RC_WEIGHT_RE = re.compile(r"font-weight\s*:\s*([^;\s]+)", re.IGNORECASE)
_RC_FSTYLE_RE = re.compile(r"font-style\s*:\s*([^;\s]+)", re.IGNORECASE)
_DEDUP_CATEGORY_PRIORITY = ("sdtm_mapping", "domain_label", "cross_reference", "note")
_DEDUP_HIGH_OVERLAP_IOU, _DEDUP_HIGH_OVERLAP_SMALLER_COVERAGE = 0.95, 0.96
_LINE_ANNOT_TYPE_CODE, _HEAD_ROW_TOLERANCE_PT, _HEAD_OFF_ROW_REACH_PT = 3, 4.0, 12.0


def extract_annotations(pdf_path: Path, profile: Profile, rule_engine: RuleEngine) -> list[AnnotationRecord]:
    """Extract, classify, and deduplicate SDTM annotations from a source aCRF PDF."""
    doc = fitz.open(str(pdf_path))
    try:
        records = [r for i in range(doc.page_count) for r in _process_page(doc[i], i + 1, profile, rule_engine)]
    finally:
        doc.close()
    return _dedup_annotations(records)


def _make_clean_page(page: fitz.Page) -> tuple[fitz.Document, fitz.Page]:
    return make_clean_page(page)


def _get_text_blocks(page: fitz.Page) -> list[TextBlock]:
    return get_text_blocks(page)


def _process_page(page: fitz.Page, page_num: int, profile: Profile, rule_engine: RuleEngine) -> list[AnnotationRecord]:
    annots = list(page.annots() or ())
    if not annots:
        return []
    blocks = get_clean_text_blocks(page)
    form_name = rule_engine.extract_form_name(blocks, page_height=page.rect.height)
    visit = rule_engine.extract_visit(" ".join(b["text"] for b in blocks))
    prepared = prepare_left_column_blocks(
        blocks, profile.anchor_text_config.left_column_tolerance_px,
        list(rule_engine.anchor_exclude_patterns) + [_ANCHOR_CHECKBOX_RE],
    )
    out = (_process_annotation(a, page_num, form_name, visit, profile, rule_engine, blocks, prepared) for a in annots)
    return [r for r in out if r is not None]


def _process_annotation(
    annot: fitz.Annot, page_num: int, form_name: str, visit: str, profile: Profile,
    rule_engine: RuleEngine, text_blocks: list[TextBlock], prepared_labels: list[PreparedLabel] | None = None,
) -> AnnotationRecord | None:
    subtype, af = (annot.type[1] if annot.type else ""), profile.annotation_filter
    if af.include_types and subtype not in af.include_types:
        return None
    info = annot.info
    content = info.get("content", "") or ""
    if af.exclude_empty and len(content) < af.min_content_length:
        return None
    subject, clean_content = info.get("subject", "") or "", content.strip()
    category, matched_rule = rule_engine.classify(clean_content, subject)
    if category == "_exclude":
        return None
    r = annot.rect
    anchor_text, anchor_rect = (
        find_nearest_in_prepared([r.x0, r.y0, r.x1, r.y1], prepared_labels) if prepared_labels is not None
        else _extract_anchor_text(r, profile, text_blocks, exclude_patterns=rule_engine.anchor_exclude_patterns)
    )
    try:
        rot = int(annot.rotation) if annot.rotation is not None else 0
    except Exception:
        rot = 0
    return AnnotationRecord(
        id=str(uuid.uuid4()), page=page_num, content=clean_content, domain=subject, category=category,
        matched_rule=matched_rule, rect=list(r), anchor_text=anchor_text, anchor_rect=anchor_rect,
        form_name=form_name, visit=visit, style=_parse_style(annot, profile), rotation=rot,
    )


def _rects_highly_overlap(left: list[float], right: list[float]) -> bool:
    x0, y0, x1, y1 = max(left[0], right[0]), max(left[1], right[1]), min(left[2], right[2]), min(left[3], right[3])
    if x1 <= x0 or y1 <= y0:
        return False
    inter = (x1 - x0) * (y1 - y0)
    la = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    ra = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    return la > 0 and ra > 0 and (inter / min(la, ra) >= _DEDUP_HIGH_OVERLAP_SMALLER_COVERAGE or inter / (la + ra - inter) >= _DEDUP_HIGH_OVERLAP_IOU)


def _dedup_annotations(records: list[AnnotationRecord]) -> list[AnnotationRecord]:
    """Remove exact-rect and high-overlap duplicate annotations deterministically."""
    def _wkey(entry: tuple[int, AnnotationRecord]) -> tuple[int, int, int]:
        cat = entry[1].category
        rank = _DEDUP_CATEGORY_PRIORITY.index(cat) if cat in _DEDUP_CATEGORY_PRIORITY else len(_DEDUP_CATEGORY_PRIORITY)
        return (-len(entry[1].content), rank, entry[0])

    def _keep_winner(cluster: list[tuple[int, AnnotationRecord]], detail: str, winners: set[str]) -> None:
        _, winner = min(cluster, key=_wkey)
        winners.add(winner.id)
        if len(cluster) > 1:
            warnings.warn(
                f"Duplicate annotations at page={winner.page}; {detail}; group_size={len(cluster)}; "
                f"keeping category={winner.category!r} with content={winner.content!r}.",
                UserWarning, stacklevel=3,
            )

    exact_groups: dict[tuple, list[tuple[int, AnnotationRecord]]] = defaultdict(list)
    for idx, rec in enumerate(records):
        exact_groups[(rec.page, *(round(rec.rect[i], 2) for i in range(4)))].append((idx, rec))
    winners: set[str] = set()
    for key, group in exact_groups.items():
        _keep_winner(group, f"rect=({key[1]}, {key[2]}, {key[3]}, {key[4]})", winners)
    exact_deduped = [r for r in records if r.id in winners]

    overlap_groups: dict[tuple, list[tuple[int, AnnotationRecord]]] = defaultdict(list)
    for idx, rec in enumerate(exact_deduped):
        overlap_groups[(rec.page, rec.content, rec.category, rec.domain, rec.anchor_text, rec.form_name, rec.visit)].append((idx, rec))
    winners = set()
    for group in overlap_groups.values():
        visited: set[int] = set()
        for start in range(len(group)):
            if start in visited:
                continue
            stack, comp, remaining = [start], {start}, [i for i in range(len(group)) if i not in visited and i != start]
            visited.add(start)
            while stack:
                cur = group[stack.pop()][1].rect
                still: list[int] = []
                for other in remaining:
                    if _rects_highly_overlap(cur, group[other][1].rect):
                        visited.add(other)
                        comp.add(other)
                        stack.append(other)
                    else:
                        still.append(other)
                remaining = still
            _keep_winner([group[i] for i in sorted(comp)], "reason='high_overlap'", winners)
    return [r for r in exact_deduped if r.id in winners]


def _parse_ap_border_color(doc: fitz.Document, annot: fitz.Annot) -> list[float] | None:
    try:
        ap_ref = doc.xref_get_key(annot.xref, "AP/N")
        stream = doc.xref_stream(int(ap_ref[1].split()[0])) if ap_ref and ap_ref[1] != "null" else None
        matches = _AP_STROKE_RGB_PATTERN.findall(stream.decode("latin-1", errors="replace")) if stream else []
        if matches and all(0.0 <= (v := float(x)) <= 1.0 for x in matches[-1]):
            return [float(x) for x in matches[-1]]
    except Exception:
        pass
    return None


def _parse_richtext_color(raw_rc: str) -> list[float] | None:
    color: list[float] | None = None
    for m in _RC_COLOR_RE.finditer(raw_rc):
        val = m.group(1).strip()
        if val.startswith("#"):
            hx = "".join(c * 2 for c in val[1:]) if len(val) == 4 else val[1:]
            color = [int(hx[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        elif rgb := _RC_RGB_RE.fullmatch(val):
            color = [max(0, min(int(rgb.group(i)), 255)) / 255.0 for i in (1, 2, 3)]
    return color


def _parse_richtext_typography(raw_rc: str) -> tuple[str | None, float | None, bool, bool]:
    family, size, is_bold, is_italic = None, None, False, False
    for sm in _RC_STYLE_ATTR_RE.finditer(raw_rc):
        st = sm.group(1)
        if (m := _RC_FAMILY_RE.search(st)) and (fam := m.group(1).split(",")[0].strip().strip("'\"")):
            family = fam
        if m := _RC_SIZE_RE.search(st):
            size = float(m.group(1))
        if m := _RC_WEIGHT_RE.search(st):
            wv = m.group(1).lower()
            try:
                is_bold = True if wv in ("bold", "bolder") else False if wv in ("normal", "lighter") else int(wv) >= 600
            except ValueError:
                is_bold = False
        if m := _RC_FSTYLE_RE.search(st):
            is_italic = m.group(1).lower() in ("italic", "oblique")
    return family, size, is_bold, is_italic


def _parse_style(annot: fitz.Annot, profile: Profile) -> StyleInfo:
    defaults = profile.style_defaults
    font, font_size, text_color = defaults.font, defaults.font_size, list(defaults.text_color)
    fill_color = list(defaults.fill_color) if defaults.fill_color else None
    border_width, border_dashes, doc = 1.0, None, annot.parent.parent

    def _xget(key: str) -> str:
        try:
            v = doc.xref_get_key(annot.xref, key)[1]
            return "" if not v or v == "null" else v
        except Exception:
            return ""

    da, rc = _xget("DA"), _xget("RC")
    if m := _DA_FONT_RE.search(da):
        font, font_size = m.group(1), float(m.group(2))
    if (rc_c := _parse_richtext_color(rc)) is not None:
        text_color = rc_c
    elif da_c := _DEVICE_RGB_RE.search(da):
        text_color = [float(da_c.group(i)) for i in (1, 2, 3)]
    fam, sz, bld, itl = _parse_richtext_typography(rc)
    if fam is not None:
        sfx = ("Bold" if bld else "") + ("Italic" if itl else "")
        font = f"{fam},{sfx}" if sfx else fam
    if sz is not None:
        font_size = sz
    try:
        if stroke := (annot.colors or {}).get("stroke"):
            fill_color = [float(c) for c in stroke]
    except Exception:
        pass
    try:
        if border := annot.border:
            border_width, border_dashes = float(border.get("width") or 1.0), border.get("dashes") or None
    except Exception:
        pass
    return StyleInfo(
        font=font, font_size=font_size, text_color=text_color,
        border_color=_parse_ap_border_color(doc, annot) or [0.0, 0.0, 0.0],
        fill_color=fill_color, border_width=border_width, border_dashes=border_dashes,
    )


def _extract_anchor_text(
    annot_rect: fitz.Rect, profile: Profile, text_blocks: list[TextBlock],
    exclude_patterns: list[re.Pattern[str]] | None = None,
) -> tuple[str, list[float] | None]:
    excl = exclude_patterns if exclude_patterns is not None else [re.compile(p, re.IGNORECASE) for p in profile.form_name_rules.exclude_patterns]
    return find_nearest_label(
        [annot_rect.x0, annot_rect.y0, annot_rect.x1, annot_rect.y1],
        text_blocks, profile.anchor_text_config.left_column_tolerance_px,
        exclude_patterns=list(excl) + [_ANCHOR_CHECKBOX_RE],
    )


def _line_vertices(annot: fitz.Annot) -> list[tuple[float, float]]:
    return [(float(v.x), float(v.y)) if hasattr(v, "x") else (float(v[0]), float(v[1])) for v in (annot.vertices or [])]


def _rect_edge_dist(point: tuple[float, float], rect) -> float:
    return (max(rect[0] - point[0], 0.0, point[0] - rect[2]) ** 2 + max(rect[1] - point[1], 0.0, point[1] - rect[3]) ** 2) ** 0.5


def _nearest_text_block_to_point(
    point: tuple[float, float], blocks: list[TextBlock], radius: float
) -> tuple[str, tuple[float, float, float, float] | None]:
    usable = [b for b in blocks if b["text"].strip()]
    same_row = [
        b for b in usable
        if b["rect"][1] - _HEAD_ROW_TOLERANCE_PT <= point[1] <= b["rect"][3] + _HEAD_ROW_TOLERANCE_PT
        and _rect_edge_dist(point, b["rect"]) <= radius
    ]
    best = min(same_row, key=lambda b: (max(b["rect"][1] - point[1], 0.0, point[1] - b["rect"][3]), _rect_edge_dist(point, b["rect"])), default=None)
    if best is None:
        best = min(usable, key=lambda b: _rect_edge_dist(point, b["rect"]), default=None)
        if best is None or _rect_edge_dist(point, best["rect"]) > _HEAD_OFF_ROW_REACH_PT:
            return "", None
    r = best["rect"]
    return best["text"].strip(), (float(r[0]), float(r[1]), float(r[2]), float(r[3]))


def _stroke_to_rgb(stroke) -> tuple[float, float, float]:
    c = [float(v) for v in (stroke or ())]
    if len(c) == 1:
        return (c[0], c[0], c[0])
    if len(c) == 3:
        return (c[0], c[1], c[2])
    if len(c) == 4:
        k = 1.0 - c[3]
        return ((1.0 - c[0]) * k, (1.0 - c[1]) * k, (1.0 - c[2]) * k)
    return (0.0, 0.0, 0.0)


def _dedup_arrows(candidates: list[dict], vertex_tolerance_pt: float, qc_issues: list[str]) -> list[dict]:
    kept: list[dict] = []
    for cand in candidates:
        if any(is_duplicate_arrow(cand, ex, vertex_tolerance_pt=vertex_tolerance_pt) for ex in kept):
            qc_issues.append(f"Page {cand['page']}: duplicate overlay Line annotation at vertices={cand['vertices']} — dropped.")
        else:
            kept.append(cand)
    return kept


def extract_arrows(
    pdf_path: Path, annotations: list[AnnotationRecord], profile: Profile
) -> tuple[list[ArrowRecord], list[str]]:
    """Extract Line arrow/connector annotations from the source aCRF PDF."""
    if not profile.arrows.enabled:
        return [], []
    cfg, qc_issues, records = profile.arrows, [], []
    annots_by_page: dict[int, list[tuple[str, tuple[float, float, float, float]]]] = defaultdict(list)
    for a in annotations:
        annots_by_page[a.page].append((a.id, tuple(a.rect)))

    doc = fitz.open(str(pdf_path))
    try:
        for page_index in range(doc.page_count):
            page, page_num = doc[page_index], page_index + 1
            raw: list[dict] = []
            for annot in page.annots() or ():
                if annot.type[0] != _LINE_ANNOT_TYPE_CODE:
                    continue
                verts = _line_vertices(annot)
                if len(verts) != 2:
                    qc_issues.append(f"Page {page_num}: Line annotation has {len(verts)} vertices (expected 2) — skipped.")
                    continue
                rle = annot.line_ends
                raw.append({
                    "page": page_num, "vertices": (verts[0], verts[1]), "annot": annot,
                    "color": _stroke_to_rgb((annot.colors or {}).get("stroke")),
                    "line_ends": (int(rle[0]), int(rle[1])) if rle else (0, 0),
                })
            if not raw:
                continue
            page_annots, items = annots_by_page.get(page_num, []), []
            for cand in _dedup_arrows(raw, cfg.dedup_vertex_tolerance_pt, qc_issues):
                verts = cand["vertices"]
                v0 = nearest_annotation_to_point(verts[0], page_annots, cfg.tail_snap_radius_pt)
                v1 = nearest_annotation_to_point(verts[1], page_annots, cfg.tail_snap_radius_pt)
                cls = classify_endpoints(cand["line_ends"], v0, v1, cfg.tail_snap_radius_pt, cfg.tail_tie_epsilon_pt)
                if cls.skip_reason is not None:
                    qc_issues.append(f"Page {page_num}: arrow at vertices={verts} skipped ({cls.skip_reason}).")
                    continue
                tid = v0 if cls.tail_index == 0 else v1
                items.append((cand, cls, verts[cls.tail_index], verts[cls.head_index], tid[0] if tid else None))
            if not items:
                continue
            clean_blocks = get_clean_text_blocks(page)
            for cand, cls, tail_v, head_v, tail_id in items:
                annot = cand["annot"]
                head_text, head_rect = _nearest_text_block_to_point(head_v, clean_blocks, cfg.head_text_search_radius_pt)
                if not head_text:
                    qc_issues.append(
                        f"Page {page_num}: arrow head at {head_v} has no text on its row within "
                        f"{cfg.head_text_search_radius_pt}pt or hugging it within {_HEAD_OFF_ROW_REACH_PT}pt — kept unresolved (head_text='')."
                    )
                border = annot.border or {}
                bw, raw_op = border.get("width"), annot.opacity
                v_str = ",".join(f"{x:.4f}:{y:.4f}" for x, y in cand["vertices"])
                records.append(ArrowRecord(
                    arrow_id=hashlib.sha1(f"{page_num}:{v_str}:{annot.xref}".encode()).hexdigest()[:16],
                    source_page=page_num, tail_vertex=tail_v, head_vertex=head_v,
                    head_source_rect=head_rect, tail_annotation_id=tail_id, head_text=head_text,
                    style=ArrowStyle(
                        stroke_color=cand["color"],
                        width=float(bw) if bw is not None and float(bw) > 0 else 1.0,
                        dashes=[float(d) for d in (border.get("dashes") or ())],
                        tail_line_end=cls.tail_line_end, head_line_end=cls.head_line_end,
                        opacity=1.0 if (raw_op is None or raw_op < 0) else max(0.0, min(1.0, float(raw_op))),
                    ),
                ))
    finally:
        doc.close()
    return records, qc_issues
