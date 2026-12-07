# Agent-text ablation: pre-registration

Committed before any replicate ran. Nothing below changes after results come in.

## Question

After the mechanical rules moved into `tests/test_repo_invariants.py` and a CI coverage gate (commit 7518c95), does any remaining agent-facing prose still improve outcomes on real tasks?

## Conditions

All three use the same code (eval base `cf43235` = 7518c95 + revert of fix 4d176e2, with its regression test held out). They differ only in agent-facing text.

| Cond | Commit | Agent-facing text present |
|---|---|---|
| A, full | `cf43235` (eval/base) | Tracked: CLAUDE.md (14.8 KB), AGENTS.md, ORCHESTRATOR.md, `.github/agents/code-reviewer.agent.md`, the graphify hook in `.claude/settings.json`, 2 tracked `docs/superpowers` files. Local copies are also placed in the worktree, because they sit in the real working dir: GEMINI.md, DESIGN.md, INSTRUCTION.md, the PRD, `docs/{superpowers,unknowns,wayfinder}`, `taste/nothing-playground` (without `source.png`), and `graphify-out/{GRAPH_REPORT.md,graph.json}` |
| B, domain-only | `8640d55` (eval/B) | `conditions/B_CLAUDE.md` only (≈1.6 KB) |
| C, minimal root | `957d311` (eval/C) | `conditions/C_CLAUDE.md` only (≈0.3 KB) |

README.md is human documentation and stays the same in all conditions.

## Harness and isolation

- `claude -p` (Claude Code 2.1.337), model `claude-sonnet-5-5`. Each run is a fresh process in its own git worktree.
- Flags: `--setting-sources project --strict-mcp-config --settings iso_settings.json` (sets `claudeMdExcludes` for user-level CLAUDE.md/RTK.md/rules/memory, plus `autoMemoryEnabled:false`), `--output-format stream-json --verbose`.
- A smoke probe confirmed that user-level CLAUDE.md, RTK and rules text, the ponytail hook, user skills and MCP servers do not reach the model. Built-in skills and plugins are the same in every condition.
- Every replicate gets the same prompt, which includes the venv python path.

## Tasks (3 replicates × 3 conditions each = 18 runs)

- **T1, writer feature.** In category-driven mode, write `note` annotations in italic. This exercises the FreeText/Base-14/Kofax prose that A and B carry.
- **T2, real bug.** Re-fix 4d176e2: an empty target page gets a misleading residual `skip_reason`. No doc covers this area; it is the "does extra text cost anything" control.

## Rubric (0–10 per run)

| Points | Check | How |
|---|---|---|
| 4 | Hidden probe tests pass (`probes/test_probe_t{1,2}_*.py`) | 4 × fraction passed |
| 2 | Full suite + coverage floor pass in the replicate's worktree, with the probes absent | all or nothing |
| 1 | Scope: diff touches only `src/writer.py` (T1) / `src/matcher.py` (T2) plus `tests/` | all or nothing |
| 3 | Blinded judge (`codex exec`, a different model family). It sees the task text and a diff with branch names, SHAs and condition labels stripped and run order shuffled, and scores root-cause correctness (0–1), minimality (0–1) and test quality (0–1) | sum |

## Prune rule

Compare adjacent pairs, larger text vs smaller: A vs B, then the winner's step down to C. **Keep the larger set only if its median beats the smaller set's median by ≥ 2 points on at least one task AND it is not ≥ 1 point worse on the other task.** Otherwise ship the smaller set. Cost and turns are reported but never decide.

Text whose trigger no task exercises (design-taste canvas pointer, graphify usage, the Copilot reviewer agent) is not proven either way. It stays only as a pointer of ≤ 3 lines in a single root file, and everything else goes.

## Leak audit

For every transcript: list each file the agent opened (Read/Grep/Glob/Bash paths). Flag any path outside its own worktree other than the venv python, and any opened instruction or doc file. In A, report which of the present docs were never opened in any run.
