"""docs/guide.html must change together with the app it describes.

This finds a page that nobody looked at. It cannot tell if a sentence or a screenshot is right.
"""
import ast
import hashlib
import html
from html.parser import HTMLParser
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "guide.html"
_SOURCES = ("app.py", "src/*.py", "ui/*.py", "profiles/*.yaml", "assets/icon.png", "assets/icons/*.svg", "pyproject.toml", ".streamlit/config.toml")
# Streamlit calls whose text the user sees on a control, a tab or a number.
_WIDGETS = {
    "button", "checkbox", "download_button", "expander", "file_uploader", "form_submit_button", "metric",
    "multiselect", "number_input", "popover", "segmented_control", "selectbox", "slider", "tabs", "text_area", "text_input", "toggle",
}
# Controls inside an opened editor row that the guide describes together, not one by one.
_NOT_IN_GUIDE = {
    "Add", "Add Annotation", "Add Field", "Cancel", "Domain", "Field Type", "Form",
    "Label", "New name", "Subject (domain)", "Upload YAML profile", "Visit",
}


def _page() -> str:
    """The guide without its embedded images."""
    return re.sub(r"data:image/[^\"']+", "", GUIDE.read_text(encoding="utf-8"))


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _sources_json() -> str:
    files = subprocess.run(["git", "ls-files", *_SOURCES], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", check=True).stdout.splitlines()
    hashes = {}
    for f in sorted(files):
        data = (ROOT / f).read_bytes()
        # Normalize CRLF to LF for text files so Windows and Linux checkouts agree.
        if not f.endswith(".png"):
            data = data.replace(b"\r\n", b"\n")
        hashes[f] = hashlib.sha256(data).hexdigest()[:12]
    return json.dumps(hashes, indent=1)


def _ui_trees() -> list[ast.Module]:
    return [ast.parse(p.read_text(encoding="utf-8")) for p in (ROOT / "app.py", *sorted((ROOT / "ui").glob("*.py")))]


def _widget_labels() -> set[str]:
    labels = set()
    for call in (n for tree in _ui_trees() for n in ast.walk(tree) if isinstance(n, ast.Call)):
        if isinstance(call.func, ast.Attribute) and call.func.attr in _WIDGETS and call.args:
            first = call.args[0]
            if isinstance(first, ast.IfExp):
                nodes = [first.body, first.orelse]
            elif isinstance(first, ast.List):
                nodes = first.elts
            else:
                nodes = [first]
            labels |= {n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            if (
                call.func.attr == "button"
                and isinstance(first, ast.JoinedStr)
                and first.values
                and isinstance(first.values[0], ast.Constant)
                and isinstance(first.values[0].value, str)
            ):
                prefix = first.values[0].value.strip().rstrip("(").strip()
                if prefix and prefix[0].isalpha():
                    labels.add(prefix)
    return {label.removeprefix("+ ") for label in labels}  # Streamlit drops the "+ " of "+ New Session"


def test_guide_was_updated_with_the_code():
    stamped = json.loads(re.search(r'id="guide-sources">(.*?)</script>', _page(), re.S)[1])
    current = json.loads(_sources_json())
    changed = sorted(f for f in stamped.keys() | current.keys() if stamped.get(f) != current.get(f))
    assert not changed, (
        f"{', '.join(changed)} changed after docs/guide.html was last checked. Update the page: text, "
        f"screenshots, feature list and the latest changes. Then replace its guide-sources with:\n{_sources_json()}"
    )


def test_guide_names_every_control():
    text = _text(_page()).lower()
    missing = sorted(label for label in _widget_labels() - _NOT_IN_GUIDE if label.lower() not in text)
    assert not missing, f"not explained in docs/guide.html: {missing}"
    assert not (gone := _NOT_IN_GUIDE - _widget_labels()), f"remove from _NOT_IN_GUIDE: {gone}"


def test_guide_names_no_removed_control():
    strings = "\n".join(n.value for tree in _ui_trees() for n in ast.walk(tree)
                        if isinstance(n, ast.Constant) and isinstance(n.value, str)).lower()
    named = {_text(m) for m in re.findall(r'<b class="ui">(.*?)</b>', _page(), re.S)}
    assert len(named) > 50
    assert not (gone := sorted(n for n in named if n.lower() not in strings)), f"not in app.py or ui/: {gone}"


_REMOTE_CSS_RE = re.compile(r"@import\b|url\(", re.I)
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def _is_inline_image(value: str) -> bool:
    return value.strip().startswith("data:image/") and "," in value and bool(value.split(",", 1)[1].strip())


class _GuideParser(HTMLParser):
    """Parses raw HTML (ignoring comments) to check links, visuals, and offline rules."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.hrefs: list[str] = []
        self.features: list[str] = []
        self.visual_figures: set[str] = set()
        self.data_img_count = 0
        self.offline_issues: list[str] = []
        self._figures: list[str | None] = []
        self._feature_li: list[bool] = []
        self._in_style = False

    def _mark_visual(self) -> None:
        for fid in self._figures:
            if fid is not None:
                self.visual_figures.add(fid)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if elem_id := attr_map.get("id"):
            self.ids.add(elem_id)
        if tag in ("link", "iframe"):
            self.offline_issues.append(f"<{tag}> tag")
        if style_attr := attr_map.get("style"):
            if _REMOTE_CSS_RE.search(style_attr):
                self.offline_issues.append(f"<{tag} style=...>")
        for name in ("src", "srcset", "poster", "data"):
            val = attr_map.get(name, "").strip()
            if val and not (tag == "img" and name == "src" and _is_inline_image(val)):
                self.offline_issues.append(f"<{tag} {name}={val[:40]!r}>")
        if tag == "img" and _is_inline_image(attr_map.get("src", "")):
            self.data_img_count += 1
            self._mark_visual()
        elif tag in ("svg", "table") or "flow" in attr_map.get("class", "").split():
            self._mark_visual()
        if tag == "a" and (href := attr_map.get("href", "")).startswith("#") and len(href) > 1:
            target = href[1:]
            self.hrefs.append(target)
            if any(self._feature_li):
                self.features.append(target)
        if tag not in _VOID_TAGS:
            if tag == "figure":
                self._figures.append(attr_map.get("id") or None)
            elif tag == "li":
                self._feature_li.append(any(k.lower() == "data-feature" for k, _ in attrs))
            elif tag == "style":
                self._in_style = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "figure" and self._figures:
            self._figures.pop()
        elif tag == "li" and self._feature_li:
            self._feature_li.pop()
        elif tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style and _REMOTE_CSS_RE.search(data):
            self.offline_issues.append(f"<style> contains {data.strip()[:40]!r}")


def _parse_guide() -> _GuideParser:
    parser = _GuideParser()
    parser.feed(GUIDE.read_text(encoding="utf-8"))
    parser.close()
    return parser


def test_guide_features_are_drawn_and_linked():
    parsed = _parse_guide()
    assert parsed.data_img_count > 0, "docs/guide.html has no inline data:image/ images"
    assert not (dead := sorted(set(parsed.hrefs) - parsed.ids)), f"dead links: {dead}"
    assert parsed.features, "docs/guide.html lists no features"
    drawn = sum(target in parsed.visual_figures for target in parsed.features)
    assert f"{drawn} of {len(parsed.features)} features" in _text(_page())
    assert drawn / len(parsed.features) >= 0.8


def test_guide_works_offline():
    parsed = _parse_guide()
    assert not parsed.offline_issues, f"the guide must be one file: {parsed.offline_issues}"
