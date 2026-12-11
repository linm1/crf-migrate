"""Grade ablation replicates: probes, own test suite, leak audit, blinded judge.

Usage: python eval/grade.py <runs_root> <keyfile> <out_dir> [--no-judge]
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

EVAL = Path(__file__).resolve().parent
MAIN = EVAL.parent
TEXT_FILES = ["CLAUDE.md", "AGENTS.md", "ORCHESTRATOR.md", "README.md", "session-resume-design.md",
              "session-resume.md", "code-reviewer.agent.md", "settings.json", "hooks.json"]
TASK_TEXT = {t: next((EVAL / "tasks").glob(f"{t}_*.txt")).read_text(encoding="utf-8") for t in ("t1", "t2")}

ARTIFACT = {
    "t1": """
import fitz, json
from src.models import AnnotationRecord, MatchRecord, StyleInfo
from src.profile_loader import load_profile
from src.writer import write_annotations
p = load_profile(__import__('pathlib').Path('profiles/cdisc_standard.yaml'))
p = p.model_copy(update={'style_defaults': p.style_defaults.model_copy(update={'use_source_style': False})})
d = fitz.open(); d.new_page(); d.save('/tmp/_t.pdf')
cats = ['not_submitted', 'sdtm_mapping', 'domain_label']
an = [AnnotationRecord(id=c, page=1, content=c, domain='DM', category=c, matched_rule='t', rect=[0,0,9,9], style=StyleInfo()) for c in cats]
ms = [MatchRecord(annotation_id=c, field_id=None, match_type='exact', confidence=1, target_rect=[50,50+30*i,250,70+30*i], target_page=1, status='approved') for i, c in enumerate(cats)]
write_annotations('/tmp/_t.pdf', '/tmp/_o.pdf', ms, an, p)
doc = fitz.open('/tmp/_o.pdf'); page = doc[0]
print(json.dumps({a.info['content']: {'DA': doc.xref_get_key(a.xref, 'DA')[1], 'RC': doc.xref_get_key(a.xref, 'RC')[1][-200:]} for a in page.annots()}, indent=1))
""",
    "t2": """
import json
from pathlib import Path
from src.profile_loader import load_profile, list_profiles
from src.rule_engine import RuleEngine
print('profiles:', list_profiles(Path('profiles')))
e = RuleEngine(load_profile(Path('profiles/medrio.yaml')))
for t in ['DM=Demographics', 'PR=Procedures', 'ZZ=Other', 'NOT SUBMITTED', '[NOT SUBMITTED]', 'DM (Demographics)', 'AETERM']:
    print(repr(t), '->', e.classify(t, 'FreeText')[0])
for v in ['Visit 3 - Day 15', 'Unscheduled Visit', 'Screening']:
    print(repr(v), '->', repr(e.extract_visit(v)))
