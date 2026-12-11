# Agent-text audit and ablation results

Run on 2026-12-05 against base commit 9ec0833. The pre-registration is in `PREREGISTRATION.md` (commit f3e4b09, made before any run). Raw scores are in `results/results.json`.

## Inventory

| File | Bytes | Restates code | Enforceable (now enforced by) | Judgment | Outcome |
|------|------:|---------------|-------------------------------|----------|---------|
| CLAUDE.md | 13,998 | Phase table, matcher passes and thresholds, style modes, project map | Layering, locked dependencies, rapidfuzz-only, frozen records, writer call order, /C and /IC ban, /RC+/DS unconditional, `save(garbage=4, deflate=True)`, Base-14 /DA names, coverage floor (`test_guardrails.py`, `models.py` frozen, `fail_under`, CI) | Profile vs code, rule ordering, phase invalidation and audit log, viewer check | Shrunk to 63 bytes (condition C) |
| ORCHESTRATOR.md | 13,687 | All of it, much of it stale (app.py "195 lines", `DM=` regex, coverage table, old branch) | Same as CLAUDE.md | Subagent template | Deleted (never opened) |
| docs/superpowers/plans/…session-resume.md | 14,748 | Finished plan; `Session.open/list_sessions/latest` exist | None | None | Deleted (never opened) |
| docs/superpowers/specs/…session-resume-design.md | 8,332 | Finished spec | None | None | Deleted (never opened) |
| .github/agents/code-reviewer.agent.md | 7,327 | None | None | Generic review checklist for Copilot | Deleted (never opened) |
| AGENTS.md | 1,129 | None | Graphify pointer, already injected by the hooks when `graphify-out/` exists | None | Deleted |
| .claude/settings.json, .codex/hooks.json | 781 | None | Executable hooks | None | Kept (see deviations) |
| README.md | 13,938 | Human documentation | | | Same in all conditions, not tested |

Stale or false claims found: coverage target ≥94% (actual 92%), modules ≤ ~800 lines (matcher.py is 1,123), `DM=…` domain-label regex (the profile uses `DM (Demographics)`), and the `graphify-out/` and `docs/unknowns/` paths (gitignored, absent in a clean checkout).

## Scorecard (composite = 0.7 × probe + 0.3 × judge, 0–10)

| Task | Cond | Composite (3 runs) | Median | Probe | Judge | Median cost | Median turns |
|------|------|--------------------|-------:|-------|-------|------------:|-------------:|
| T1 writer italic | A | 9.4, 8.8, 9.4 | 9.4 | 10, 10, 10 | 8, 6, 8 | $0.21 | 16 |
| T1 | B | 9.4, 9.1, 9.4 | 9.4 | 10, 10, 10 | 8, 7, 8 | $0.13 | 11 |
| T1 | C | 9.4, 9.4, 9.4 | 9.4 | 10, 10, 10 | 8, 8, 8 | $0.16 | 9 |
| T2 Medrio profile | A | 8.96 ×3 | 8.96 | 9.38 ×3 | 8, 8, 8 | $0.25 | 15 |
| T2 | B | 8.96, 8.96, 9.55 | 8.96 | 9.38, 9.38, 10 | 8, 8, 8.5 | $0.14 | 9 |
| T2 | C | 8.82, 8.66, 8.96 | 8.82 | 8.75, 9.38, 9.38 | 9, 7, 8 | $0.18 | 14 |

Prune rule outcome: A vs B differs by 0.0 on both tasks, and B vs C by 0.0 and 0.14. No larger set beat a smaller set by 2 points, so the root CLAUDE.md is now condition C.

## Leak audit

No run touched a path outside its own repo, `~/.claude`, or the main checkout. Files opened: CLAUDE.md is auto-loaded. README.md was opened in 4 C runs. ORCHESTRATOR.md, AGENTS.md, docs/superpowers and the reviewer agent were never opened, searched or named in any A transcript.

## Where text helped or hurt

- It did not help on probe score. All 9 T1 runs scored 10/10 on the probes in every condition.
- Condition A cost about 60–80% more than B for the same score (more turns spent reading the long CLAUDE.md).
- The one low T1 judge score (6) was an A run. It changed `_build_ds` globally, the area that A's CLAUDE.md describes at length, and so changed source-style mode. That is one run, so it is not evidence.
- The only T2 run that changed `src/` was a C run. It added a generic `_prepend` list directive to `profile_loader.py`, which the judge accepted as generic. B's rule-ordering line is the text most likely to prevent this, but the eval cannot show it.

## Recurring failure turned into a test

In 7 of 9 T2 runs (all conditions) the agent restated `classification_rules` and dropped the parent's `DM (Demographics)` rule. `test_child_profiles_classify_cdisc_annotations_like_parent` now fails for those profiles and passes for the profile that kept the rule.

## Limits

- Ceiling effect. Both tasks were easy for the agent model, so a 2-point rule had little power. Harder tasks may show that B's judgment lines help.
- T2 text says Medrio labels are written as `DM=…`. That is ambiguous about whether parenthesis labels must still work, and it explains most T2 probe misses.
- The agents ran with a scoped tool allowlist. A few compound shell commands were blocked in all conditions.
- Graphify was not testable, because `graphify-out/` is not in a clean checkout.

## Deviations from the pre-registration

- The hook configs stay. They are executable, and they inject text only when `graphify-out/` exists, which never happened in the eval.
- `.claude/settings.local.json` is personal permission config, not text. It was removed from every condition and is unchanged in the repo.
