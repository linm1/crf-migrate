#!/usr/bin/env bash
# Usage: run_replicate.sh <task:t1|t2> <condition:A|B|C> <runs_root> <keyfile>
# Builds a history-free repo for one condition and runs one headless agent in it.
set -euo pipefail
task=$1 cond=$2 root=$3 key=$4
EVAL=$(cd "$(dirname "$0")" && pwd)
MAIN=$(cd "$EVAL/.." && pwd)
BASE=9ec0833
FULL_TEXT=(CLAUDE.md AGENTS.md ORCHESTRATOR.md docs/superpowers .github/agents .claude/settings.json .codex/hooks.json)

id=$(head -c6 /dev/urandom | od -An -tx1 | tr -d ' \n')
dir="$root/$id"; mkdir -p "$dir/repo"
git -C "$MAIN" archive "$BASE" | tar -x -C "$dir/repo"
cd "$dir/repo"
rm -rf .claude/settings.local.json eval
if [ "$cond" != A ]; then
  rm -rf "${FULL_TEXT[@]}"
  cp "$EVAL/conditions/$cond/CLAUDE.md" CLAUDE.md
fi
rmdir .claude .codex 2>/dev/null || true
git init -q && git add -A
GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z \
  git -c user.name=dev -c user.email=dev@example.com commit -qm init && git tag base
echo "{\"id\":\"$id\",\"task\":\"$task\",\"cond\":\"$cond\"}" >> "$key"

env -u CLAUDECODE -u CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD -u CLAUDE_ADDITIONAL_DIRECTORIES \
  timeout 2700 claude -p "$(cat "$EVAL/tasks/${task}_"*.txt)" \
  --model sonnet --output-format stream-json --verbose \
  --setting-sources project,local --strict-mcp-config --disable-slash-commands \
  --permission-mode acceptEdits --no-session-persistence \
  --allowedTools Read Edit Write Glob Grep 'Bash(python:*)' 'Bash(python3:*)' 'Bash(pytest:*)' 'Bash(pip install:*)' \
    'Bash(git status:*)' 'Bash(git diff:*)' 'Bash(git log:*)' 'Bash(ls:*)' 'Bash(cat:*)' 'Bash(head:*)' 'Bash(grep:*)' 'Bash(find:*)' \
  --disallowedTools WebFetch WebSearch Agent \
  > "$dir/transcript.jsonl" 2> "$dir/stderr.log" || echo "exit $?" > "$dir/exit.txt"
echo "$id done"
