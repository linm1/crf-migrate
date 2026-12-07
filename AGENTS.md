# CRF-Migrate

SDTM annotation migration between aCRF PDF versions (Streamlit app `app.py`, pipeline in `src/`).

Verify every change with `pytest --cov=src`; `tests/test_repo_invariants.py` encodes the repo's rules.

UI work: follow the design canvas `taste/nothing-playground/index.html` (copy its `:root`, obey its Rules and Avoid; it overrides DESIGN.md). Never use the source's name, logo, words or pictures.

`graphify-out/` (local, if present): use `graphify query`; run `graphify update .` after code changes.

Code review (VS Code Copilot): `.github/agents/code-reviewer.agent.md`.
