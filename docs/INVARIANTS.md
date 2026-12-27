# Formal Invariants, Counterexamples, and Bug-History Traceability

Generated on branch `feat/fast-lean-verified` (from `main` @ `9249d9a`).
Verified by [test_formal_invariants.py](../tests/test_formal_invariants.py) (`z3.Solver`) and
[test_bug_regression_properties.py](../tests/test_bug_regression_properties.py) (`hypothesis`).

## 1. Invariants proved on Z3 models (`z3.unsat`)

**Scope.** Each proof is over a hand-written Z3 model of the function, using mathematical reals and integers, not over the Python source. An `unsat` result says the model has the property under its stated assumptions. It does not verify the code, and floating-point rounding is not modelled. A change to production code cannot break a proof by itself; the pytest tests are what exercise the code. In particular:

- I15 assumes `1 <= p <= total`. `render_page_navigator_windowed` enforces that by clamping the stored page.
- I16 puts the positive-size guard into the model; `test_ce01_*` checks that the code has it.
- I18 restates the filter as `matched = (has_nl == cond_ml)`; `test_ce06_*` checks the code.

| ID | Module / Function | Statement | Result |
|----|-------------------|-----------|--------|
| I1 | `arrow_geometry.clamp_to_page` | Containment in `[x0,x1]×[y0,y1]`, idempotence, and global Euclidean optimality | `unsat` (proved) |
| I2 | `arrow_geometry.snap_to_nearest_box_edge` | Global optimality across all 4 edges + boundary idempotence | `unsat` (proved) |
| I3 | `arrow_geometry.relative_offset_on_box` / `apply_offset_to_box` | Exact inverse bijection over `ℝ` for `x1>x0, y1>y0` | `unsat` (proved) |
| I4 | `arrow_geometry.edge_midpoint_from_direction` | Strict exteriority and exact `outward_offset` distance for `outward_offset > 0` | `unsat` (proved) |
| I5 | `arrow_geometry.classify_endpoints` | Totality, head/tail mutual exclusion, line-end conservation, and vertex-swap equivariance | `unsat` (proved) |
| I6 | `arrow_geometry.is_duplicate_arrow` | Reflexivity and symmetry for `tol >= 0` | `unsat` (proved) |
| I7 | `pdf_utils.find_nearest_label` | `vert_dist >= 0`, symmetry, and `vert_dist == 0 <=> interval intersection` | `unsat` (proved) |
| I8 | `matcher._apply_anchor_offset` | Exact width/height and `(dx, dy)` offset vector preservation over `ℝ` | `unsat` (proved) |
| I9 | `matcher._clamp_to_page` | Containment, `0 <= x0 <= x1 <= pw`, `was_adjusted == False <=> already inside` | `unsat` (proved) |
| I10 | `matcher._rect_scale_mismatch` | `not mismatch => sw>0 ∧ sh>0 ∧ tw>0 ∧ th>0` for `0 <= tol < 1` | `unsat` (proved) |
| I11 | `matcher._rects_overlap` | Symmetry and exact separating-axis equivalence | `unsat` (proved) |
| I12 | `extractor._stroke_to_rgb` | CMYK unit-cube closure `[0,1]^4 -> [0,1]^3` | `unsat` (proved) |
| I13 | `matcher._check_dim_guard` | Exact ratio band `[1/thr, thr]` and zero-deviation safety | `unsat` (proved) |
| I14 | `matcher._exact_pass` cluster index | `1 <= min(src_ci, n_tgt) <= n_tgt` for `sci>=1, n_tgt>=1` | `unsat` (proved) |
| I15 | `ui.components.render_page_navigator_windowed` | Window `[win_start, win_end]` covers `p` inside `[1, total]` | `unsat` (proved) |
| I16 | `arrow_geometry.hybrid_endpoint_placement` | Branch A entry implies `sw > 0 ∧ sh > 0` (fixes CE-1) | `unsat` (proved) |
| I17 | `writer._write_rc_ds` / `profile_editor._rgb_to_hex` | Clamped RGB byte mapping lies in `[0, 255]` (fixes CE-5) | `unsat` (proved) |
| I18 | `rule_engine.RuleEngine._matches` | `multi_line` boolean filter soundness for both `True` and `False` (fixes CE-6) | `unsat` (proved) |

## 2. Counterexamples Fixed on This Branch (CE-1 to CE-11)

