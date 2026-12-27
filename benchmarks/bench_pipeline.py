"""Reproducible performance and line-count benchmark for CRF-Migrate."""
from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from pathlib import Path
import sys
from unittest.mock import MagicMock

import fitz

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.csv_handler import export_annotations_csv, import_annotations_csv
from src.extractor import extract_annotations, extract_arrows
from src.field_parser import extract_fields
from src.matcher import match_annotations, resolve_arrows
from src.models import AnnotationRecord, FieldRecord
from src.profile_loader import load_profile
from src.rule_engine import RuleEngine
from src.session import Session
from src.writer import write_annotations


def _time_median_ms(fn, *, warmup: int = 1, repeats: int = 5) -> float:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(samples), 3)


def _line_counts() -> dict[str, int]:
    app_lines = len((ROOT / "app.py").read_text(encoding="utf-8").splitlines())
    src_lines = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in sorted((ROOT / "src").glob("*.py")))
    ui_lines = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in sorted((ROOT / "ui").glob("*.py")))
    return {
        "app.py": app_lines,
        "src": src_lines,
        "ui": ui_lines,
        "total": app_lines + src_lines + ui_lines,
    }


def _build_synthetic_crf(
    td: Path,
    num_pages: int,
    *,
    arrow_every: int = 5,
    prefix: str = "p",
) -> tuple[Path, Path, Path, dict[int, tuple[float, float]]]:
    src_pdf = td / f"{prefix}_src.pdf"
    tgt_pdf = td / f"{prefix}_tgt.pdf"
    out_pdf = td / f"{prefix}_out.pdf"
    sdoc = fitz.open()
    tdoc = fitz.open()
    for p in range(num_pages):
        sp = sdoc.new_page(width=595, height=842)
        tp = tdoc.new_page(width=595, height=842)
        form = f"Form {(p // 5) + 1}"
        sp.insert_text((50, 50), form, fontsize=14, fontname="hebo")
        tp.insert_text((50, 50), form, fontsize=14, fontname="hebo")
        sp.insert_text((400, 50), f"Visit {(p % 4) + 1}", fontsize=10)
        tp.insert_text((400, 50), f"Visit {(p % 4) + 1}", fontsize=10)
        for k in range(8):
            y = 100 + k * 60
            sp.insert_text((50, y), f"Field Label {k} Variant {p % 3}", fontsize=10)
            sp.insert_text((250, y), "__________", fontsize=10)
            tp.insert_text((50, y), f"Field Label {k} Desc {p % 5}", fontsize=10)
            tp.insert_text((250, y), "__________", fontsize=10)
            if k < 5:
                a = sp.add_freetext_annot(fitz.Rect(350, y - 12, 520, y + 6), f"VAR{k}", fontsize=10)
                a.set_info(content=f"VAR{k}", subject="DM")
                a.update()
        if arrow_every > 0 and p % arrow_every == 0:
            la = sp.add_line_annot(fitz.Point(350, 100), fitz.Point(160, 100))
            la.set_line_ends(0, 4)
            la.update()
    sdoc.save(str(src_pdf))
    sdoc.close()
    tdoc.save(str(tgt_pdf))
    tdoc.close()
    dims = {p + 1: (595.0, 842.0) for p in range(num_pages)}
    return src_pdf, tgt_pdf, out_pdf, dims


def _build_unique_fuzzy_data(n_annots: int = 300, n_fields: int = 600):
    annots = [
        AnnotationRecord(
            id=f"ua_{i}",
            page=1,
            content=f"VAR_{i}",
            domain="DM",
            category="sdtm_mapping",
            matched_rule="r",
            rect=[200.0, float(i), 300.0, float(i + 15)],
            anchor_text=f"Unique Source Observation Label Alpha-{i} Token-{i * 7 % 97}",
            anchor_rect=[50.0, float(i), 180.0, float(i + 15)],
            form_name="UniqueForm",
            visit=f"Visit {i % 5}",
        )
        for i in range(n_annots)
    ]
    fields = [
        FieldRecord(
            id=f"uf_{j}",
            page=1,
            label=f"Unique Target Field Prompt Beta-{j} Token-{j * 13 % 97}",
            form_name="UniqueForm",
            visit=f"Visit {j % 5}",
            rect=[50.0, float(j), 180.0, float(j + 15)],
            field_type="text_field",
            page_width=595.0,
            page_height=842.0,
        )
        for j in range(n_fields)
    ]
    return annots, fields, {1: (595.0, 842.0)}


