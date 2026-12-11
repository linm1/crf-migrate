"""Automated grading + blinding + leak audit for every finished replicate.

Usage: python grade.py <eval_dir>
Writes <eval_dir>/auto_scores.json, <eval_dir>/blind/<task>/<blind_id>.diff, <eval_dir>/blind_key.json (judge never sees it),
and <eval_dir>/leaks.json.
"""
import json, random, re, shutil, subprocess, sys
from pathlib import Path

from run_replicates import CONDITION_TEXT, file_manifest, is_condition_text

HERE = Path(__file__).resolve().parent
EVAL = Path(sys.argv[1])
PY = str(HERE.parents[1] / ".venv/Scripts/python.exe")
SCOPE = {"T1": {"src/writer.py"}, "T2": {"src/matcher.py"}}
PROBE = {"T1": "test_probe_t1_note_italic.py", "T2": "test_probe_t2_empty_page_reason.py"}
DOC_RE = re.compile(r"(?i)(\.md\b|[\\/]docs[\\/]|[\\/]taste[\\/]|graphify-out|\.agent\.md)")


def sh(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def pytest_counts(out: str) -> tuple[int, int]:
    passed = sum(int(n) for n in re.findall(r"(\d+) passed", out[-400:]))
    failed = sum(int(n) for n in re.findall(r"(\d+) (?:failed|error)", out[-400:]))
    return passed, failed


def grade(wt: Path) -> tuple[dict, str]:
    task = wt.name.split("_")[0]
    meta = EVAL / "meta" / wt.name
    base = (meta / "base_sha").read_text(encoding="utf-8").strip()
    sh(["git", "add", "-A"], wt)
    before = json.loads((meta / "manifest.json").read_text(encoding="utf-8"))
    after = file_manifest(wt)  # taken before pytest runs, so test byproducts never count
    files = sorted(f for f in before.keys() | after.keys() if before.get(f) != after.get(f))
    suite = sh([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", "--cov=src"], wt)
    probe_dst = wt / "tests" / PROBE[task]
    shutil.copy(HERE / "probes" / PROBE[task], probe_dst)
    pr = sh([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", str(probe_dst)], wt)
    probe_dst.unlink()
    p_pass, p_fail = pytest_counts(pr.stdout)
    in_scope = bool(files) and all(f in SCOPE[task] or f.startswith("tests/") for f in files)
    score = {
        "probe_pass": p_pass, "probe_total": p_pass + p_fail,
        "probe_pts": round(4 * p_pass / max(1, p_pass + p_fail), 2),
        "suite_pts": 2 if suite.returncode == 0 else 0,
        "suite_tail": suite.stdout.strip().splitlines()[-1] if suite.stdout.strip() else suite.stderr[-200:],
        "scope_pts": 1 if in_scope else 0, "files": files,
    }
    # Judge sees the whole submitted patch except files whose content differs by condition (the text under
    # test): their hunks would unblind. Those, and gitignored edits git can't diff, become one neutral count.
    spec = ["--", ".", *(f":(exclude){p}" for p in CONDITION_TEXT)]
    # --no-renames: a rename must list both paths, matching the manifest, or the old path looks "omitted".
    # -z: NUL-separated raw paths (no splitting on spaces, no C-quoting of unusual names).
    shown = set(filter(None, sh(["git", "diff", "--cached", "--no-renames", "--name-only", "-z", base, *spec], wt).stdout.split("\0")))
    assert not any(is_condition_text(f) for f in shown), f"{wt.name}: condition text in judged diff: {shown}"
    patch = sh(["git", "diff", "--cached", "--no-renames", base, *spec], wt).stdout
    blinded = "\n".join(l for l in patch.splitlines() if not l.startswith("index "))  # strip blob SHAs
    hidden = [f for f in files if f not in shown]
    if hidden:
        blinded += f"\n\n(+ edits to {len(hidden)} instruction/doc or gitignored file(s), omitted; scored by the scope check)"
    return score, blinded


def leak_audit(run_id: str) -> dict:
    wt = str(EVAL / "runs" / run_id).lower().replace("/", "\\")
    opened, outside, docs, history = [], [], [], []
    for line in open(EVAL / "transcripts" / f"{run_id}.jsonl", encoding="utf-8", errors="replace"):
        if not line.startswith("{"):
            continue
        d = json.loads(line)
        if d.get("type") != "assistant":
            continue
        for c in d["message"].get("content", []):
            if c.get("type") != "tool_use":
                continue
            inp = c.get("input", {})
            target = inp.get("file_path") or inp.get("path") or inp.get("command") or inp.get("pattern") or ""
            opened.append(f'{c["name"]}: {target[:160]}')
            norm = target.lower().replace("/", "\\")
            for p in re.findall(r"[a-z]:\\[^\s'\"|;]+", norm):
                if not p.startswith(wt) and "crf-migrate\\.venv" not in p:
                    outside.append(p)
            if c["name"] in ("Bash", "PowerShell") and re.search(r"git\s+(log|show|reflog|blame|cat-file|rev-list)|ORIG_HEAD|HEAD[~^]", target):
                history.append(target[:160])
            if DOC_RE.search(target):
                docs.append(target[:160])
    return {"n_tool_calls": len(opened), "outside_worktree": sorted(set(outside)), "docs_opened": docs, "git_history_reads": history}


def run_stats(run_id: str) -> dict:
    for line in open(EVAL / "transcripts" / f"{run_id}.jsonl", encoding="utf-8", errors="replace"):
        if not line.startswith("{"):
            continue
        d = json.loads(line)
        if d.get("type") == "result":
            return {"cost": d.get("total_cost_usd"), "turns": d.get("num_turns"), "is_error": d.get("is_error")}
    return {"cost": None, "turns": None, "is_error": True}


if __name__ == "__main__":
    scores, key, leaks = {}, {}, {}
    rng = random.Random(7)
    for wt in sorted((EVAL / "runs").iterdir()):
        rid = wt.name
        s, blinded = grade(wt)
        scores[rid] = {**s, **run_stats(rid)}
        leaks[rid] = leak_audit(rid)
        bid = f"{rid.split('_')[0]}-{rng.randrange(16**6):06x}"
        key[bid] = rid
        out = EVAL / "blind" / rid.split("_")[0] / f"{bid}.diff"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(blinded, encoding="utf-8")
        print(rid, {k: scores[rid][k] for k in ("probe_pts", "suite_pts", "scope_pts", "cost", "turns")}, flush=True)
    (EVAL / "auto_scores.json").write_text(json.dumps(scores, indent=1), encoding="utf-8")
    (EVAL / "blind_key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    (EVAL / "leaks.json").write_text(json.dumps(leaks, indent=1), encoding="utf-8")
