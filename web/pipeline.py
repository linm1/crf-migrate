"""Server-side pipeline state for the web UI. Thin wrapper over src/ (no PDF/rule logic here)."""
from __future__ import annotations

import logging
import os
import threading
from collections import Counter
from pathlib import Path

import fitz
from rapidfuzz import fuzz

from src.extractor import extract_annotations, extract_arrows
from src.field_parser import extract_fields
from src.matcher import (
    apply_manual_match, batch_approve_exact, compute_target_rect,
    match_annotations, resolve_arrows,
)
from src.pdf_utils import build_form_clusters_from_toc
from src.profile_loader import list_profiles, load_profile
from src.rule_engine import RuleEngine
from src.session import Session
from src.writer import write_annotations

log = logging.getLogger("web.pipeline")

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = REPO_ROOT / "profiles"
SESSIONS_DIR = REPO_ROOT / "sessions"  # tests may override
MAX_UPLOAD = 100 * 1024 * 1024
PHASES = (1, 2, 3, 4)
PDF_FILES = {"source": "source.pdf", "target": "target.pdf", "output": "output_acrf.pdf"}
REVIEW_AUDIT = {"approved": "phase3_approve", "re-pairing": "phase3_repair", "pending": "phase3_pending"}


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


def _guarded(label: str, fn):
    """Run fn; log any failure with its details but give the client only a short message."""
    try:
        return fn()
    except Exception:
        log.exception("%s failed", label)
        raise ApiError(500, f"{label} failed (see server log).") from None


def _predicted_confidence(annot, field, visit_boost: float) -> float:
    """Same formula as ui/phase3_review._compute_predicted_confidence (kept here: ui imports streamlit)."""
    raw = fuzz.token_sort_ratio(annot.anchor_text, field.label)
    a, b = annot.visit.lower(), field.visit.lower()
    boost = 0.0
    if a and b:
        boost = visit_boost if a == b else visit_boost * 0.5 if (a in b or b in a) else 0.0
    return min((raw + boost) / 100.0, 1.0)


def get_page_dims(pdf_path: Path) -> dict[int, tuple[float, float]]:
    with fitz.open(str(pdf_path)) as doc:
        return {i + 1: (p.rect.width, p.rect.height) for i, p in enumerate(doc)}


