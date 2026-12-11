"""Blinded judge: codex (different model family) scores the 9 anonymised diffs per task.

Usage: python judge.py <eval_dir>   -> <eval_dir>/judge_<task>.json
The judge sees only the task text and diffs named by random blind ids, in shuffled order.
"""
import json, random, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL = Path(sys.argv[1])
RUBRIC = """Score each diff on three criteria, each 0, 0.5 or 1:
- correctness: does the change fix/implement exactly what the task asks, at the right place (root cause), without breaking stated non-goals?
- minimality: is it the smallest clean change (no unrelated edits, no speculative options/abstractions, no doc churn)?
- tests: do the added tests pin the requested behaviour and the stated non-goals, without being brittle?
Judge only what is in the diff. Diffs are independent submissions for the same task; score each on its own merits.
Reply with ONLY a JSON object: {"<blind_id>": {"correctness": x, "minimality": x, "tests": x, "note": "<=20 words"}, ...}"""


def main() -> None:
    empty = EVAL / "judge_cwd"
    empty.mkdir(exist_ok=True)
    for task in (sys.argv[2:] or ["T1", "T2"]):
        diffs = sorted((EVAL / "blind" / task).glob("*.diff"))
        random.Random(task).shuffle(diffs)
        body = "\n\n".join(f"=== {d.stem} ===\n{d.read_text(encoding='utf-8') or '(empty diff: no changes)'}" for d in diffs)
        task_text = (HERE / "tasks" / f"{task}.txt").read_text(encoding="utf-8").split("\n\nEnvironment:")[0]
        prompt = f"You are grading code changes to a Python repo.\n\nTASK GIVEN TO EACH SUBMITTER:\n{task_text}\n\n{RUBRIC}\n\nSUBMISSIONS:\n{body}"
        out = EVAL / f"judge_{task}.raw.txt"
        subprocess.run([shutil.which("codex") or "codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only",
                        "-C", str(empty), "-o", str(out), "-"], input=prompt, text=True, encoding="utf-8",
                       capture_output=True, timeout=1800)
        raw = out.read_text(encoding="utf-8")
        parsed = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        assert set(parsed) == {d.stem for d in diffs}, (set(parsed) ^ {d.stem for d in diffs})
        (EVAL / f"judge_{task}.json").write_text(json.dumps(parsed, indent=1), encoding="utf-8")
        print(task, "judged", len(parsed))


if __name__ == "__main__":
    main()
