"""Every text-mode file read/write names its encoding.

Without encoding=, Python uses the Windows locale codepage (cp1252, cp950, ...),
which cannot decode the CJK punctuation in profiles/taimi.yaml.
"""
import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_MODE = re.compile(r"^[rwxabt+]+$")


def _const_str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _missing_encoding(call: ast.Call) -> bool:
    """True if `call` is a text-mode open/read_text/write_text without encoding=."""
    kwargs = {k.arg: k.value for k in call.keywords}
    if "encoding" in kwargs:
        return False
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in ("read_text", "write_text"):
        return True
    if isinstance(func, ast.Name) and func.id == "open":
        mode_node = call.args[1] if len(call.args) > 1 else kwargs.get("mode")
    elif isinstance(func, ast.Attribute) and func.attr == "open":
        # Path.open(mode); other .open() calls (fitz.open(path), Session.open) take no mode string.
        mode_node = call.args[0] if call.args else kwargs.get("mode")
        if mode_node is None or not _MODE.match(_const_str(mode_node) or ""):
            return False
    else:
        return False
    mode = "r" if mode_node is None else _const_str(mode_node)
    return mode is None or "b" not in mode


def _offenders(source: str) -> list[int]:
    return [n.lineno for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.Call) and _missing_encoding(n)]


def test_detector_self_check():
    src = (
        "open(p)\n"                               # 1 bad
        "open(p, 'rb')\n"                         # 2 ok: binary
        "open(p, 'w', encoding='utf-8')\n"        # 3 ok
        "p.read_text()\n"                         # 4 bad
        "p.write_text(s, encoding='utf-8')\n"     # 5 ok
        "p.open('r')\n"                           # 6 bad
        "fitz.open('a.pdf')\n"                    # 7 ok: not a file mode
        "Session.open(ws)\n"                      # 8 ok
    )
    assert _offenders(src) == [1, 4, 6]


def test_text_io_names_encoding():
    files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", check=True).stdout.split()
    assert files, "git ls-files found no Python files"
    bad = [f"{f}:{line}" for f in files
           for line in _offenders((ROOT / f).read_text(encoding="utf-8"))]
    assert not bad, "add encoding='utf-8' to: " + ", ".join(bad)