def _bench_ui_picker(annot: AnnotationRecord, fields: list[FieldRecord]) -> float:
    import ui.phase3_review as p3

    orig_st = p3.st
    fake_st = MagicMock()
    fake_st.session_state = {}
    fake_st.selectbox.return_value = fields[0].form_name if fields else ""
    fake_st.text_input.return_value = ""
    fake_st.button.return_value = False
    p3.st = fake_st
    try:
        m = MagicMock()
        m.annotation_id = annot.id

        def _run() -> None:
            for _ in range(10):
                p3._render_drawer_field_picker(m, annot, fields, 5.0, 0.9)

        return _time_median_ms(_run, warmup=1, repeats=3)
    finally:
        p3.st = orig_st


def run_benchmark() -> dict:
    profile = load_profile(ROOT / "profiles" / "cdisc_standard.yaml", ROOT / "profiles")
    rule_engine = RuleEngine(profile)
    results: dict[str, float] = {}

    with tempfile.TemporaryDirectory() as td_str:
        td = Path(td_str)
        src100, tgt100, out100, dims100 = _build_synthetic_crf(td, 100, arrow_every=5, prefix="100")
        src100_no_arr, _, _, _ = _build_synthetic_crf(td, 100, arrow_every=0, prefix="100na")
        src300, tgt300, _, dims300 = _build_synthetic_crf(td, 300, arrow_every=10, prefix="300")

        annots100 = extract_annotations(src100, profile, rule_engine)
        arrows100, _ = extract_arrows(src100, annots100, profile)
        fields100 = extract_fields(tgt100, profile, rule_engine)
        matches100 = match_annotations(annots100, fields100, profile, dims100, dims100)
        am100 = resolve_arrows(arrows100, matches100, fields100, tgt100, profile, annotations=annots100)
        approved100 = [m.model_copy(update={"status": "approved"}) for m in matches100]

        annots300 = extract_annotations(src300, profile, rule_engine)
        fields300 = extract_fields(tgt300, profile, rule_engine)
        u_annots, u_fields, u_dims = _build_unique_fuzzy_data(300, 600)

        results["extract_annotations_100p_ms"] = _time_median_ms(
            lambda: extract_annotations(src100, profile, rule_engine), warmup=1, repeats=3
        )
        results["extract_arrows_100p_20arr_ms"] = _time_median_ms(
            lambda: extract_arrows(src100, annots100, profile), warmup=1, repeats=3
        )
        results["extract_arrows_100p_0arr_ms"] = _time_median_ms(
            lambda: extract_arrows(src100_no_arr, annots100, profile), warmup=1, repeats=3
        )
        results["extract_fields_100p_ms"] = _time_median_ms(
            lambda: extract_fields(tgt100, profile, rule_engine), warmup=1, repeats=3
        )
        results["match_annotations_100p_ms"] = _time_median_ms(
            lambda: match_annotations(annots100, fields100, profile, dims100, dims100), warmup=1, repeats=5
        )
        results["match_annotations_300p_ms"] = _time_median_ms(
            lambda: match_annotations(annots300, fields300, profile, dims300, dims300), warmup=1, repeats=3
        )
        results["match_annotations_unique_300x600_ms"] = _time_median_ms(
            lambda: match_annotations(u_annots, u_fields, profile, u_dims, u_dims), warmup=1, repeats=3
        )
        results["resolve_arrows_100p_20arr_ms"] = _time_median_ms(
            lambda: resolve_arrows(arrows100, matches100, fields100, tgt100, profile, annotations=annots100),
            warmup=1,
            repeats=5,
        )
        results["write_annotations_100p_500ann_20arr_ms"] = _time_median_ms(
            lambda: write_annotations(
                tgt100, out100, approved100, annots100, profile, arrows=arrows100, arrow_matches=am100
            ),
            warmup=0,
            repeats=1,
        )

        csv_path = td / "annots.csv"

        def _csv_rt() -> None:
            export_annotations_csv(annots100, csv_path)
            import_annotations_csv(csv_path, annots100)

        results["csv_roundtrip_500ann_ms"] = _time_median_ms(_csv_rt, warmup=1, repeats=5)

        sess = Session(td / "sessions")

        def _sess_rt() -> None:
            sess.save_annotations(annots100)
            sess.load_annotations()
            sess.save_fields(fields100)
            sess.load_fields()
            sess.save_matches(matches100)
            sess.load_matches()

        results["session_roundtrip_100p_ms"] = _time_median_ms(_sess_rt, warmup=1, repeats=5)

        from ui.components import render_page_with_box

        def _preview_10x() -> None:
            for _ in range(10):
                render_page_with_box(tgt100, 1, [50.0, 100.0, 200.0, 120.0], width_px=480)

        results["ui_preview_10x_ms"] = _time_median_ms(_preview_10x, warmup=1, repeats=3)
        results["ui_picker_1800f_10x_ms"] = _bench_ui_picker(annots100[0], fields100)

        results["pipeline_100p_total_no_write_ms"] = round(
            results["extract_annotations_100p_ms"]
            + results["extract_arrows_100p_20arr_ms"]
            + results["extract_fields_100p_ms"]
            + results["match_annotations_100p_ms"]
            + results["resolve_arrows_100p_20arr_ms"],
            3,
        )
        results["pipeline_100p_total_with_write_ms"] = round(
            results["pipeline_100p_total_no_write_ms"] + results["write_annotations_100p_500ann_20arr_ms"],
            3,
        )

    return {
        "counts": {
            "annots100": len(annots100),
            "fields100": len(fields100),
            "arrows100": len(arrows100),
            "annots300": len(annots300),
            "fields300": len(fields300),
        },
        "lines": _line_counts(),
        "timings_ms": results,
    }


