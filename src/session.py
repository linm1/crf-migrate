"""Session workspace management and audit logging."""
import copy
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from src.models import AnnotationRecord, ArrowMatch, ArrowRecord, FieldRecord, MatchRecord

_ADAPTERS: dict[str, TypeAdapter[list[Any]]] = {
    "annotations.json": TypeAdapter(list[AnnotationRecord]),
    "fields.json": TypeAdapter(list[FieldRecord]),
    "matches.json": TypeAdapter(list[MatchRecord]),
    "arrows.json": TypeAdapter(list[ArrowRecord]),
    "arrow_matches.json": TypeAdapter(list[ArrowMatch]),
}


class Session:
    """Manages a per-session workspace directory and audit log."""

    def __init__(self, base_dir: Path) -> None:
        self.workspace = base_dir / f"session_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        self.workspace.mkdir(parents=True, exist_ok=True)

    def _save_models(self, filename: str, records: list[Any]) -> Path:
        path = self.workspace / filename
        path.write_bytes(_ADAPTERS[filename].dump_json(records, indent=2))
        return path

    def _load_models(self, filename: str) -> list[Any]:
        path = self.workspace / filename
        if not path.exists():
            raise FileNotFoundError(f"{filename} not found in {self.workspace}")
        return _ADAPTERS[filename].validate_json(path.read_bytes())

    def save_annotations(self, records: list[AnnotationRecord]) -> Path:
        return self._save_models("annotations.json", records)

    def load_annotations(self) -> list[AnnotationRecord]:
        return self._load_models("annotations.json")

    def save_fields(self, records: list[FieldRecord]) -> Path:
        return self._save_models("fields.json", records)

    def load_fields(self) -> list[FieldRecord]:
        return self._load_models("fields.json")

    def save_matches(self, records: list[MatchRecord]) -> Path:
        return self._save_models("matches.json", records)

    def load_matches(self) -> list[MatchRecord]:
        return self._load_models("matches.json")

    def save_arrows(self, records: list[ArrowRecord]) -> Path:
        return self._save_models("arrows.json", records)

    def load_arrows(self) -> list[ArrowRecord]:
        return self._load_models("arrows.json")

    def save_arrow_matches(self, records: list[ArrowMatch]) -> Path:
        return self._save_models("arrow_matches.json", records)

    def load_arrow_matches(self) -> list[ArrowMatch]:
        return self._load_models("arrow_matches.json")

    def save_qc_report(self, report: dict) -> Path:
        path = self.workspace / "qc_report.json"
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return path

    def load_qc_report(self) -> dict:
        path = self.workspace / "qc_report.json"
        if not path.exists():
            raise FileNotFoundError(f"qc_report.json not found in {self.workspace}")
        return json.loads(path.read_text(encoding="utf-8"))

    def log_action(self, action: str, details: dict) -> None:
        log_path = self.workspace / "audit_log.json"
        existing = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
        entry = {"timestamp": datetime.now(timezone.utc).isoformat(), "action": action, **copy.deepcopy(details)}
        log_path.write_text(json.dumps(existing + [entry], indent=2), encoding="utf-8")

    def copy_profile(self, profile_path: Path) -> None:
        shutil.copy2(profile_path, self.workspace / "active_profile.yaml")

    @classmethod
    def open(cls, workspace: Path) -> "Session":
        instance = cls.__new__(cls)
        instance.workspace = workspace
        return instance

    @classmethod
    def list_sessions(cls, base_dir: Path) -> list[str]:
        if not base_dir.is_dir():
            return []
        return sorted(
            (d.name for d in base_dir.iterdir() if d.is_dir() and d.name.startswith("session_")),
            reverse=True,
        )

    @classmethod
    def latest(cls, base_dir: Path) -> "Session | None":
        for name in cls.list_sessions(base_dir):
            candidate = base_dir / name
            if (candidate / "annotations.json").exists():
                return cls.open(candidate)
        return None

    @classmethod
    def rename(cls, workspace: Path, new_name: str) -> Path:
        new_path = workspace.parent / new_name
        workspace.rename(new_path)
        return new_path

    @classmethod
    def delete(cls, workspace: Path) -> None:
        shutil.rmtree(workspace)
