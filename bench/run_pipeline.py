"""Dual-profile pipeline benchmark and deterministic golden oracle for CRF-Migrate.

Usage:
    python bench/run_pipeline.py
    python bench/run_pipeline.py --save-golden
    python bench/run_pipeline.py --check-golden
    python bench/run_pipeline.py --profiles taimi cdisc_standard
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import tempfile
import time
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import src.matcher as matcher_mod
from src.extractor import extract_annotations, extract_arrows
from src.field_parser import extract_fields
from src.matcher import match_annotations, resolve_arrows
from src.pdf_utils import build_form_clusters_from_toc
from src.profile_loader import load_profile
from src.rule_engine import RuleEngine
from src.writer import write_annotations

DEFAULT_SESSION = ROOT / "sessions" / "session_20260425_102550"
PROFILES_DIR = ROOT / "profiles"
GOLDEN_DIR = Path(__file__).resolve().parent / ".golden"


def _page_dims(pdf_path: Path) -> dict[int, tuple[float, float]]:
    with fitz.open(str(pdf_path)) as doc:
        return {i + 1: (doc[i].rect.width, doc[i].rect.height) for i in range(doc.page_count)}


def _make_synthetic_study(work_dir: Path, pages_per_form: int = 4) -> tuple[Path, Path]:
    """Build a synthetic multi-page source aCRF + target CRF fallback when no local session exists."""
    src_path = work_dir / "synthetic_source.pdf"
    tgt_path = work_dir / "synthetic_target.pdf"
    sdoc = fitz.open()
    tdoc = fitz.open()
    forms = ["DEMOGRAPHICS", "VITAL SIGNS", "ADVERSE EVENTS"]
    labels = ["Date of Birth", "Systolic BP", "Adverse Event Term"]
    for f_idx, (form, label) in enumerate(zip(forms, labels)):
        for p in range(pages_per_form):
            sp = sdoc.new_page(width=595, height=842)
            tp = tdoc.new_page(width=595, height=842)
            for page in (sp, tp):
                page.insert_text((50, 50), form, fontsize=18, fontname="helv")
                page.insert_text((50, 100), f"{label} {p + 1}", fontsize=10, fontname="helv")
                page.insert_text((180, 100), "________", fontsize=10, fontname="helv")
            annot = sp.add_freetext_annot(
                rect=fitz.Rect(280, 90, 460, 112),
                text=f"MAP_{f_idx}_{p}",
                fontsize=10,
                fontname="helv",
                text_color=(0, 0, 0),
                fill_color=(0.75, 1.0, 1.0),
            )
            annot.set_info(content=f"MAP_{f_idx}_{p}", subject="DM")
            annot.update()
    sdoc.save(str(src_path), garbage=4, deflate=True)
    tdoc.save(str(tgt_path), garbage=4, deflate=True)
    sdoc.close()
    tdoc.close()
    return src_path, tgt_path


def _snapshot_for_oracle(
    annots,
    fields,
    matches,
    arrow_matches,
    qc_approved: dict,
    out_pdf_path: Path | None,
) -> dict:
    """Build a UUID-free deterministic snapshot for golden comparison."""
    annot_by_id = {a.id: a for a in annots}
    field_by_id = {f.id: f for f in fields}

    match_rows = []
    for m in matches:
        a = annot_by_id[m.annotation_id]
        f = field_by_id.get(m.field_id) if m.field_id else None
        match_rows.append({
            "annot_key": [a.page, [round(v, 4) for v in a.rect], a.content],
            "match_type": m.match_type,
            "confidence": round(m.confidence, 6),
            "target_page": m.target_page,
            "target_rect": [round(v, 4) for v in m.target_rect],
            "placement_adjusted": m.placement_adjusted,
            "status": m.status,
            "field_key": [f.page, f.label, f.form_name, [round(v, 4) for v in f.rect]] if f else None,
        })

    arrow_rows = [
        {
            "arrow_id": am.arrow_id,
            "target_page": am.target_page,
            "head_match_method": am.head_match_method,
            "head_confidence": round(am.head_confidence, 6),
            "head_target_rect": [round(v, 4) for v in am.head_target_rect] if am.head_target_rect else None,
            "skip_reason": am.skip_reason,
        }
        for am in arrow_matches
    ]

    pdf_summary = None
    if out_pdf_path is not None and out_pdf_path.exists():
        with fitz.open(str(out_pdf_path)) as doc:
            pages = {}
            for i in range(doc.page_count):
                page = doc[i]
                annots_p = list(page.annots() or [])
                if annots_p:
                    pages[str(i + 1)] = [
                        {
                            "type": a.type[1] if a.type else "",
                            "content": a.info.get("content", ""),
                            "rect": [round(v, 3) for v in a.rect],
                        }
                        for a in annots_p
                    ]
            pdf_summary = pages

    return {
        "counts": {
            "annotations": len(annots),
            "fields": len(fields),
            "matches": len(matches),
            "arrow_matches": len(arrow_matches),
        },
        "qc_summary": {
            "total_matches": qc_approved.get("total_matches"),
            "written": qc_approved.get("written"),
            "skipped": qc_approved.get("skipped"),
            "counts_by_match_type": qc_approved.get("counts_by_match_type"),
            "arrows_total": qc_approved.get("arrows_total"),
            "arrows_written": qc_approved.get("arrows_written"),
            "arrows_skipped": qc_approved.get("arrows_skipped"),
            "arrow_head_methods": qc_approved.get("arrow_head_methods"),
            "invalid_rect_count": len(qc_approved.get("invalid_rect_ids", [])),
        },
        "matches": match_rows,
        "arrow_matches": arrow_rows,
        "pdf_annots": pdf_summary,
    }


def _scipy_parity_check(
    annots,
    fields,
    profile,
    src_dims,
    tgt_dims,
    src_cl,
    tgt_cl,
    baseline_matches,
) -> int | None:
    """Compare match_annotations with and without _SCIPY_AVAILABLE if that attribute exists.

    Returns None when _SCIPY_AVAILABLE is absent (single built-in solver).
    """
    if not hasattr(matcher_mod, "_SCIPY_AVAILABLE"):
        return None
    orig = matcher_mod._SCIPY_AVAILABLE
    try:
        matcher_mod._SCIPY_AVAILABLE = False
        no_scipy = match_annotations(
            annots, fields, profile, src_dims, tgt_dims,
            source_form_clusters=src_cl, target_form_clusters=tgt_cl,
        )
        return sum(
            1
            for a, b in zip(baseline_matches, no_scipy)
            if a.field_id != b.field_id or a.match_type != b.match_type or a.target_rect != b.target_rect
        )
    finally:
        matcher_mod._SCIPY_AVAILABLE = orig
        importlib.invalidate_caches()


def run_profile_benchmark(profile_name: str, src_pdf: Path, tgt_pdf: Path) -> tuple[dict, dict]:
    """Run all pipeline phases for one profile and return (metrics, oracle_snapshot)."""
    profile = load_profile(PROFILES_DIR / f"{profile_name}.yaml", PROFILES_DIR)
    engine = RuleEngine(profile)
    src_dims = _page_dims(src_pdf)
    tgt_dims = _page_dims(tgt_pdf)

    timings: dict[str, float] = {}

    t0 = time.perf_counter()
    annots = extract_annotations(src_pdf, profile, engine)
    timings["p1a_annotations_ms"] = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    arrows, _ = extract_arrows(src_pdf, annots, profile)
    timings["p1b_arrows_ms"] = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    src_fields = extract_fields(src_pdf, profile, engine)
    timings["p1c_src_fields_ms"] = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    tgt_fields = extract_fields(tgt_pdf, profile, engine)
    timings["p2_tgt_fields_ms"] = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    src_cl = build_form_clusters_from_toc(src_pdf)
    tgt_cl = build_form_clusters_from_toc(tgt_pdf)
    timings["toc_clusters_ms"] = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    matches = match_annotations(
        annots, tgt_fields, profile, src_dims, tgt_dims,
        source_form_clusters=src_cl, target_form_clusters=tgt_cl,
    )
    timings["p3a_match_ms"] = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    arrow_matches = resolve_arrows(
        arrows, matches, tgt_fields, tgt_pdf, profile, annotations=annots,
    )
    timings["p3b_resolve_arrows_ms"] = (time.perf_counter() - t0) * 1000.0

    degenerate_rects = sum(
        1
        for m in matches
        if m.target_page > 0 and (m.target_rect[2] <= m.target_rect[0] or m.target_rect[3] <= m.target_rect[1])
    )
    scipy_diffs = _scipy_parity_check(
        annots, tgt_fields, profile, src_dims, tgt_dims, src_cl, tgt_cl, matches,
    )

    by_type: dict[str, int] = {}
    for m in matches:
        by_type[m.match_type] = by_type.get(m.match_type, 0) + 1

    write_error = None
    all_approved_error = None
    qc_actual: dict = {}
    qc_all_approved: dict = {}

    with tempfile.TemporaryDirectory() as td:
        out_actual = Path(td) / "out_actual.pdf"
        t0 = time.perf_counter()
        try:
            qc_actual = write_annotations(
                tgt_pdf, out_actual, matches, annots, profile,
                arrows=arrows, arrow_matches=arrow_matches,
            )
        except Exception as exc:
            write_error = f"{type(exc).__name__}: {exc}"
        timings["p4_write_actual_ms"] = (time.perf_counter() - t0) * 1000.0

        # Stress test: approve every match with target_page > 0 (exposes degenerate rect crashes)
        approved_all = [
            m.model_copy(update={"status": "approved"}) if m.target_page > 0 else m
            for m in matches
        ]
        out_all = Path(td) / "out_all_approved.pdf"
        t0 = time.perf_counter()
        try:
            qc_all_approved = write_annotations(
                tgt_pdf, out_all, approved_all, annots, profile,
                arrows=arrows, arrow_matches=arrow_matches,
            )
        except Exception as exc:
            all_approved_error = f"{type(exc).__name__}: {exc}"
        timings["p4_write_all_approved_ms"] = (time.perf_counter() - t0) * 1000.0

        oracle_source_pdf = out_all if all_approved_error is None else (out_actual if write_error is None else None)
        oracle = _snapshot_for_oracle(
            annots, tgt_fields, matches, arrow_matches,
            qc_all_approved or qc_actual, oracle_source_pdf,
        )

    timings["total_cold_compute_ms"] = sum(
        timings[k]
        for k in (
            "p1a_annotations_ms",
            "p1b_arrows_ms",
            "p1c_src_fields_ms",
            "p2_tgt_fields_ms",
            "toc_clusters_ms",
            "p3a_match_ms",
            "p3b_resolve_arrows_ms",
            "p4_write_actual_ms",
        )
    )

    metrics = {
        "profile": profile_name,
        "counts": {
            "annots": len(annots),
            "arrows": len(arrows),
            "src_fields": len(src_fields),
            "tgt_fields": len(tgt_fields),
            "matches_by_type": by_type,
        },
        "invariants": {
            "degenerate_rects": degenerate_rects,
            "scipy_vs_no_scipy_diffs": scipy_diffs,
            "write_actual_error": write_error,
            "write_all_approved_error": all_approved_error,
        },
        "timings_ms": {k: round(v, 2) for k, v in timings.items()},
    }
    return metrics, oracle


def _compare_oracles(profile_name: str, expected: dict, actual: dict) -> list[str]:
    diffs: list[str] = []
    if expected.get("counts") != actual.get("counts"):
        diffs.append(f"[{profile_name}] counts changed: {expected.get('counts')} -> {actual.get('counts')}")
    if expected.get("qc_summary") != actual.get("qc_summary"):
        diffs.append(f"[{profile_name}] qc_summary changed: {expected.get('qc_summary')} -> {actual.get('qc_summary')}")

    exp_m = expected.get("matches", [])
    act_m = actual.get("matches", [])
    if len(exp_m) != len(act_m):
        diffs.append(f"[{profile_name}] match count changed: {len(exp_m)} -> {len(act_m)}")
    else:
        changed = [
            (i, e, a) for i, (e, a) in enumerate(zip(exp_m, act_m)) if e != a
        ]
        if changed:
            diffs.append(f"[{profile_name}] {len(changed)} matches differ (first: idx={changed[0][0]})")

    if expected.get("arrow_matches") != actual.get("arrow_matches"):
        diffs.append(f"[{profile_name}] arrow_matches differ")
    if expected.get("pdf_annots") != actual.get("pdf_annots"):
        diffs.append(f"[{profile_name}] pdf_annots differ")
    return diffs


def main() -> int:
    parser = argparse.ArgumentParser(description="CRF-Migrate dual-profile benchmark & golden oracle")
    parser.add_argument("--session", type=Path, default=DEFAULT_SESSION)
    parser.add_argument("--profiles", nargs="+", default=["taimi", "cdisc_standard"])
    parser.add_argument("--save-golden", action="store_true")
    parser.add_argument("--check-golden", action="store_true")
    args = parser.parse_args()

    src_pdf = args.session / "source_acrf.pdf"
    tgt_pdf = args.session / "target_crf.pdf"
    tmp_dir_ctx = None
    if not (src_pdf.exists() and tgt_pdf.exists()):
        tmp_dir_ctx = tempfile.TemporaryDirectory()
        src_pdf, tgt_pdf = _make_synthetic_study(Path(tmp_dir_ctx.name))
        print(f"Session PDFs not found at {args.session}; using synthetic study fallback.")

    all_diffs: list[str] = []
    try:
        for prof in args.profiles:
            metrics, oracle = run_profile_benchmark(prof, src_pdf, tgt_pdf)
            print(f"\n=== Profile: {prof} ===")
            print(json.dumps(metrics, indent=2, ensure_ascii=False))

            golden_path = GOLDEN_DIR / f"{prof}_golden.json"
            if args.save_golden:
                GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
                golden_path.write_text(json.dumps(oracle, indent=2, ensure_ascii=False), encoding="utf-8")
                print(f"Saved golden oracle -> {golden_path}")
            if args.check_golden:
                if not golden_path.exists():
                    all_diffs.append(f"[{prof}] missing golden file: {golden_path}")
                else:
                    expected = json.loads(golden_path.read_text(encoding="utf-8"))
                    all_diffs.extend(_compare_oracles(prof, expected, oracle))
    finally:
        if tmp_dir_ctx is not None:
            tmp_dir_ctx.cleanup()

    if args.check_golden:
        if all_diffs:
            print("\nGOLDEN CHECK FAILED:")
            for d in all_diffs:
                print(" -", d)
            return 1
        print("\nGOLDEN CHECK PASSED: 0 diffs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
