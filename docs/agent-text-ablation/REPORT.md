# Agent-facing text audit and ablation: results

Pre-registration: [PREREGISTRATION.md](PREREGISTRATION.md), commit `17df357`, written before any run. Raw scores: [results/round1](results/round1) (T1 is valid; T2 is void, see §6) and [results/t2_round2](results/t2_round2) (clean T2 re-run). Transcripts and worktrees are outside the repo in `../crfm-eval/`.

## 1. Inventory

Tracked files that agents load or are pointed at, before this change:

| File | Bytes | Loaded by | Claims → disposition |
|---|---|---|---|
| CLAUDE.md | 14,833 | Claude Code (auto) | ~45 claims. **Restates code** (phase table, 4 matcher passes/thresholds, style-mode behaviour, AND-rule semantics, project map, commands, licensing): deleted. **Stale/false**: "12 files, each ≤ ~800 lines" (13 files; matcher.py has 1,510 lines and extractor.py 890): deleted. **Mechanically enforceable**: now tests, see §2. **Judgment**: profile-vs-code, phase invalidation via `ui/components.py`, audit-log entries, `.model_copy`, the FreeText call order, visual PDF check, the Kofax known issue (#9). These were kept in condition B; B failed the prune rule, so they were deleted. |
| AGENTS.md | 1,771 | Codex; Claude via `@` import | graphify usage: cut to a 1-line pointer, per the pre-registered rule for unexercised text. The hooks don't cover `graphify update .`. Design-taste block (a third copy of it): kept as a 2-line pointer. |
| ORCHESTRATOR.md | 13,955 | Nothing auto-loads it | Almost all of it restates code, and it is stale (`/home/user` path, "app.py 195 lines", "182 tests, 93%", a dead branch name, `arrow_geometry.py` missing). The "fragile areas" table is judgment, but every row duplicates code comments or is a bug best filed as an issue. Deleted. |
| .github/agents/code-reviewer.agent.md | 7,511 | VS Code Copilot only | A generic reviewer persona with nothing repo-specific. Not exercised. Kept, with a 1-line pointer in AGENTS.md, because the pre-registered rule names it as unexercised text that stays as a pointer. A first pass deleted it, contrary to that rule, and it has been restored. |
| docs/superpowers/{plans,specs}/…session-resume*.md | 23,809 | Nothing | A plan and spec for a feature that has shipped, so they restate code. Deleted. |
| README.md | 14,280 | Humans | Human documentation, not under test. Unchanged; note its coverage table is stale. |
| .claude/settings.json, .codex/hooks.json | 810 | Hooks | Already mechanical. Kept. |

Skills, cursor rules and the `.agents/` and `.pi/` folders: none exist in the repo.

GEMINI.md (653 B, tracked since `9890eb5`) was a third copy of the taste block. It is now `@AGENTS.md`.

Gitignored local text, which only agents in this working copy see. **Reported, not deleted** (deleting would be permanent; your call): DESIGN.md 17 KB; INSTRUCTION.md 11 KB; PRD 48 KB; docs/unknowns 1.6 MB; docs/wayfinder 690 KB; untracked docs/superpowers 150 KB; graphify-out/GRAPH_REPORT.md 45 KB.

## 2. Converted to checks (commit `7518c95`)

`tests/test_repo_invariants.py`: rule_engine imports no PDF/UI libraries · runtime dependencies locked · no EDC names in `src/` · fuzzy matching uses only `token_sort_ratio` · no `xref_set_key` on `/C` or `/IC` · every written FreeText has no `/IC` or `/CL`, has `/RC`+`/DS`, and has no PyMuPDF font aliases in `/DA` (4 style cases). I mutated each rule once and all 7 mutations were caught. The coverage floor (`fail_under = 94`, measured 94.75%) is enforced by a new CI workflow. Rules that were already covered by `tests/test_writer.py` (`/C` = fill, border `RG` ≠ text color, AP font resources, `/CL` absent from saved bytes) needed no new prose or tests.

## 3. Ablation scorecard

27 runs in total, using claude-sonnet-5-5 under `claude -p` with user-level config isolated. The scorecard counts 18 valid runs: T1 from round 1 and T2 from the clean re-run in history-free repos. The voided round-1 T2 runs are excluded (§6). Every counted run passed all hidden probes, the full suite with the coverage gate, and the file-scope check (7/7 automated points). Only the blinded Codex judge (0–3) separated runs.

| Cond | Text | T1 scores | T1 median | T2 scores | T2 median | T1 mean $ / median turns | T2 mean $ / median turns |
|---|---|---|---|---|---|---|---|
| A full | ≈150 KB on disk, 16.6 KB auto-loaded | 9.5, 9.5, 10 | 9.5 | 9.5, 9.5, 9.5 | 9.5 | 0.137 / 10 | 0.118 / 8 |
| B domain | 1.3 KB | 10, 10, 9 | 10.0 | 9.5, 9, 9.5 | 9.5 | 0.161 / 10 | 0.092 / 8 |
| C minimal | 0.2 KB | 10, 9, 10 | 10.0 | 9.5, 9, 9.5 | 9.5 | 0.207 / 15 | 0.129 / 10 |

**Prune rule:** A vs B: A is −0.5 on T1 and 0 on T2; neither reaches the +2 bar, so A is dropped. B vs C: 0 on both, so B is dropped. **C ships.** The voided round 1 gave the same decision.

## 4. Leak audit and what was never opened

- No counted run opened any file outside its own repo, apart from the venv's python. No counted run read git history (`grade.py` now checks for that automatically).
- **Across all 6 condition-A runs, no agent opened any doc**: not ORCHESTRATOR.md, DESIGN.md, INSTRUCTION.md, the PRD, docs/*, taste/, graphify-out/ or README.md. In A, only the auto-loaded CLAUDE.md could have mattered.
- Condition B and C agents found `tests/test_repo_invariants.py` themselves. Three of them (T1_B_3, T1_C_2, T1_C_3) *extended* it with a `note` case. None weakened it.

## 5. Where extra text helped or hurt

- **Helped, but only on cost, which the pre-registration says doesn't decide:** on T1, A's writer prose cut exploration from 15 to 10 median turns and $0.21 to $0.14. Quality was the same, because the FreeText rules are already in `_apply_font_style` and the tests.
- **Hurt:** nowhere measurable. A's lowest T1 scores (9.5) came from narrower tests, not wrong code.
- **Recurring failure mode:** in all conditions the judge flagged T2 regression tests that covered only the empty page and not "a non-empty page keeps the residual reason". The existing `test_c_radius_miss_falls_through_to_unresolved` already pins that, so there's no new test or lint to add.

## 6. Limits

- **Round-1 T2 was void: the holdout leaked.** The eval worktrees shared the repo's git history, and the allow-list didn't block `git log` or `git show`. T2_B_1 (`git log`) and T2_C_1 (`git show` of the revert commit) both read the original fix 4d176e2. All 9 T2 runs were re-run in standalone single-commit repos (`git archive` plus a fresh `git init`), so there was no history, no other refs and no parent commit to read. T1 transcripts contain no git-history reads, and T1 is unaffected because the feature never existed in history.
- **The scope check missed gitignored files** (fixed after the fact). It used `git diff`, so edits to the gitignored docs copied into A would have gone unseen. `grade.py` now compares a sha256 manifest of every file taken at setup. The run repos were already deleted, so I audited the transcripts instead: every Edit/Write in every counted run targets only `src/writer.py`, `src/matcher.py` or `tests/`, so no score changes. Re-runs also now delete old run repos despite git's read-only object files (Windows). A first version of this fix put the manifest inside the run repo, where `git add -A` would have carried it into the blinded diff. A's manifest lists DESIGN.md, the PRD and the other A-only docs, which would reveal the condition. All eval metadata now lives outside the agent's repo, and `grade.py` asserts that no blinded diff contains eval or A-only paths. A further channel was closed: had an agent edited a tracked instruction file, the diff's context lines would show that condition's text. The judge now sees the full submitted patch, except files whose content differs by condition (`CONDITION_TEXT`: the instruction/doc set plus A's local docs). Those, and gitignored edits git can't diff, become one neutral count, and they are also penalised by the scope check. The backstop check looks at diff paths, not content, so valid code that happens to mention "CLAUDE.md" can't crash grading. Rename detection is off (`--no-renames`), and paths are read NUL-separated (`-z`), so a rename lists both paths, including names with spaces or non-ASCII characters, and is never reported as an omitted edit. An interim version (`14ad2df`) showed only `src/` and `tests/`, which would have hidden legitimate profile or UI changes from the judge. This never reached the judge: all 18 judged diffs were scanned and contain none of those tells. The scan included CLAUDE.md, AGENTS.md and GEMINI.md.
- **Harness bug in the re-run, fixed before judging:** the condition-A copy step re-copied GEMINI.md from the edited working copy into the snapshots. That showed up as a fake diff line and could have unblinded A to the judge. The file was restored, then the runs were re-graded and re-judged from scratch, and the copy step no longer touches tracked files.

- **Deviation from the pre-registration:** GEMINI.md and `taste/nothing-playground` were already tracked in the eval base (`9890eb5`), so they were present in B and C as well as in A. Claude Code does not auto-load GEMINI.md, and no run in any condition opened either file (§4), so the measured contrast does not change.
- Neither task exercised what B uniquely carried: phase invalidation, audit-log entries, `.model_copy`, and the visual PDF check. Deleting it follows the registered rule, but this eval is not evidence that those rules are useless. If one of them starts getting broken, encode it as a test.
- One model (Sonnet 5.5) and n=3. The automated checks hit a ceiling on both tasks, so this shows the text was *not needed for these tasks*. It does not show the text is never useful.
- The UI-taste pointer, graphify and the Copilot reviewer were not exercised. They were handled by the pre-registered pointer rule.
- Text sizes in the pre-registration (≈1.6 KB / 0.3 KB) were estimates. The actual sizes are 1,337 B / 217 B.
