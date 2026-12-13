# Implicit Project Invariants Catalog

This catalog records the implicit invariants, safety guards, and known semantic boundaries across CRF-Migrate.

## Status Legend

- `PROVEN (Z3)` — Exhaustively verified over symbolic inputs via `z3.Solver` in `tests/test_invariants_z3.py` (`solver.check() == z3.unsat` on negated property).
- `COUNTEREXAMPLE FIXED (Stage 1)` — Concrete counterexample reproduced and fixed with regression tests in Stage 1 / Workstream 1B.
- `KNOWN BOUNDARY (documented)` — Intentional algorithmic, PDF-spec, or UX boundary preserved by design and documented below.
- `PROPERTY-TESTED (Stage 2)` — Covered by randomized / property-based or parameterized test sweeps.

## Invariants Table

| Module | Location | Invariant / Boundary | Status |
| --- | --- | --- | --- |
| `extractor` | `src/extractor.py:116-123` | Clean-page isolation: `_make_clean_page` strips annotations before reading `text_blocks`, so FreeText annotation text never pollutes `form_name`, `visit`, or `anchor_text`. | `KNOWN BOUNDARY (documented)` |
| `extractor` | `src/extractor.py:277-373` | `_dedup_annotations` collapses exact-rect and high-overlap same-signature groups by `(-len(content), category_priority, record_index)`, preserving original extraction order. | `KNOWN BOUNDARY (documented)` |
| `extractor` | `src/extractor.py:449-502` | `_parse_richtext_typography` XML-unescapes and CSS-unescapes `/RC` `font-family` declarations so quoted font names (e.g. `O'Neil`) survive re-extraction in subsequent migrations. | `COUNTEREXAMPLE FIXED (Stage 1)` |
| `extractor` | `src/extractor.py:727-737` | `_stroke_to_rgb` normalizes 1-channel (gray), 3-channel (RGB), and 4-channel (CMYK) PDF `/C` stroke arrays into a 3-tuple RGB (defaulting to black). | `KNOWN BOUNDARY (documented)` |
| `extractor` | `src/extractor.py:751-787` | `_dedup_arrows` uses greedy document-order selection with `is_duplicate_arrow` (`L_inf <= vertex_tolerance_pt`), which is order-dependent and non-transitive. | `KNOWN BOUNDARY (documented)` |
| `field_parser` | `src/field_parser.py:114-120` | Page `form_name` on extracted `FieldRecord`s is derived from the topmost-leftmost record (`min y0`, then `min x0`) on that page. | `KNOWN BOUNDARY (documented)` |
| `field_parser` | `src/field_parser.py:132-136` | Codelist lookup pages matching `_CODELIST_PAGE_RE` in the top region are discarded (`return []`). | `KNOWN BOUNDARY (documented)` |
| `field_parser` | `src/field_parser.py:153-165` | Field marker classification priority is strictly `date_field > checkbox > text_field` so date placeholders are never downgraded to plain text fields. | `KNOWN BOUNDARY (documented)` |
| `rule_engine` | `src/rule_engine.py:34-46` | `RuleEngine.classify` evaluates `classification_rules` in profile order (first match wins), falling back to `"sdtm_mapping"`. | `KNOWN BOUNDARY (documented)` |
| `rule_engine` | `src/rule_engine.py:167-200` | `_evaluate_conditions` applies conjunctive (AND) semantics across all non-`None` condition fields on `RuleCondition`. | `KNOWN BOUNDARY (documented)` |
| `profile_loader` | `src/profile_loader.py:38-58` | `_resolve_inheritance` rejects circular inheritance via `visited` tracking and merges parent into child immutably via `_deep_merge` (supporting `_append` / `_replace` list directives). | `KNOWN BOUNDARY (documented)` |
| `matcher` | `src/matcher.py:166-193` | `_shift_interval` / `_clamp_to_page`: shifts OOB rects back into `[0, page_w] x [0, page_h]`, preserving `(w, h)` whenever fitting and avoiding zero-width/zero-height collapse. | `COUNTEREXAMPLE FIXED (Stage 1)` / `PROVEN (Z3)` |
| `matcher` | `src/matcher.py:156-163`, `255-273`, `1145-1196` | `place_annotation` unifies anchor-offset, OOB peer fallback (preserving source `annot_rect` dimensions when finite 4-coord), and dimension guard across all matching passes and manual re-pair; `apply_manual_match` preserves `placement_adjusted`. | `COUNTEREXAMPLE FIXED (Stage 1)` |
| `matcher` | `src/matcher.py:309-436` | `_bipartite_assign` computes deterministic optimal 1-to-1 assignment above `threshold_pct` via connected-component pure-NumPy Hungarian solver (`_exact_max_weight_assignment`), eliminating `scipy`/greedy environment divergence. | `COUNTEREXAMPLE FIXED (Stage 1)` |
| `matcher` | `src/matcher.py:1079-1142` | `match_annotations` validates unique `annotation.id`s (raising `ValueError` on duplicates) and preserves input annotation cardinality (`len(results) == len(annotations)`) and ordering across all 4 passes. | `COUNTEREXAMPLE FIXED (Stage 1)` |
| `matcher` | `src/matcher.py:156-163`, `1263-1280`, `1551-1556` | `_rect_scale_mismatch` returns `True` for non-4, non-finite, or `sw <= 0` / `sh <= 0` rects (Z3-proven positive-dim iff), and `resolve_arrows` skips invalid `parent_match.target_rect` via `_is_valid_rect` so Phase 4 cannot crash before `write_annotations`. | `COUNTEREXAMPLE FIXED (Stage 1)` / `PROVEN (Z3)` |
| `arrow_geometry` | `src/arrow_geometry.py:32-63` | `snap_to_nearest_box_edge` returns a point on one of the 4 box edges, minimizes squared Euclidean distance among all 4 edge projections, and is idempotent (`x0 <= x1, y0 <= y1`). | `PROVEN (Z3)` |
| `arrow_geometry` | `src/arrow_geometry.py:70-96` | `apply_offset_to_box(relative_offset_on_box(p, b), b) == p` exact round-trip inverse for all `x1 > x0, y1 > y0`. | `PROVEN (Z3)` |
| `arrow_geometry` | `src/arrow_geometry.py:103-158` | `edge_midpoint_from_direction` returns a point strictly outside `target_box` on the edge facing `other_endpoint` (`x1 > x0, y1 > y0, outward_offset > 0`). | `PROVEN (Z3)` |
| `arrow_geometry` | `src/arrow_geometry.py:165-210` | `hybrid_endpoint_placement` enforces `sw > 0 and sh > 0 and tw > 0 and th > 0` before Branch A division, eliminating `ZeroDivisionError` on zero-width/zero-height/inverted boxes (`size_ok => positive dims`). | `COUNTEREXAMPLE FIXED (Stage 1)` / `PROVEN (Z3)` |
| `arrow_geometry` | `src/arrow_geometry.py:277-369` | `classify_endpoints` is total (`skip_reason is None <=> {head_index, tail_index} == {0, 1}`) and swap-equivariant under `(le0, v0) <-> (le1, v1)`. | `PROVEN (Z3)` |
| `writer` | `src/writer.py:136-186` | `_is_valid_rect` skips degenerate (zero-width/zero-height), inverted, short, NaN, and Inf `target_rect` values before PyMuPDF, recording `annotation_id` in `skipped` and `invalid_rect_ids` without crashing. | `COUNTEREXAMPLE FIXED (Stage 1)` |
| `writer` | `src/writer.py:146-237` | QC count conservation: `written + skipped == total_matches` and `len(invalid_rect_ids) <= skipped` across all 5 write/skip/invalid-rect branches (inductively proven for all `n >= 0`). | `PROVEN (Z3)` |
| `writer` | `src/writer.py:82-90`, `324-377` | `_xml_escape` escapes `&<>"'`, `_css_single_quoted_escape` preserves quoted font names (e.g. `O'Neil`) in both `/RC` and `/DS`, `_build_rc` clamps RGB channels to `[0, 255]`, and `_clamp_rgb` clamps color tuples before PyMuPDF calls. | `COUNTEREXAMPLE FIXED (Stage 1)` |
| `writer` | `src/writer.py:421-466` | `_write_single_annotation` preserves the mandatory 5-call PyMuPDF/Kofax order (`update` -> `_patch_ap_border_color` -> `_apply_font_style` -> `_strip_cl` -> unconditional `_write_rc_ds`), never writes `/C` or `/IC` via `xref_set_key`, and saves with `garbage=4, deflate=True`. | `KNOWN BOUNDARY (documented)` |
| `csv_handler` | `src/csv_handler.py:51-108`, `209-246` | CSV import never deletes missing existing records automatically (returns them in `flagged_deletion_ids` / `flagged_annotation_ids`) and migrates legacy statuses (`rejected` -> `re-pairing`, `modified` -> `approved`). | `KNOWN BOUNDARY (documented)` |
| `session` | `src/session.py:14-18`, `70-103` | Workspaces are isolated under `session_%Y%m%d_%H%M%S` (1-second naming granularity); `save_arrows` and `save_arrow_matches` overwrite unconditionally (including empty lists) to prevent stale artifacts. | `KNOWN BOUNDARY (documented)` |
| `ui` | `ui/phase3_review.py:59-65`, `src/matcher.py:309-320` | `_compute_predicted_confidence` delegates directly to `compute_fuzzy_score` (case-insensitive `token_sort_ratio + visit_boost`), eliminating UI/matcher confidence drift. | `COUNTEREXAMPLE FIXED (Stage 1)` |
| `ui` | `ui/phase3_review.py:432-528`, `ui/phase4_review.py:101-125`, `ui/components.py:477-489` | `_confirm_repair` preserves `placement_adjusted` from `place_annotation`, calls `invalidate_phases([4])` (clearing `output_pdf_path`, `qc_report`, `arrow_matches`), and Phase 4 resolves arrows at Generate time against the latest approved `matches`. | `COUNTEREXAMPLE FIXED (Stage 1)` / `KNOWN BOUNDARY (documented)` |

