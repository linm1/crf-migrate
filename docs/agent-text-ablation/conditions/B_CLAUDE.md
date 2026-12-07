# CRF-Migrate

SDTM annotation migration between aCRF PDF versions. Pipeline: `src/extractor.py` → `src/field_parser.py` → `src/matcher.py` → `src/writer.py`; each phase writes a JSON artifact into the session dir (`src/session.py`). Streamlit UI in `app.py` + `ui/`.

Verify with `pytest --cov=src`. `tests/test_repo_invariants.py` and the coverage floor enforce the mechanical rules; this file holds only what tests can't check.

- Behaviour that differs between EDCs (classification patterns, visit/form names, thresholds, styles, domain codes) is a `profiles/*.yaml` change, not code. Schema: `src/profile_models.py`.
- Editing a phase must invalidate downstream artifacts: reuse the invalidation in `ui/components.py`.
- A new user-initiated action gets an `audit_log.json` entry via `src/session.py`.
- Derive records with `.model_copy(update=...)` instead of mutating them; the audit log and phase invalidation rely on it.
- FreeText writing in `src/writer.py` is order-sensitive: `update()` → `_patch_ap_border_color` → `_apply_font_style` → `_strip_cl` → `_write_rc_ds`. Read those docstrings before touching the sequence. Tests can't see viewer rendering, so open a written PDF in Acrobat/Kofax after any change there.
- Known open issue: resizing in Kofax turns the border color into the text color (GitHub #9).