class State:
    """One active session. `lock` guards state and is held only briefly; phase runs
    (slow) happen outside it, serialised by `running` (mutators answer 409 meanwhile)."""

    def __init__(self, sessions_dir: Path | None = None) -> None:
        self.lock = threading.RLock()
        self.running = False
        self.sessions_dir = sessions_dir or SESSIONS_DIR
        self.profile_name = "cdisc_standard"
        self.session: Session | None = None
        self.reset_data()

    # ----- state helpers -------------------------------------------------
    def reset_data(self) -> None:
        self.status = {n: "pending" for n in PHASES}
        self.annotations, self.source_fields, self.arrows, self.fields = [], [], [], []
        self.arrow_qc_issues: list = []
        self.matches: list = []
        self.qc: dict | None = None

    def _idle(self) -> None:
        if self.running:
            raise ApiError(409, "A phase is already running.")

    def _ensure_session(self) -> Session:
        if self.session is None:
            self.session = Session(self.sessions_dir)
            self.session.copy_profile(PROFILES_DIR / f"{self.profile_name}.yaml")
        return self.session

    def _path(self, doc: str) -> Path | None:
        if self.session is None or doc not in PDF_FILES:
            return None
        p = self.session.workspace / PDF_FILES[doc]
        return p if p.is_file() else None

    def pdf_path(self, doc: str) -> Path:
        p = self._path(doc)
        if p is None:
            raise ApiError(404, f"No {doc} PDF available.")
        return p

    def invalidate(self, phases: list[int]) -> None:
        """Mirror ui/components.invalidate_phases: clear downstream state, mark done phases stale."""
        for n in phases:
            if self.status[n] == "done":
                self.status[n] = "stale"
        if 3 in phases:
            self.matches = []
        if 4 in phases:
            self.qc = None
            out = self._path("output")
            if out:
                out.unlink(missing_ok=True)

    def _profile(self):
        path = PROFILES_DIR / f"{self.profile_name}.yaml"
        profile = load_profile(path, PROFILES_DIR)
        return profile, RuleEngine(profile)

    # ----- setup ---------------------------------------------------------
    def set_profile(self, name: str) -> None:
        self._idle()
        if name not in list_profiles(PROFILES_DIR):
            raise ApiError(400, "Unknown profile.")
        if name == self.profile_name:
            return
        self.profile_name = name
        if self.session:
            self.session.copy_profile(PROFILES_DIR / f"{name}.yaml")
            self.session.log_action("profile_change", {"profile": name})
        self.invalidate([1, 2, 3, 4])
        for n in PHASES:  # profile drives every phase; stale results are cleared, not kept
            if self.status[n] == "stale":
                self.status[n] = "pending"
        self.annotations, self.source_fields, self.arrows, self.fields = [], [], [], []
        self.arrow_qc_issues = []

    def save_upload(self, doc: str, data: bytes) -> None:
        self._idle()
        if doc not in ("source", "target"):
            raise ApiError(400, "doc must be source or target.")
        if not data.startswith(b"%PDF-"):
            raise ApiError(400, "That file is not a PDF.")
        try:  # validate in memory so a corrupt file never lands in the workspace
            with fitz.open(stream=data, filetype="pdf") as d:
                readable = d.page_count >= 1 and not d.needs_pass
        except Exception:
            readable = False
        if not readable:
            raise ApiError(400, "Could not read that PDF.")
        session = self._ensure_session()
        (session.workspace / PDF_FILES[doc]).write_bytes(data)
        phase = 1 if doc == "source" else 2
        self.status[phase] = "pending"
        if phase == 1:
            self.annotations, self.source_fields, self.arrows = [], [], []
            self.arrow_qc_issues = []
        else:
            self.fields = []
        self.invalidate([3, 4])
        session.log_action("upload", {"doc": doc, "bytes": len(data)})

    # ----- phases --------------------------------------------------------
    def run_phase(self, n: int) -> None:
        """Run phase n. Call WITHOUT holding `lock`: it is taken only to snapshot inputs and
        to commit, so reads stay responsive. Mutators are rejected (409) while running, so
        the snapshot cannot go stale."""
        with self.lock:
            self._idle()
            compute, commit = getattr(self, f"_prep{n}")()
            self.running = True
        try:
            result = compute()
            with self.lock:
                commit(result)
        finally:
            with self.lock:
                self.running = False

    def _prep1(self):
        src = self.pdf_path("source")
        profile, engine = self._profile()
        s = self._ensure_session()

        def compute():
            def go():
                records = extract_annotations(src, profile, engine)
                fields = extract_fields(src, profile, engine)
                arrows, qc_issues = extract_arrows(src, records, profile)
                return records, fields, arrows, qc_issues
            return _guarded("Extraction", go)

        def commit(res):
            records, fields, arrows, qc_issues = res
            s.save_annotations(records)
            s.save_arrows(arrows)
            self.annotations, self.source_fields, self.arrows = records, fields, arrows
            self.arrow_qc_issues = list(qc_issues)
            self.status[1] = "done"
            self.invalidate([3, 4])
            s.log_action("phase1_extract", {"annotations": len(records), "fields": len(fields)})
            s.log_action("phase1_extract_arrows", {"arrows": len(arrows), "qc_issues": qc_issues})
        return compute, commit

    def _prep2(self):
        tgt = self.pdf_path("target")
        profile, engine = self._profile()
        s = self._ensure_session()

        def commit(fields):
            s.save_fields(fields)
            self.fields = fields
            self.status[2] = "done"
            self.invalidate([3, 4])
            s.log_action("phase2_extract", {"count": len(fields)})
        return (lambda: _guarded("Field extraction", lambda: extract_fields(tgt, profile, engine))), commit

    def _prep3(self):
        if self.status[1] != "done" or self.status[2] != "done":
            raise ApiError(400, "Run phases 1 and 2 first.")
        src, tgt = self.pdf_path("source"), self.pdf_path("target")
        profile, _ = self._profile()
        annotations, fields = self.annotations, self.fields

        def compute():
            return _guarded("Matching", lambda: match_annotations(
                annotations, fields, profile, get_page_dims(src), get_page_dims(tgt),
                source_form_clusters=build_form_clusters_from_toc(src),
                target_form_clusters=build_form_clusters_from_toc(tgt)))

        def commit(matches):
            self.matches = matches
            self.session.save_matches(matches)
            self.status[3] = "done"
            self.invalidate([4])
            self.session.log_action("phase3_match", {"count": len(matches)})
        return compute, commit

    def _prep4(self):
        if self.status[3] != "done":
            raise ApiError(400, "Run matching first.")
        if not any(m.status == "approved" for m in self.matches):
            raise ApiError(400, "Approve at least one match before generating output.")
        tgt = self.pdf_path("target")
        out = self.session.workspace / PDF_FILES["output"]
        tmp = out.with_name("output_acrf.tmp.pdf")  # swapped in on commit: readers never see a half-written file
        profile, _ = self._profile()
        matches, annotations, fields, arrows = self.matches, self.annotations, self.fields, self.arrows

        def compute():
            def go():
                active = arrows if profile.arrows.enabled else []
                arrow_matches = resolve_arrows(active, matches, fields, tgt, profile, annotations=annotations)
                qc = write_annotations(tgt, tmp, matches, annotations, profile,
                                       arrows=active, arrow_matches=arrow_matches)
                return qc, arrow_matches
            try:
                return _guarded("Output generation", go)
            except ApiError:
                tmp.unlink(missing_ok=True)
                raise

        def commit(res):
            qc, arrow_matches = res
            try:
                os.replace(tmp, out)
            except OSError:
                tmp.unlink(missing_ok=True)
                raise
            self.session.save_qc_report(qc)
            self.session.save_arrow_matches(arrow_matches)
            self.qc = qc
            self.status[4] = "done"
            self.session.log_action("phase4_write", qc)
        return compute, commit

    # ----- phase 3 review ------------------------------------------------
    def _require_matches(self) -> None:
        self._idle()
        if self.status[3] != "done":
            raise ApiError(400, "Run matching first.")

    def _commit_matches(self, new: list) -> None:
        self.matches = new
        self.session.save_matches(new)
        self.invalidate([4])

    def set_status(self, annotation_id: str, status: str) -> None:
        if status not in REVIEW_AUDIT:
            raise ApiError(400, "Invalid status.")
        self._require_matches()
        idx = next((i for i, m in enumerate(self.matches) if m.annotation_id == annotation_id), None)
        if idx is None:
            raise ApiError(404, "Unknown annotation id.")
        if self.matches[idx].status == status:
            return  # no-op must not invalidate the output
        new = list(self.matches)
        new[idx] = new[idx].model_copy(update={"status": status})
        self._commit_matches(new)
        self.session.log_action(REVIEW_AUDIT[status], {"annotation_id": annotation_id, "status": status})

    def approve_exact(self) -> int:
        self._require_matches()
        updated = batch_approve_exact(self.matches)
        n = sum(1 for a, b in zip(self.matches, updated) if a.status != b.status)
        if n:
            self._commit_matches(updated)
            self.session.log_action("phase3_batch_approve_exact", {"changed": n})
        return n

    def assign(self, annotation_id: str, field_id: str) -> None:
        self._require_matches()
        annot = next((a for a in self.annotations if a.id == annotation_id), None)
        field = next((f for f in self.fields if f.id == field_id), None)
        if annot is None or field is None:
            raise ApiError(404, "Unknown annotation or field id.")
        rect = compute_target_rect(annot, field, self.fields)
        try:
            new = apply_manual_match(self.matches, annotation_id, field.id, rect, field.page)
        except ValueError:
            raise ApiError(404, "Unknown annotation id.") from None
        conf = _predicted_confidence(annot, field, self._profile()[0].matching_config.visit_boost)
        new = [m.model_copy(update={"confidence": conf}) if m.annotation_id == annotation_id else m for m in new]
        self._commit_matches(new)
        self.session.log_action("phase3_manual_match",
                                {"annotation_id": annotation_id, "field_id": field_id})

    # ----- views ---------------------------------------------------------
    def view(self) -> dict:
        cat = Counter(a.category for a in self.annotations)
        ms = self.matches
        return {
            "ok": True,
            "profiles": list_profiles(PROFILES_DIR),
            "profile": self.profile_name,
            "phases": {str(n): self.status[n] for n in PHASES},
            "uploads": {d: self._path(d) is not None for d in ("source", "target")},
            "pages": {d: self._page_count(d) for d in ("source", "target", "output")},
            "counts": {
                "annotations": len(self.annotations), "fields": len(self.fields),
                "source_fields": len(self.source_fields), "arrows": len(self.arrows),
                "categories": dict(cat),
            },
            "summary": {
                "total": len(ms),
                "by_type": dict(Counter(m.match_type for m in ms)),
                "by_status": dict(Counter(m.status for m in ms)),
            },
            "qc": self.qc,
            "has_output": self._path("output") is not None,
        }

    def _page_count(self, doc: str) -> int:
        p = self._path(doc)
        if p is None:
            return 0
        try:
            with fitz.open(str(p)) as d:
                return d.page_count
        except Exception:  # a bad file must never brick /api/state
            log.exception("could not open %s", p.name)
            return 0

    def matches_view(self) -> list[dict]:
        ann = {a.id: a for a in self.annotations}
        fld = {f.id: f for f in self.fields}
        rows = []
        for m in self.matches:
            a, f = ann.get(m.annotation_id), fld.get(m.field_id or "")
            rows.append({
                **m.model_dump(include={"annotation_id", "field_id", "match_type", "confidence",
                                        "target_rect", "target_page", "status"}),
                "text": a.content if a else "", "form": a.form_name if a else "",
                "source_page": a.page if a else 0, "source_rect": a.rect if a else None,
                "field_label": f.label if f else "",
            })
        return rows

    def fields_view(self) -> list[dict]:
        return [{"id": f.id, "label": f.label, "form": f.form_name, "page": f.page} for f in self.fields]

    def render_page(self, doc: str, page: int, dpi: int) -> bytes:
        path = self.pdf_path(doc)
        dpi = max(40, min(dpi, 200))
        with fitz.open(str(path)) as d:
            if not 1 <= page <= d.page_count:
                raise ApiError(400, "Page out of range.")
            return d[page - 1].get_pixmap(dpi=dpi, alpha=False).tobytes("png")

    def download_path(self, what: str) -> tuple[Path, str, str]:
        if what == "output":
            return self.pdf_path("output"), "output_acrf.pdf", "application/pdf"
        if what == "qc" and self.session and (self.session.workspace / "qc_report.json").is_file() and self.qc:
            return self.session.workspace / "qc_report.json", "qc_report.json", "application/json"
        raise ApiError(404, "Nothing to download yet.")
