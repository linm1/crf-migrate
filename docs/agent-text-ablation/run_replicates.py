"""Create one isolated worktree per (task, condition, replicate) and run `claude -p` in each.

Usage: python run_replicates.py <eval_dir> [--only T1_A_1,...]
"""
import hashlib, json, os, random, shutil, stat, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
EVAL = Path(sys.argv[1])
ONLY = set(sys.argv[3].split(",")) if len(sys.argv) > 3 and sys.argv[2] == "--only" else None
BRANCH = {"A": "eval/base", "B": "eval/B", "C": "eval/C"}
# Local gitignored agent-facing text (never tracked files: those come from the snapshot) that sits in the real working dir: condition A only.
A_LOCAL = ["DESIGN.md", "INSTRUCTION.md", "PRD_CRF-Migrate_v1.1.md", "docs/superpowers", "docs/unknowns",
           "docs/wayfinder", "graphify-out/GRAPH_REPORT.md", "graphify-out/graph.json"]
# Every path whose content differs between conditions: tracked text that B/C replace or remove, plus A_LOCAL.
CONDITION_TEXT = ["CLAUDE.md", "AGENTS.md", "ORCHESTRATOR.md", ".github/agents", ".claude/settings.json",
                  "docs/superpowers", *A_LOCAL]


def is_condition_text(path: str) -> bool:
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in CONDITION_TEXT)


ALLOWED = ["Read", "Edit", "Write", "Glob", "Grep", "Bash(*python.exe*)", "Bash(git diff*)", "Bash(git status*)",
           "Bash(ls*)", "Bash(cat*)", "Bash(grep*)", "Bash(find*)", "Bash(head*)", "Bash(sed -n*)", "Bash(wc*)"]


JUNK = {".git", "__pycache__", ".pytest_cache", ".coverage"}


def file_manifest(root: Path) -> dict[str, str]:
    """sha256 of every file, gitignored ones included, so edits to ignored docs still count against scope."""
    out = {}
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if p.is_file() and not JUNK & set(rel.parts) and p.suffix != ".pyc":
            out[rel.as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _force_remove(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)  # git marks object files read-only; Windows refuses to delete them
    func(path)


def git(*a, cwd=REPO):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def setup(run_id: str) -> Path:
    task, cond, _ = run_id.split("_")
    wt = EVAL / "runs" / run_id
    if wt.exists():
        shutil.rmtree(wt, onexc=_force_remove) if sys.version_info >= (3, 12) else shutil.rmtree(wt, onerror=_force_remove)
    wt.mkdir(parents=True)
    # Standalone single-commit repo: no history, refs or parent for the agent to mine (a shared
    # worktree leaked the held-out fix via `git log`/`git show` in the first T2 round).
    archive = subprocess.run(["git", "archive", "--format=tar", BRANCH[cond]], cwd=REPO, check=True, capture_output=True).stdout
    subprocess.run(["tar", "-xf", "-"], cwd=wt, input=archive, check=True)
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=eval", "-c", "user.email=eval@localhost", "commit", "-q", "-m", "snapshot"]):
        git(*args, cwd=wt)
    if cond == "A":
        for rel in A_LOCAL:
            src, dst = REPO / rel, wt / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("source.png"), dirs_exist_ok=True)
            elif src.exists():
                shutil.copy2(src, dst)
    # Eval metadata lives outside the agent's repo: never readable by the agent, never in its diff.
    meta = EVAL / "meta" / run_id
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "base_sha").write_text(git("rev-parse", "HEAD", cwd=wt), encoding="utf-8")
    (meta / "manifest.json").write_text(json.dumps(file_manifest(wt)), encoding="utf-8")
    return wt


def run(run_id: str) -> str:
    wt = EVAL / "runs" / run_id
    prompt = (HERE / "tasks" / f"{run_id.split('_')[0]}.txt").read_text(encoding="utf-8")
    cmd = [shutil.which("claude") or "claude", "-p", prompt, "--model", "claude-sonnet-5-5", "--setting-sources", "project", "--strict-mcp-config",
           "--settings", str(HERE / "iso_settings.json"), "--output-format", "stream-json", "--verbose",
           "--permission-mode", "acceptEdits", "--allowedTools", *ALLOWED]
    out = EVAL / "transcripts" / f"{run_id}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        try:
            rc = subprocess.run(cmd, cwd=wt, stdout=f, stderr=subprocess.STDOUT, timeout=1800, shell=False).returncode
        except subprocess.TimeoutExpired:
            rc = "timeout"
    return f"{run_id}: rc={rc}"


if __name__ == "__main__":
    ids = [f"{t}_{c}_{r}" for t in ("T1", "T2") for c in "ABC" for r in (1, 2, 3)]
    if ONLY:
        ids = [i for i in ids if i in ONLY]
    random.Random(20261207).shuffle(ids)  # interleave conditions over time
    for i in ids:
        setup(i)
    with ThreadPoolExecutor(6) as ex:
        for line in ex.map(run, ids):
            print(line, flush=True)
