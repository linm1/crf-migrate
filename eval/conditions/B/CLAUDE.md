# CLAUDE.md

CRF-Migrate copies SDTM annotations from a source aCRF PDF to a new blank CRF: extract (`src/extractor.py`), parse target fields (`src/field_parser.py`), match (`src/matcher.py`), write (`src/writer.py`). Setup: `pip install -e ".[dev]"`. Test: `pytest`. `tests/test_guardrails.py` enforces layering, the locked dependency set and the PyMuPDF FreeText write sequence.

- Put behaviour that differs between EDCs (classification patterns, visit names, form-title rules, domain codes, thresholds, styles) in `profiles/*.yaml`, not in `src/`. A new EDC profile sets `meta.parent: cdisc_standard` and overrides only what differs. A list override replaces the parent list; `{_append: [...]}` extends it.
- Classification rules are first-match-wins. Conditions in one rule AND together; write two rules for OR. Keep the `fallback: true` rule last, so a rule appended after it never fires.
- A UI edit to phase N must clear later phases with `invalidate_phases()` in `ui/components.py` and record the action with `Session.log_action()`.
- In `src/writer.py`, write font names to `/DA` and the AP stream as Base-14 names (`Helvetica-Bold`), never PyMuPDF aliases (`hebo`). Kofax reads weight and style from `/RC`, so pass the real bold and italic flags to `_write_rc_ds()`.
- Unit tests cannot catch viewer rendering. After a change to the PDF write path, open the output in a viewer and move or resize an annotation.