## Notes on Known Boundaries

### 1. `_dedup_arrows` Greedy Document-Order & Non-Transitivity (`src/extractor.py:751-787`)
`is_duplicate_arrow` tests per-coordinate proximity (`|x1 - x2| <= tol` and `|y1 - y2| <= tol`), which is reflexive and symmetric on equal-tol pairs, **not** transitive. For three connectors `A`, `B`, `C` spaced at `0.6pt` intervals with `tol = 0.75pt`:
- `A` and `B` match (`0.6 <= 0.75`); `B` and `C` match (`0.6 <= 0.75`); `A` and `C` do **not** match (`1.2 > 0.75`).
- Input `[A, B, C]` keeps `[A, C]` (drops `B`), whereas input `[B, A, C]` keeps `[B]` (drops `A` and `C`).
Preserving greedy document-order selection keeps the first PDF overlay annotation deterministically without introducing cluster-merging ambiguity.

### 2. FreeText `/CL`, `/C`, `/RC`, `/DS` & Base-14 Font Invariants (`src/writer.py:421-466`)
Enforced automatically by `tests/test_guardrails.py`:
- `src/` and `ui/` may only import stdlib and `ALLOWED_THIRD_PARTY` (`z3` is restricted to `tests/`).
- `src/arrow_geometry.py` remains pure Python with zero `fitz` or `streamlit` imports.
- `_write_single_annotation` never sets `/C` or `/IC` via `xref_set_key` (PyMuPDF FreeText `/C` is fill color, border stroke lives in the AP stream `RG` operator), strips `/CL` before `_write_rc_ds`, and writes `/RC` + `/DS` unconditionally.

### 3. Text Encoding Discipline (`tests/test_text_encoding.py`)
All Python text-mode file I/O (`open`, `read_text`, `write_text`) must pass `encoding="utf-8"` explicitly so Windows locale codepages (e.g. `cp1252` / `cp950`) never fail on non-ASCII profile or annotation text.