def _print_table(current: dict, baseline: dict | None = None) -> None:
    print("Production lines:", current["lines"])
    if baseline:
        b_tot = baseline["lines"]["total"]
        c_tot = current["lines"]["total"]
        delta = (1.0 - c_tot / b_tot) * 100.0
        print(f"Lines change: {b_tot} -> {c_tot} ({delta:.1f}% deleted)")
    print()
    if baseline:
        print(f"{'Benchmark':<42} {'Baseline':>10} {'Current':>10} {'Speedup':>10}")
        print("-" * 76)
        for k, cur_v in current["timings_ms"].items():
            base_v = baseline["timings_ms"].get(k)
            if base_v and cur_v > 0:
                sp = f"{base_v / cur_v:.1f}x"
                print(f"{k:<42} {base_v:>10.2f} {cur_v:>10.2f} {sp:>10}")
            else:
                print(f"{k:<42} {'n/a':>10} {cur_v:>10.2f} {'n/a':>10}")
    else:
        print(f"{'Benchmark':<42} {'Time (ms)':>10}")
        print("-" * 54)
        for k, cur_v in current["timings_ms"].items():
            print(f"{k:<42} {cur_v:>10.2f}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--save-baseline", type=Path)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()

    current = run_benchmark()
    if args.save_baseline:
        args.save_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.save_baseline.write_text(json.dumps(current, indent=2), encoding="utf-8")
        print(f"Saved baseline to {args.save_baseline}")
        _print_table(current)
    elif args.compare:
        baseline = json.loads(args.compare.read_text(encoding="utf-8"))
        _print_table(current, baseline)
    else:
        _print_table(current)


if __name__ == "__main__":
    main()
