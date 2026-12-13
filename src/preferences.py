"""App-level user preferences, kept in one small JSON file outside any workspace."""
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

PREFERENCES_PATH = Path.home() / ".crf-migrate" / "preferences.json"


class Preferences(BaseModel):
    theme: Literal["light", "dark", "system"] = "system"


def load_preferences(path: Path = PREFERENCES_PATH) -> Preferences:
    """Return saved preferences; defaults if the file is missing, unreadable or invalid."""
    try:
        return Preferences.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return Preferences()


def save_preferences(prefs: Preferences, path: Path = PREFERENCES_PATH) -> None:
    """Write atomically, so a crash or a second tab never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".preferences.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(prefs.model_dump_json(indent=2))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
