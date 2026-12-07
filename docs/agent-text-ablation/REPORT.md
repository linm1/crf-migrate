# Agent-facing text audit and ablation: results

Pre-registration: [PREREGISTRATION.md](PREREGISTRATION.md), commit `17df357`, written before any run. Raw scores: [results/](results/). Transcripts and worktrees are outside the repo in `../crfm-eval/`.

## 1. Inventory

Tracked files that agents load or are pointed at, before this change:

| File | Bytes | Loaded by | Claims → disposition |
|---|---|---|---|
| CLAUDE.md | 14,833 | Claude Code (auto) | ~45 claims. **Restates code** (phase table, 4 matcher passes/thresholds, style-mode behaviour, AND-rule semantics, project map, commands, licensing): deleted. **Stale/false**: "12 files, each ≤ ~800 lines" (13 files; matcher.py has 1,510 lines and extractor.py 890): deleted. **Mechanically enforceable**: now tests, see §2. **Judgment**: profile-vs-code, phase invalidation via `ui/components.py`, audit-log entries, `.model_copy`, the FreeText call order, visual PDF check, the Kofax known issue (#9). These were kept in condition B; B failed the prune rule, so they were deleted. |
| AGENTS.md | 1,771 | Codex; Claude via `@` import | graphify usage: cut to a 1-line pointer, per the pre-registered rule for unexercised text. The hooks don't cover `graphify update .`. Design-taste block (a third copy of it): kept as a 2-line pointer. |
| ORCHESTRATOR.md | 13,955 | Nothing auto-loads it | Almost all of it restates code, and it is stale (`/home/user` path, "app.py 195 lines", "182 tests, 93%", a dead branch name, `arrow_geometry.py` missing). The "fragile areas" table is judgment, but every row duplicates code comments or is a bug best filed as an issue. Deleted. |
| .github/agents/code-reviewer.agent.md | 7,511 | VS Code Copilot only | A generic reviewer persona with nothing repo-specific. Not exercised, and it can't usefully shrink to a pointer. Deleted; restore with `git checkout 9890eb5 -- .github/agents/code-reviewer.agent.md`. |
| docs/superpowers/{plans,specs}/…session-resume*.md | 23,809 | Nothing | A plan and spec for a feature that has shipped, so they restate code. Deleted. |
| README.md | 14,280 | Humans | Human documentation, not under test. Unchanged; note its coverage table is stale. |
| .claude/settings.json, .codex/hooks.json | 810 | Hooks | Already mechanical. Kept. |

Skills, cursor rules and the `.agents/` and `.pi/` folders: none exist in the repo.

GEMINI.md (653 B, tracked since `9890eb5`) was a third copy of the taste block. It is now `@AGENTS.md`.

Gitignored local text, which only agents in this working copy see. **Reported, not deleted** (deleting would be permanent; your call): DESIGN.md 17 KB; INSTRUCTION.md 11 KB; PRD 48 KB; docs/unknowns 1.6 MB; docs/wayfinder 690 KB; untracked docs/superpowers 150 KB; graphify-out/GRAPH_REPORT.md 45 KB.

## 2. Converted to checks (commit `7518c95`)

`tests/test_repo_invariants.py`: rule_engine imports no PDF/UI libraries · runtime dependencies locked · no EDC names in `src/` · fuzzy matching uses only `token_sort_ratio` · no `xref_set_key` on `/C` or `/IC` · every written FreeText has no `/IC` or `/CL`, has `/RC`+`/DS`, and has no PyMuPDF font aliases in `/DA` (4 style cases). I mutated each rule once and all 7 mutations were caught. The coverage floor (`fail_under = 94`, measured 94.75%) is enforced by a new CI workflow. Rules that were already covered by `tests/test_writer.py` (`/C` = fill, border `RG` ≠ text color, AP font resources, `/CL` absent from saved bytes) needed no new prose or tests.

## 3. Ablation scorecard

18 runs = 2 tasks × 3 conditions × 3 replicates, using claude-sonnet-5-5 under `claude -p`, with user-level config isolated. Every run passed all hidden probes, the full suite with the coverage gate, and the file-scope check (7/7 automated points). Only the blinded Codex judge (0–3) separated runs.

| Cond | Text | T1 scores | T1 median | T2 scores | T2 median | T1 mean $ / median turns | T2 mean $ / median turns |
|---|---|---|---|---|---|---|---|
| A full | ≈150 KB on disk, 16.6 KB auto-loaded | 9.5, 9.5, 10 | 9.5 | 9.5, 9.5, 9.5 | 9.5 | 0.137 / 10 | 0.125 / 9 |
| B domain | 1.3 KB | 10, 10, 9 | 10.0 | 9.5, 9, 9 | 9.0 | 0.161 / 10 | 0.102 / 9 |
| C minimal | 0.2 KB | 10, 9, 10 | 10.0 | 9.5, 9.5, 9 | 9.5 | 0.207 / 15 | 0.117 / 9 |

**Prune rule:** A vs B: A is −0.5 on T1 and +0.5 on T2; neither reaches the +2 bar, so A is dropped. B vs C: 0 on T1 and −0.5 on T2, so B is dropped. **C ships.**

## 4. Leak audit and what was never opened

- No run opened any file outside its own worktree, apart from the venv's python.
- **Across all 6 condition-A runs, no agent opened any doc**: not ORCHESTRATOR.md, DESIGN.md, INSTRUCTION.md, the PRD, docs/*, taste/, graphify-out/ or README.md. In A, only the auto-loaded CLAUDE.md could have mattered.
- Condition B and C agents found `tests/test_repo_invariants.py` themselves. Three of them (T1_B_3, T1_C_2, T1_C_3) *extended* it with a `note` case. None weakened it.

## 5. Where extra text helped or hurt

- **Helped, but only on cost, which the pre-registration says doesn't decide:** on T1, A's writer prose cut exploration from 15 to 10 median turns and $0.21 to $0.14. Quality was the same, because the FreeText rules are already in `_apply_font_style` and the tests.
- **Hurt:** nowhere measurable. A's lowest T1 scores (9.5) came from narrower tests, not wrong code.
- **Recurring failure mode:** in all conditions the judge flagged T2 regression tests that covered only the empty page and not "a non-empty page keeps the residual reason". The existing `test_c_radius_miss_falls_through_to_unresolved` already pins that, so there's no new test or lint to add.

## 6. Limits

- **Deviation from the pre-registration:** GEMINI.md and `taste/nothing-playground` were already tracked in the eval base (`9890eb5`), so they were present in B and C as well as in A. Claude Code does not auto-load GEMINI.md, and no run in any condition opened either file (§4), so the measured contrast does not change.
- Neither task exercised what B uniquely carried: phase invalidation, audit-log entries, `.model_copy`, and the visual PDF check. Deleting it follows the registered rule, but this eval is not evidence that those rules are useless. If one of them starts getting broken, encode it as a test.
- One model (Sonnet 5.5) and n=3. The automated checks hit a ceiling on both tasks, so this shows the text was *not needed for these tasks*. It does not show the text is never useful.
- The UI-taste pointer, graphify and the Copilot reviewer were not exercised. They were handled by the pre-registered pointer rule.
- Text sizes in the pre-registration (≈1.6 KB / 0.3 KB) were estimates. The actual sizes are 1,337 B / 217 B.
