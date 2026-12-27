# CLAUDE.md

Setup: `pip install -e ".[dev]"`. Test: `pytest`.

`docs/guide.html` is the visual guide for users. Update it in the same PR as any change to the app: review the prose, screenshots, feature list and "What changed" section by hand so every claim matches the code or a real run. `tests/test_guide.py` catches unupdated source fingerprints, missing or removed UI control labels, broken feature links (<80% visualised), and remote assets, and prints the fingerprints to paste. Paste them last, after checking the changed code against the page.
