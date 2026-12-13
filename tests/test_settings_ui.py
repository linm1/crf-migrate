"""Settings drawer helpers: path display and saving the theme choice."""
from pathlib import PureWindowsPath, PurePosixPath
from types import SimpleNamespace

import ui.settings as settings
from src.preferences import load_preferences


def test_windows_path_keeps_backslashes_and_breaks_after_them():
    html = settings.breakable_path(PureWindowsPath(r"C:\Users\a_b\sessions"))

    assert html == ("C&#58;&#92;<wbr>Users&#92;<wbr>a&#95;b&#92;<wbr>sessions")


def test_posix_path_escapes_markup():
    html = settings.breakable_path(PurePosixPath("/home/x<y>&z/s"))

    assert "<y>" not in html and "&z" not in html
    assert html.startswith("&#47;<wbr>home&#47;<wbr>")


def _fake_session(monkeypatch, state, tmp_path):
    monkeypatch.setattr(settings, "st", SimpleNamespace(session_state=state))
    monkeypatch.setattr(settings, "current_theme", lambda: state.get("ui_theme", "system"))
    path = tmp_path / "preferences.json"
    real_save = settings.save_preferences
    monkeypatch.setattr(settings, "save_preferences", lambda prefs: real_save(prefs, path))
    return path


def test_picking_a_theme_applies_and_saves_it(monkeypatch, tmp_path):
    state = {"ui_theme": "system", "ui_theme_pick": "dark"}
    path = _fake_session(monkeypatch, state, tmp_path)

    settings._on_theme_pick()

    assert state["ui_theme"] == "dark"
    assert load_preferences(path).theme == "dark"
    assert state["ui_prefs_save_failed"] is False


def test_clearing_the_selection_keeps_the_current_theme(monkeypatch, tmp_path):
    state = {"ui_theme": "light", "ui_theme_pick": None}
    path = _fake_session(monkeypatch, state, tmp_path)

    settings._on_theme_pick()

    assert state["ui_theme_pick"] == "light"
    assert not path.exists()


def test_failed_save_still_applies_theme_and_flags_it(monkeypatch, tmp_path):
    state = {"ui_theme": "system", "ui_theme_pick": "light"}
    _fake_session(monkeypatch, state, tmp_path)

    def fail(prefs):
        raise OSError("read-only")

    monkeypatch.setattr(settings, "save_preferences", fail)

    settings._on_theme_pick()

    assert state["ui_theme"] == "light"
    assert state["ui_prefs_save_failed"] is True
