"""Session workspace management and audit logging."""
import copy
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from src.models import AnnotationRecord, ArrowMatch, ArrowRecord, FieldRecord, MatchRecord

_Model = TypeVar("_Model", bound=BaseModel)


class Session:
    """Manages a per-session workspace directory and audit log."""

    def __init__(self, base_dir: Path) -> None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.workspace = base_dir / f"session_{timestamp}"
        self.workspace.mkdir(parents=True, exist_ok=True)

    def _save_json(self, filename: str, data: list | dict) -> Path:
        path = self.workspace / filename
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path

    def _load_json(self, filename: str):
        path = self.workspace / filename
        if not path.exists():
            raise FileNotFoundError(f"{filename} not found in {self.workspace}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _save_records(self, filename: str, records: list) -> Path:
        return self._save_json(filename, [r.model_dump() for r in records])

    def _load_records(self, filename: str, model: type[_Model]) -> list[_Model]:
        return [model.model_validate(d) for d in self._load_json(filename)]

    def save_annotations(self, records: list[AnnotationRecord]) -> Path:
        """Serialize and write annotation records to annotations.json."""
        return self._save_records("annotations.json", records)

    def load_annotations(self) -> list[AnnotationRecord]:
        """Load and deserialize annotation records from annotations.json."""
        return self._load_records("annotations.json", AnnotationRecord)

    def save_fields(self, records: list[FieldRecord]) -> Path:
        """Serialize and write field records to fields.json."""
        return self._save_records("fields.json", records)

    def load_fields(self) -> list[FieldRecord]:
        """Load and deserialize field records from fields.json."""
        return self._load_records("fields.json", FieldRecord)

    def save_matches(self, records: list[MatchRecord]) -> Path:
        """Serialize and write match records to matches.json."""
        return self._save_records("matches.json", records)

    def load_matches(self) -> list[MatchRecord]:
        """Load and deserialize match records from matches.json."""
        return self._load_records("matches.json", MatchRecord)

    def save_arrows(self, records: list[ArrowRecord]) -> Path:
        """Serialize and write arrow records to arrows.json.

        Called unconditionally after Phase 1 extraction (empty list included),
        so a re-extract with arrows disabled overwrites a stale arrows.json.
        """
        return self._save_records("arrows.json", records)

    def load_arrows(self) -> list[ArrowRecord]:
        """Load and deserialize arrow records from arrows.json."""
        return self._load_records("arrows.json", ArrowRecord)

    def save_arrow_matches(self, records: list[ArrowMatch]) -> Path:
        """Serialize and write arrow match records to arrow_matches.json.

        A Phase 4 (Generate) byproduct: resolve_arrows() runs on the final
        approved matches, so this never reflects a stale Phase 3 artifact.
        """
        return self._save_records("arrow_matches.json", records)

    def load_arrow_matches(self) -> list[ArrowMatch]:
        """Load and deserialize arrow match records from arrow_matches.json."""
        return self._load_records("arrow_matches.json", ArrowMatch)

    def save_qc_report(self, report: dict) -> Path:
        """Serialize and write QC report to qc_report.json."""
        return self._save_json("qc_report.json", report)

    def load_qc_report(self) -> dict:
        """Load QC report from qc_report.json."""
        return self._load_json("qc_report.json")

    def log_action(self, action: str, details: dict) -> None:
        """Append a timestamped entry to audit_log.json."""
        log_path = self.workspace / "audit_log.json"
        existing: list[dict] = []
        if log_path.exists():
            existing = json.loads(log_path.read_text(encoding="utf-8"))

        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": action,
            **copy.deepcopy(details),
        }
        log_path.write_text(
            json.dumps(existing + [entry], indent=2), encoding="utf-8"
        )

    def copy_profile(self, profile_path: Path) -> None:
        """Copy the active profile YAML into the workspace for reproducibility."""
        shutil.copy2(profile_path, self.workspace / "active_profile.yaml")

    @classmethod
    def open(cls, workspace: Path) -> "Session":
        """Attach to an existing workspace directory without creating a new one."""
        instance = cls.__new__(cls)
        instance.workspace = workspace
        return instance

    @classmethod
    def list_sessions(cls, base_dir: Path) -> list[str]:
        """Return all session_* directory names under base_dir, newest-first."""
        if not base_dir.is_dir():
            return []
        return sorted(
            [d.name for d in base_dir.iterdir() if d.is_dir() and d.name.startswith("session_")],
            reverse=True,
        )

    @classmethod
    def latest(cls, base_dir: Path) -> "Session | None":
        """Return the most recent session that contains annotations.json, or None."""
        for name in cls.list_sessions(base_dir):
            candidate = base_dir / name
            if (candidate / "annotations.json").exists():
                return cls.open(candidate)
        return None

    @classmethod
    def rename(cls, workspace: Path, new_name: str) -> Path:
        """Rename a session directory; returns new Path.

        ``new_name`` must start with ``session_`` to remain discoverable by
        ``list_sessions()``.  Caller is responsible for validation.
        """
        new_path = workspace.parent / new_name
        workspace.rename(new_path)
        return new_path

    @classmethod
    def delete(cls, workspace: Path) -> None:
        """Permanently remove a session workspace directory.

        ``workspace`` must be a vetted session workspace path obtained from
        ``Session.open()`` or ``Session.list_sessions()``.  This is irreversible.
        """
        shutil.rmtree(workspace)
