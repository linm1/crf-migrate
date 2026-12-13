"""Preferences file: defaults, round trip, and recovery from bad files."""
import pytest

from src.preferences import Preferences, load_preferences, save_preferences


def test_missing_file_gives_system_theme(tmp_path):
    assert load_preferences(tmp_path / "nope" / "preferences.json").theme == "system"


@pytest.mark.parametrize("content", [b"", b"{not json", b'{"theme": "sepia"}', b"[]"])
def test_bad_file_falls_back_to_defaults(tmp_path, content):
    path = tmp_path / "preferences.json"
    path.write_bytes(content)
    assert load_preferences(path) == Preferences()


def test_save_creates_folder_and_round_trips(tmp_path):
    path = tmp_path / "new" / "preferences.json"
    save_preferences(Preferences(theme="dark"), path)
    assert load_preferences(path).theme == "dark"
    assert [p.name for p in path.parent.iterdir()] == ["preferences.json"]  # no temp file left


def test_save_replaces_previous_choice(tmp_path):
    path = tmp_path / "preferences.json"
    save_preferences(Preferences(theme="dark"), path)
    save_preferences(Preferences(theme="light"), path)
    assert load_preferences(path).theme == "light"


def test_failed_write_leaves_old_file_and_no_temp(tmp_path, monkeypatch):
    path = tmp_path / "preferences.json"
    save_preferences(Preferences(theme="dark"), path)

    def boom(*_args):
        raise OSError("disk full")

    monkeypatch.setattr("src.preferences.os.replace", boom)
    with pytest.raises(OSError):
        save_preferences(Preferences(theme="light"), path)
    assert load_preferences(path).theme == "dark"
    assert [p.name for p in tmp_path.iterdir()] == ["preferences.json"]
