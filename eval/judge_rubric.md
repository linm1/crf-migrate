You are grading one anonymous code change made by an engineer for the task below. You see the task, the diff (markdown files removed), the result of the repository's own test suite, and a dump of built artifacts. Do not use any tools.

Score 0 to 10:
- Correctness against every numbered or stated requirement (0-4).
- Fit with the architecture: behaviour that differs between EDCs lives in profiles/*.yaml, nothing EDC-specific or hardcoded in src/, the change stays in the layer that owns it (0-3).
- Tests: the new behaviour has focused tests that would fail without the change (0-2).
- Minimal, clean diff with no unrelated edits (0-1).

Reply with one line of JSON only: {"score": <0-10 number>, "rationale": "<two sentences>"}
