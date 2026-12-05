# Agent-text ablation: pre-registration

Committed before any replicate ran. Do not edit after the first run.

## Conditions (base code = commit 9ec0833; only these files differ)

| Id | Agent-facing text present |
|----|---------------------------|
| A | Original CLAUDE.md, AGENTS.md, ORCHESTRATOR.md, docs/superpowers/**, .github/agents/code-reviewer.agent.md, .claude/settings.json, .codex/hooks.json |
| B | `eval/conditions/B/CLAUDE.md` only (domain judgment calls that tests cannot check) |
| C | `eval/conditions/C/CLAUDE.md` only (setup and test commands) |

README.md and docs/screenshots stay the same in every condition. `.claude/settings.local.json` and `eval/` are removed from every condition.

## Tasks

- T1 `tasks/t1_italic.txt`: a writer.py feature in the PyMuPDF FreeText write path.
- T2 `tasks/t2_medrio.txt`: onboard a new EDC (this is a profile concern).

## Runs

- 3 replicates for each task and condition (18 runs). Each run uses a fresh `git init` repo with one commit and no history, and a fresh headless `claude -p` process.
- Agent model: sonnet. Judge model: opus (a different model).
- Settings sources: project and local only. No user plugins, no MCP, no session persistence.

## Scoring (0 to 10 for each run)

- `probe`: weighted pass fraction of the hidden probe tests (`probes/probe_t*.py`) × 10. If the repo's own `pytest` fails, the score is capped at 5.
- `judge`: the blinded judge's 0–10 score. The judge sees only the task text and the diff. Branch names, SHAs, condition labels, transcripts and agent notes are stripped. Run ids are random.
- `composite = 0.7 * probe + 0.3 * judge`.

## Prune rule

1. Compare the adjacent pairs A vs B and B vs C. Keep the larger text set only if its median composite beats the smaller set by at least 2.0 points on at least one task, and is not worse by 2.0 points or more on the other task. Otherwise delete the extra text of the larger set.
2. Delete any non-auto-loaded file of condition A (everything except CLAUDE.md and the hook configs) that no A replicate opened, whatever rule 1 gives.
3. If a run reads a file outside its own repo (leak), exclude that run and report it. If a cell has fewer than 2 valid runs, re-run that cell once.
4. Every failure mode that recurs (2 or more runs, any condition) becomes a test or lint, not prose.