| ID | Location | Counterexample on `main` | Fix |
|----|----------|--------------------------|-----|
| CE-1 | `src/arrow_geometry.py:hybrid_endpoint_placement` | Zero-width/height `source_box` replaced `0` with `1.0` and divided in `relative_offset_on_box` (`ZeroDivisionError`) | Early-exit to `edge_midpoint_from_direction` when `sw<=0 or sh<=0 or tw<=0 or th<=0` |
| CE-2 | `src/matcher.py:_prox_assign` | Co-located sibling annotations split across different fields when `len(candidate_fields) > n_distinct_rows > 1` | Group by `_assign_row_indices` before claiming fields so siblings stay together |
| CE-3 | `src/matcher.py:_compute_scaled_rect` | `source_dims` with `0` width/height raised `ZeroDivisionError` | Return `list(rect)` unchanged when `source_dims[0] <= 0 or source_dims[1] <= 0` |
| CE-4 | `src/writer.py:write_annotations` | Post-write `/CL` integrity scan checked pre-existing target PDF annotations and raised `RuntimeError` | Record `written_xrefs` from `_write_single_annotation` and verify only written annotations |
| CE-5 | `src/writer.py:_write_rc_ds` | Unclamped RGB hex (`-0.5 -> #-80`, `2.0 -> #1FE`) and quote characters in a font name broke the rich-text style | Clamp RGB to `[0, 255]`; drop `' " ; & < >` from font names and escape `'` in text content |
| CE-6 | `src/rule_engine.py` | `multi_line: false` condition was silently ignored | Check `has_nl != cond.multi_line` whenever `cond.multi_line is not None` |
| CE-7 | `src/rule_engine.py:extract_visit` | Sequential `.replace("{i}", ...)` double-substituted `{2}` inside capture group 1 | Single-pass `_VISIT_GROUP_RE.sub(...)` |
| CE-8 | `src/extractor.py:_nearest_text_block_to_point` | Whitespace-only text block could win nearest-block lookup and return `("", rect)` | Filter `usable = [b for b in blocks if b["text"].strip()]` first |
| CE-9 | `src/csv_handler.py` | `pandas.read_csv` corrupted `"NA"`/`"N/A"`/`"null"` to NaN; empty export crashed on import | Replaced `pandas` with stdlib `csv.DictWriter`/`csv.DictReader` writing headers unconditionally |
| CE-10 | `src/profile_loader.py:_resolve_inheritance` | Empty YAML `meta:` (`None`) raised `AttributeError` | Use `(raw.get("meta") or {}).get("parent")` |
| CE-11 | `src/pdf_utils.py:build_form_clusters_from_toc` | Two bookmarks starting on the same page dropped the first bookmark (`end < start`) | End each cluster at the next later start page; a title repeated on one start page counts once |

## 3. Inherent non-invariants (CE-12 to CE-16; CE-12 to CE-14 synthesized by Z3, CE-15 and CE-16 written by hand)

| ID | Property | Witness / Behavior |
|----|----------|--------------------|
| CE-12 | `is_duplicate_arrow` transitivity | Z3 synthesizes `ax=0, bx=0.75, cx=1.5` (`tol=0.75`): greedy `_dedup_arrows([a,b,c])` keeps 2 arrows while `[b,a,c]` keeps 1 |
| CE-13 | `_rects_highly_overlap` transitivity | Z3 synthesizes 3 coaxial 100×10 strips with `cov>=0.96` adjacent and `<0.96` ends; `_dedup_annotations` uses BFS connected components so output cardinality is order-independent |
| CE-14 | `_clamp_to_page` non-degeneracy | Z3 synthesizes completely off-page rect (`rx0 > pw`): clamps to zero-width segment `x0 == x1 == pw` with `was_adjusted=True` |
| CE-15 | `classify_endpoints` radius enforcement | Function trusts caller's `tail_snap_radius` pre-filtering; distance `999.0` is accepted if passed in |
| CE-16 | Pass C margin guard float tie | Margin guard compares `c[2] == text_sim` (exact float equality); slightly lower-scoring runner-up inside margin relies on the nearer-compatible-label guard rather than margin |

## 4. Bug history to test traceability (39 families: 33 `@given` property tests, 6 fixed cases)