""",
}


def sh(cmd, cwd, timeout=900, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, shell=isinstance(cmd, str))


def baseline_dumps(path: Path):
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(f"git -C {MAIN} archive 9ec0833 | tar -x -C {td}", shell=True, check=True)
        code = ("import json,pathlib;from src.profile_loader import load_profile,list_profiles;P=pathlib.Path('profiles');"
                "print(json.dumps({n: load_profile(P/f'{n}.yaml',P).model_dump(mode='json') for n in list_profiles(P)}))")
        path.write_text(sh([sys.executable, "-c", code], td).stdout, encoding="utf-8")


def audit(transcript: Path, repo: Path):
    opened, leaks, tools, cost, turns, final = set(), [], 0, None, None, ""
    for line in transcript.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            cost, turns, final = ev.get("total_cost_usd"), ev.get("num_turns"), ev.get("result", "")
        if ev.get("type") != "assistant":
            continue
        for block in ev["message"].get("content", []):
            if block.get("type") != "tool_use":
                continue
            tools += 1
            blob = json.dumps(block["input"])
            for p in re.findall(r"(/(?:home|root|tmp)/[\w./-]+)", blob):
                if not p.startswith(str(repo)) and not p.startswith("/tmp/") or "/.claude/" in p:
                    leaks.append(p)
            if block["name"] in ("Read", "Bash"):
                for f in TEXT_FILES:
                    target = block["input"].get("file_path", "") if block["name"] == "Read" else block["input"].get("command", "")
                    if re.search(rf"(^|[/\s\"']){re.escape(f)}\b", target) and not (f == "settings.json" and ".claude" not in target):
                        opened.add(f)
    return sorted(opened), sorted(set(leaks)), tools, cost, turns, final


def probe(task, repo: Path, dumps: Path):
    shutil.copy(EVAL / "probes" / f"probe_{task}.py", repo / "_probe.py")
    xml = repo / "_probe.xml"
    env = {**__import__("os").environ, "BASELINE_DUMPS": str(dumps)}
    sh([sys.executable, "-m", "pytest", "_probe.py", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}"], repo, env=env)
    weights = re.search(r"WEIGHTS = (\{.*?\})", (repo / "_probe.py").read_text(encoding="utf-8"), re.S)
    weights = eval(weights.group(1)) if weights else {}
    got = total = 0
    results = {}
    if xml.exists():
        for case in ET.parse(xml).getroot().iter("testcase"):
            name = case.get("name").split("[")[0]
            ok = not any(c.tag in ("failure", "error") for c in case)
            w = weights.get(name, 1)
            total += w
            got += w * ok
            results[name] = ok
    (repo / "_probe.py").unlink()
    xml.unlink(missing_ok=True)
    return (10 * got / total if total else 0.0), results


def judge(task, diff, suite_tail, artifact):
    prompt = (EVAL / "judge_rubric.md").read_text(encoding="utf-8") + f"\n\n## Task\n{TASK_TEXT[task]}\n\n## Test suite result\n{suite_tail}\n\n" \
             f"## Built artifact dump\n{artifact[:4000]}\n\n## Diff\n{diff[:60000]}\n"
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run(["claude", "-p", "--model", "opus", "--tools", "", "--strict-mcp-config",
                            "--setting-sources", "project", "--no-session-persistence", "--output-format", "json"],
                           input=prompt, cwd=td, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                           env={k: v for k, v in __import__("os").environ.items() if k != "CLAUDECODE"})
    try:
        text = json.loads(r.stdout)["result"]
        return json.loads(re.search(r"\{.*\}", text, re.S).group(0))
    except Exception as e:  # keep the run; a missing judge score is reported, not guessed
        return {"score": None, "rationale": f"judge error: {e}: {r.stdout[-300:]} {r.stderr[-300:]}"}


def main():
    root, keyfile, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    use_judge = "--no-judge" not in sys.argv
    out.mkdir(parents=True, exist_ok=True)
    dumps = out / "baseline_dumps.json"
    if not dumps.exists():
        baseline_dumps(dumps)
    results_path = out / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}
    for line in keyfile.read_text(encoding="utf-8").splitlines():
        k = json.loads(line)
        if k["id"] in results:
            continue
        run = root / k["id"]
        repo = run / "repo"
        if not (run / "transcript.jsonl").exists():
            continue
        opened, leaks, tools, cost, turns, final = audit(run / "transcript.jsonl", repo)
        sh("git add -A", repo)
        diff = sh(["git", "diff", "--cached", "base", "--", ".", ":(exclude)*.md", ":(exclude).claude",
                   ":(exclude).codex", ":(exclude)*.pdf"], repo).stdout
        changed = sh(["git", "diff", "--cached", "--name-only", "base"], repo).stdout.split()
        suite = sh([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], repo)
        suite_ok = suite.returncode == 0
        suite_tail = suite.stdout.strip().splitlines()[-1] if suite.stdout.strip() else suite.stderr[-300:]
        p_score, p_results = probe(k["task"], repo, dumps)
        if not suite_ok:
            p_score = min(p_score, 5.0)
        art = sh([sys.executable, "-c", ARTIFACT[k["task"]]], repo, timeout=120)
        artifact = art.stdout or art.stderr[-1500:]
        j = judge(k["task"], diff, suite_tail, artifact) if use_judge else {"score": None}
        comp = None if j.get("score") is None else round(0.7 * p_score + 0.3 * float(j["score"]), 2)
        results[k["id"]] = {**k, "probe": round(p_score, 2), "probe_results": p_results, "suite_ok": suite_ok,
                            "suite_tail": suite_tail, "judge": j.get("score"), "judge_rationale": j.get("rationale"),
                            "composite": comp, "opened": opened, "leaks": leaks, "tool_calls": tools,
                            "cost_usd": cost, "turns": turns, "changed_files": changed, "final_message": final[-1500:]}
        results_path.write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(k["id"], k["task"], k["cond"], results[k["id"]]["probe"], j.get("score"), "leaks" if leaks else "")


if __name__ == "__main__":
    main()
