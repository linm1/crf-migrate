"""Server-side pipeline state for the web UI. Thin wrapper over src/ (no PDF/rule logic here)."""
from __future__ import annotations

import logging
import threading
from collections import Counter
from pathlib import Path

import fitz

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


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


def get_page_dims(pdf_path: Path) -> dict[int, tuple[float, float]]:
    with fitz.open(str(pdf_path)) as doc:
        return {i + 1: (p.rect.width, p.rect.height) for i, p in enumerate(doc)}


class State:
    """One active session, guarded by `lock` (callers hold it for the whole operation)."""

    def __init__(self, sessions_dir: Path | None = None) -> None:
        self.lock = threading.RLock()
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

    def save_upload(self, doc: str, data: bytes) -> None:
        if doc not in ("source", "target"):
            raise ApiError(400, "doc must be source or target.")
        if not data.startswith(b"%PDF-"):
            raise ApiError(400, "That file is not a PDF.")
        session = self._ensure_session()
        (session.workspace / PDF_FILES[doc]).write_bytes(data)
        phase = 1 if doc == "source" else 2
        self.status[phase] = "pending"
        if phase == 1:
            self.annotations, self.source_fields, self.arrows = [], [], []
        else:
            self.fields = []
        self.invalidate([3, 4])
        session.log_action("upload", {"doc": doc, "bytes": len(data)})

    # ----- phases --------------------------------------------------------
    def run_phase1(self) -> None:
        src = self.pdf_path("source")
        try:
            profile, engine = self._profile()
            records = extract_annotations(src, profile, engine)
            fields = extract_fields(src, profile, engine)
            arrows, qc_issues = extract_arrows(src, records, profile)
        except Exception as exc:
            log.exception("phase 1 failed")
            raise ApiError(500, f"Extraction failed: {exc}") from exc
        s = self._ensure_session()
        s.save_annotations(records)
        s.save_arrows(arrows)
        self.annotations, self.source_fields, self.arrows = records, fields, arrows
        self.arrow_qc_issues = list(qc_issues)
        self.status[1] = "done"
        self.invalidate([3, 4])
        s.log_action("phase1_extract", {"annotations": len(records), "fields": len(fields)})
        s.log_action("phase1_extract_arrows", {"arrows": len(arrows), "qc_issues": qc_issues})

    def run_phase2(self) -> None:
        tgt = self.pdf_path("target")
        try:
            profile, engine = self._profile()
            fields = extract_fields(tgt, profile, engine)
        except Exception as exc:
            log.exception("phase 2 failed")
            raise ApiError(500, f"Field extraction failed: {exc}") from exc
        s = self._ensure_session()
        s.save_fields(fields)
        self.fields = fields
        self.status[2] = "done"
        self.invalidate([3, 4])
        s.log_action("phase2_extract", {"count": len(fields)})

    def run_phase3(self) -> None:
        if self.status[1] != "done" or self.status[2] != "done":
            raise ApiError(400, "Run phases 1 and 2 first.")
        src, tgt = self.pdf_path("source"), self.pdf_path("target")
        try:
            profile, _ = self._profile()
            matches = match_annotations(
                self.annotations, self.fields, profile,
                get_page_dims(src), get_page_dims(tgt),
                source_form_clusters=build_form_clusters_from_toc(src),
                target_form_clusters=build_form_clusters_from_toc(tgt),
            )
        except Exception as exc:
            log.exception("phase 3 failed")
            raise ApiError(500, f"Matching failed: {exc}") from exc
        self.matches = matches
        self.session.save_matches(matches)
        self.status[3] = "done"
        self.invalidate([4])
        self.session.log_action("phase3_match", {"count": len(matches)})

    def run_phase4(self) -> None:
        if self.status[3] != "done":
            raise ApiError(400, "Run matching first.")
        if not any(m.status == "approved" for m in self.matches):
            raise ApiError(400, "Approve at least one match before generating output.")
        tgt = self.pdf_path("target")
        out = self.session.workspace / PDF_FILES["output"]
        try:
            profile, _ = self._profile()
            active = self.arrows if profile.arrows.enabled else []
            arrow_matches = resolve_arrows(active, self.matches, self.fields, tgt, profile,
                                           annotations=self.annotations)
            qc = write_annotations(tgt, out, self.matches, self.annotations, profile,
                                   arrows=active, arrow_matches=arrow_matches)
        except Exception as exc:
            log.exception("phase 4 failed")
            raise ApiError(500, f"Output generation failed: {exc}") from exc
        self.session.save_qc_report(qc)
        self.session.save_arrow_matches(arrow_matches)
        self.qc = qc
        self.status[4] = "done"
        self.session.log_action("phase4_write", qc)

    # ----- phase 3 review ------------------------------------------------
    def _replace_match(self, annotation_id: str, **update) -> None:
        if self.status[3] != "done":
            raise ApiError(400, "Run matching first.")
        idx = next((i for i, m in enumerate(self.matches) if m.annotation_id == annotation_id), None)
        if idx is None:
            raise ApiError(404, "Unknown annotation id.")
        new = list(self.matches)
        new[idx] = new[idx].model_copy(update=update)
        self._commit_matches(new)

    def _commit_matches(self, new: list) -> None:
        self.matches = new
        self.session.save_matches(new)
        self.invalidate([4])

    def set_status(self, annotation_id: str, status: str) -> None:
        if status not in ("approved", "re-pairing", "pending"):
            raise ApiError(400, "Invalid status.")
        self._replace_match(annotation_id, status=status)
        action = "phase3_approve" if status == "approved" else "phase3_repair"
        self.session.log_action(action, {"annotation_id": annotation_id, "status": status})

    def approve_exact(self) -> int:
        if self.status[3] != "done":
            raise ApiError(400, "Run matching first.")
        updated = batch_approve_exact(self.matches)
        n = sum(1 for a, b in zip(self.matches, updated) if a.status != b.status)
        self._commit_matches(updated)
        self.session.log_action("phase3_batch_approve_exact", {"changed": n})
        return n

    def assign(self, annotation_id: str, field_id: str) -> None:
        if self.status[3] != "done":
            raise ApiError(400, "Run matching first.")
        annot = next((a for a in self.annotations if a.id == annotation_id), None)
        field = next((f for f in self.fields if f.id == field_id), None)
        if annot is None or field is None:
            raise ApiError(404, "Unknown annotation or field id.")
        rect = compute_target_rect(annot, field, self.fields)
        try:
            new = apply_manual_match(self.matches, annotation_id, field.id, rect, field.page)
        except ValueError as exc:
            raise ApiError(404, str(exc)) from exc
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
        with fitz.open(str(p)) as d:
            return d.page_count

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