| Prop | Historical Commits | Module / Bug Family |
|------|--------------------|---------------------|
| 1 | `a5c80f4`, `614181b` | Stripped leading/trailing newlines do not trigger `multi_line` |
| 2 | `cf639d5`, `f4f5019` | Bold outranks larger non-bold in `extract_form_name` |
| 3 | `72cca73`, `95d0f4b` | `top_region_fraction` excludes footers |
| 4 | `1e99b7c` | `label_prefix` overrides font size and position |
| 5 | `98e2d1a`, `c039f28`, `beaf116` | Shared `exclude_patterns` across form name and anchor |
| 6 | `ea4e5da`, `0d692ee`, `72cca73` | Tall annotation overlap priority and top-edge tie-break |
| 7 | `37b3b59`, `e568ce9` | `span_inside_annotation` containment vs disjointness |
| 8 | `31880c7` | `_deep_merge` immutability, `_append`/`_replace`, cycle rejection |
| 9 | `9f0a420` | UTF-8 CJK/Unicode round-trip across CSV, Session, Preferences, ProfileLoader |
| 10 | `9ff9a38`, `08c601a`, `e111464` | Exact-rect dedup deterministic priority & warning format |
| 11 | `150f667`, `18817be` | High-overlap dedup collapses near-duplicates, preserves disjoint rects |
| 12 | `c78867b` | Checkbox text excluded from anchor matching |
| 13 | `462ca32`, `3a54306` | RC CSS color & typography last-wins cascade |
| 14 | `5e60ab8`, `dcebb1e` | AP stroke `RG` word-boundary and last-match parsing |
| 15 | `e0a3513` | `is_duplicate_arrow` lockstep `line_ends` check |
| 16 | `2814b48` | Distinct `arrow_id` across distinct PDF `xref`s |
| 17 | `24838b7`, CE-8 | Head snap same-row preference and whitespace skipping |
| 18 | `24838b7` | `_stroke_to_rgb` gray/RGB/CMYK normalization |
| 19 | `5630e2a` | Tight `_CHECKBOX_RE` and `_DATE_RE` priority |
| 20 | `1ad01b9` | `_collect_section_headers` bold/size + exclude filter |
| 21 | `e0fb1f1` | Inline text-field prompt and stub detection |
| 22 | `77320dc`, `3cb6a2a` | Codelist page skip and top-left `form_name` derivation |
| 23 | matcher contract | Conservation of length, order, confidence `[0,1]`, `target_page >= 0` |
| 24 | `c78867b` | Checkbox fields never matched |
| 25 | `ddaf743` | Case-sensitive exact pass vs case-insensitive fuzzy fallback |
| 26 | `200618a` | Same-row field dedup within 5px in `_exact_pass` |
| 27 | `c51935a`, `432f845`, CE-2 | Sibling annotations stay paired when fields outnumber rows |
| 28 | `82004f0`, `bb2037b`, `5dd8789` | Multi-row nearest-field proximity assignment |
| 29 | `333e919`, `63d5879`, `b6428f3`, `fe4040d` | Equal-length cluster-relative page mapping |
| 30 | `1276563`, `7a67d10`, `0006424`, `526ce53` | Anchor offset, OOB clamp, and `_check_dim_guard` |
| 31 | `9cdded2` | `_visit_match` symmetry and `{0.0, 0.5, 1.0}` range |
| 32 | `5534f41` | `target_page` equals matched field page |
| 33 | `f2c7e34`, `d841792` | Duplicate parent `annotation_id` skip reason preserved in QC |
| 34 | `904a05e`, `d3566d8` | Pass A defers on tied in-field blocks |
| 35 | `15f290f`, `0036750`, `4d176e2`, `904a05e`, `2112ab0` | Pass C scale guard, text-less page with fields, empty page reason |
| 36 | `d3566d8` | `position_only` parent matches retain arrows |
| 37 | `3e5b762`, `767d14b`, `ca4f460`, `2f3383c`, `1e83683`, `6ee9160`, `24838b7` | Writer Base-14, `/CL`, `/IC`, `/RC`, `/DS`, and dashed lines |
| 38 | CE-9 | Stdlib CSV round-trip over empty lists and `"NA"`/`"N/A"`/`"null"` |
| 39 | `0691f53`, `2890dc9`, `bf1154d` | `_rgb_to_hex`, `_restore_filter_state`, `breakable_path` |
