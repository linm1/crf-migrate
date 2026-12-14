"""Stage 4B tests for deepened shared UI seams in ui/components.py."""
from __future__ import annotations

from pathlib import Path
import ast
from types import SimpleNamespace
from unittest.mock import MagicMock

import fitz
import pytest

from src.csv_handler import import_matches_csv
from src.models import AnnotationRecord, FieldRecord, MatchRecord
import ui.components as components
import ui.phase1_review as phase1_review


def _make_st_mock(*, upload=None, button_key: str | None = None) -> MagicMock:
    st = MagicMock()
    st.session_state = {}
    ctx = MagicMock()
    ctx.__enter__ = MagicMock(return_value=ctx)
    ctx.__exit__ = MagicMock(return_value=False)
    st.container.return_value = ctx

    def fake_columns(spec, **kw):
        n = spec if isinstance(spec, int) else len(spec)
        cols = []
        for _ in range(n):
            c = MagicMock()
            c.__enter__ = MagicMock(return_value=c)
            c.__exit__ = MagicMock(return_value=False)
            c.button.side_effect = lambda label, key=None, **bkw: key == button_key
            cols.append(c)
        return cols

    st.columns.side_effect = fake_columns
    st.file_uploader.return_value = upload
    st.button.side_effect = lambda label, key=None, **kw: key == button_key
    return st


# ---------------------------------------------------------------------------
# run_with_loader
# ---------------------------------------------------------------------------


def test_run_with_loader_success_and_clears_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    st = _make_st_mock()
    placeholder = MagicMock()
    st.empty.return_value = placeholder
    cleared: list[object] = []

    monkeypatch.setattr(components, "st", st)
    monkeypatch.setattr(components, "loader_html", lambda msg: f"<div>{msg}</div>")
    monkeypatch.setattr(components, "clear_loader", lambda ph: cleared.append(ph))

    res, err = components.run_with_loader("Working…", lambda: {"ok": 42})

    assert res == {"ok": 42}
    assert err is None
    placeholder.html.assert_called_once_with("<div>Working…</div>")
    assert cleared == [placeholder]


def test_run_with_loader_returns_exception_and_always_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    st = _make_st_mock()
    placeholder = MagicMock()
    st.empty.return_value = placeholder
    cleared: list[object] = []

    monkeypatch.setattr(components, "st", st)
    monkeypatch.setattr(components, "loader_html", lambda msg: f"<div>{msg}</div>")
    monkeypatch.setattr(components, "clear_loader", lambda ph: cleared.append(ph))

    def boom() -> None:
        raise ValueError("bad input")

    res, err = components.run_with_loader("Failing…", boom)

    assert res is None
    assert isinstance(err, ValueError)
    assert str(err) == "bad input"
    assert cleared == [placeholder]


# ---------------------------------------------------------------------------
# resolve_total_pages
# ---------------------------------------------------------------------------


def test_resolve_total_pages_valid_pdf_and_fallbacks(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample.pdf"
    doc = fitz.Document()
    try:
        for _ in range(4):
            doc.new_page(width=400, height=500)
        doc.save(str(pdf_path))
    finally:
        doc.close()

    records = [SimpleNamespace(page=2), SimpleNamespace(page=7)]
    assert components.resolve_total_pages(pdf_path, records) == 4

    # Missing PDF falls back to max record page
    assert components.resolve_total_pages(tmp_path / "missing.pdf", records) == 7
    assert components.resolve_total_pages(None, records) == 7

    # Corrupt PDF falls back to max record page (or 1 when empty)
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"not a pdf")
    assert components.resolve_total_pages(bad_pdf, records) == 7
    assert components.resolve_total_pages(bad_pdf, []) == 1


# ---------------------------------------------------------------------------
# render_csv_toolbar
# ---------------------------------------------------------------------------


def _fake_record(rec_id: str, val: str) -> SimpleNamespace:
    return SimpleNamespace(id=rec_id, val=val)


def test_render_csv_toolbar_exports_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    st = _make_st_mock()
    monkeypatch.setattr(components, "st", st)
    session = SimpleNamespace(workspace=tmp_path)
    records = [_fake_record("r1", "alpha")]

    def fake_export(recs, path: Path) -> None:
        path.write_bytes(f"id,val\n{recs[0].id},{recs[0].val}\n".encode("utf-8"))

    components.render_csv_toolbar(
        "Phase 1: Extract Annotations",
        "p1",
        records,
        session,
        "annotations",
        fake_export,
        lambda p, r: (r, []),
        lambda r: None,
        [3, 4],
    )

    dl_kwargs = st.download_button.call_args.kwargs
    assert dl_kwargs["data"] == b"id,val\nr1,alpha\n"
    assert dl_kwargs["file_name"] == "annotations.csv"
    assert dl_kwargs["key"] == "p1_export_btn"
    assert dl_kwargs["disabled"] is False


def test_render_csv_toolbar_import_without_missing_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upload = MagicMock()
    upload.read.return_value = b"id,val\nr1,updated\n"
    st = _make_st_mock(upload=upload)
    st.session_state = {"phases_complete": {1: True, 2: True, 3: True, 4: True}}
    monkeypatch.setattr(components, "st", st)

    session = SimpleNamespace(workspace=tmp_path)
    existing = [_fake_record("r1", "old")]
    updated = [_fake_record("r1", "updated")]
    saved: list[list] = []

    components.render_csv_toolbar(
        "Phase 1: Extract Annotations",
        "p1",
        existing,
        session,
        "annotations",
        lambda r, p: p.write_bytes(b""),
        lambda p, r: (updated, []),
        saved.append,
        [3, 4],
    )

    assert saved == [updated]
    assert st.session_state["annotations"] == updated
    assert st.session_state["phases_complete"][3] is False
    assert st.session_state["phases_complete"][4] is False
    st.rerun.assert_called_once()


def test_render_csv_toolbar_missing_ids_confirm_and_keep_vs_immediate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = [_fake_record("r1", "a"), _fake_record("r2", "b")]
    updated = [_fake_record("r1", "a-new"), _fake_record("r2", "b")]

    # Confirm (remove missing)
    upload = MagicMock()
    upload.read.return_value = b"id,val\nr1,a-new\n"
    st_confirm = _make_st_mock(upload=upload, button_key="p2_csv_confirm")
    st_confirm.session_state = {"phases_complete": {3: True, 4: True}}
    monkeypatch.setattr(components, "st", st_confirm)
    saved_confirm: list[list] = []

    components.render_csv_toolbar(
        "Phase 2: Extract Fields",
        "p2",
        existing,
        SimpleNamespace(workspace=tmp_path),
        "fields",
        lambda r, p: p.write_bytes(b""),
        lambda p, r: (updated, ["r2"]),
        saved_confirm.append,
        [3, 4],
        confirm_missing=True,
    )
    assert saved_confirm == [[_fake_record("r1", "a-new")]]
    st_confirm.warning.assert_called_once()
    st_confirm.rerun.assert_called_once()

    # Keep all
    upload2 = MagicMock()
    upload2.read.return_value = b"id,val\nr1,a-new\n"
    st_keep = _make_st_mock(upload=upload2, button_key="p2_csv_keep")
    st_keep.session_state = {"phases_complete": {3: True, 4: True}}
    monkeypatch.setattr(components, "st", st_keep)
    saved_keep: list[list] = []

    components.render_csv_toolbar(
        "Phase 2: Extract Fields",
        "p2",
        existing,
        SimpleNamespace(workspace=tmp_path),
        "fields",
        lambda r, p: p.write_bytes(b""),
        lambda p, r: (updated, ["r2"]),
        saved_keep.append,
        [3, 4],
        confirm_missing=True,
    )
    assert saved_keep == [updated]
    st_keep.rerun.assert_called_once()

    # Immediate save (Phase 3 behavior: confirm_missing=False)
    upload3 = MagicMock()
    upload3.read.return_value = b"id,val\nr1,a-new\n"
    st_imm = _make_st_mock(upload=upload3)
    st_imm.session_state = {"phases_complete": {4: True}}
    monkeypatch.setattr(components, "st", st_imm)
    saved_imm: list[list] = []

    components.render_csv_toolbar(
        "Phase 3: Match Annotations to Fields",
        "p3",
        existing,
        SimpleNamespace(workspace=tmp_path),
        "matches",
        lambda r, p: p.write_bytes(b""),
        lambda p, r: (updated, ["r2"]),
        saved_imm.append,
        [4],
        confirm_missing=False,
        empty_import_message="Run matching first before importing a CSV.",
    )
    assert saved_imm == [updated]
    st_imm.warning.assert_called_once()
    st_imm.rerun.assert_called_once()


def test_render_csv_toolbar_idempotent_across_reruns_and_resets_on_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"id,val\nr1,updated\n"
    upload = SimpleNamespace(
        file_id="upload-1",
        name="annotations.csv",
        getvalue=lambda: payload,
        read=MagicMock(side_effect=AssertionError("getvalue should be preferred")),
    )
    st = _make_st_mock(upload=upload)
    st.session_state = {"phases_complete": {1: True, 2: True, 3: True, 4: True}}
    monkeypatch.setattr(components, "st", st)

    session = SimpleNamespace(workspace=tmp_path)
    existing = [_fake_record("r1", "old")]
    updated = [_fake_record("r1", "updated")]
    import_calls = 0
    saved: list[list] = []

    def fake_import(p: Path, r: list) -> tuple[list, list[str]]:
        nonlocal import_calls
        import_calls += 1
        return updated, []

    def render_once() -> None:
        components.render_csv_toolbar(
            "Phase 1: Extract Annotations",
            "p1",
            existing,
            session,
            "annotations",
            lambda r, p: p.write_bytes(b""),
            fake_import,
            saved.append,
            [3, 4],
        )

    render_once()
    assert import_calls == 1
    assert saved == [updated]
    assert "_p1_csv_sig" in st.session_state
    assert st.rerun.call_count == 1

    # Simulated Streamlit rerun while the same file remains mounted in file_uploader
    render_once()
    assert import_calls == 1
    assert len(saved) == 1
    assert st.rerun.call_count == 1

    # Clearing the uploader removes the signature guard so re-uploading imports again
    st.file_uploader.return_value = None
    render_once()
    assert "_p1_csv_sig" not in st.session_state

    st.file_uploader.return_value = upload
    render_once()
    assert import_calls == 2
    assert len(saved) == 2
    assert st.rerun.call_count == 2


def test_render_csv_toolbar_malformed_csv_shows_error_without_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_csv = (
        b"annotation_id,field_id,match_type,confidence,status,target_page,target_rect,user_notes\n"
        b'a1,f1,exact,1.0,approved,1,"[1.0, 2.0",oops\n'
    )
    upload = SimpleNamespace(file_id="bad-1", name="bad.csv", getvalue=lambda: bad_csv)
    st = _make_st_mock(upload=upload)
    original_matches = [
        MatchRecord(
            annotation_id="a1",
            field_id="f1",
            match_type="exact",
            confidence=1.0,
            status="approved",
            target_page=1,
            target_rect=[0.0, 0.0, 10.0, 10.0],
        )
    ]
    st.session_state = {"matches": original_matches, "phases_complete": {3: True, 4: False}}
    monkeypatch.setattr(components, "st", st)

    saved: list[list] = []
    components.render_csv_toolbar(
        "Phase 3: Match Annotations to Fields",
        "p3",
        original_matches,
        SimpleNamespace(workspace=tmp_path),
        "matches",
        lambda r, p: p.write_bytes(b""),
        import_matches_csv,
        saved.append,
        [4],
        confirm_missing=False,
    )

    st.error.assert_called_once()
    assert "CSV import failed:" in st.error.call_args.args[0]
    assert saved == []
    st.rerun.assert_not_called()
    assert st.session_state["matches"] == original_matches


def test_render_field_editor_list_uses_stable_id_widget_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def render_and_capture(fields_list: list[FieldRecord]) -> tuple[list[str], list[str]]:
        container_keys: list[str] = []
        widget_keys: list[str] = []
        st = _make_st_mock()

        def capture_container(*args, **kwargs):
            if "key" in kwargs and kwargs["key"] is not None:
                container_keys.append(kwargs["key"])
            return st.container.return_value

        def capture_widget(*args, **kwargs):
            if "key" in kwargs and kwargs["key"] is not None:
                widget_keys.append(kwargs["key"])
            return args[1] if len(args) > 1 else kwargs.get("value", "")

        def capture_columns(spec, **kwargs):
            n = spec if isinstance(spec, int) else len(spec)
            cols = []
            for _ in range(n):
                c = MagicMock()
                c.__enter__ = MagicMock(return_value=c)
                c.__exit__ = MagicMock(return_value=False)
                c.button.side_effect = lambda label, key=None, **bkw: (
                    widget_keys.append(key) if key else None
                ) and False
                cols.append(c)
            return cols

        def _record_false_button(label, key=None, **kw):
            if key is not None:
                widget_keys.append(key)
            return False

        st.container.side_effect = capture_container
        st.text_input.side_effect = capture_widget
        st.selectbox.side_effect = lambda label, options, index=0, key=None, **kw: (
            widget_keys.append(key) if key else None
        ) or options[index]
        st.columns.side_effect = capture_columns
        st.button.side_effect = _record_false_button
        monkeypatch.setattr(components, "st", st)

        components.render_field_editor_list(
            fields_list,
            1,
            nav_key="p2_nav",
            prefix="p2",
            on_save=lambda idx, rec: None,
            on_delete=lambda idx: None,
        )
        return container_keys, widget_keys

    f_a = FieldRecord(id="id-alpha", page=1, label="Alpha", rect=[0.0, 0.0, 10.0, 10.0], field_type="text_field")
    f_b = FieldRecord(id="id-beta", page=1, label="Beta", rect=[0.0, 20.0, 10.0, 30.0], field_type="text_field")

    c_before, w_before = render_and_capture([f_a, f_b])
    beta_c_before = [k for k in c_before if "id-beta" in k]
    beta_w_before = [k for k in w_before if "id-beta" in k]
    assert beta_c_before == ["p2_field_p1_id-beta"]
    assert len(beta_w_before) == 6

    # After deleting f_a, f_b shifts to position 0 but retains its exact ID-based widget keys
    c_after, w_after = render_and_capture([f_b])
    assert [k for k in c_after if "p2_field_" in k] == beta_c_before
    assert [k for k in w_after if "p2_f_" in k] == beta_w_before

    # Adversarial colliding IDs stay strictly unique across both x__1/x/x and x_2/x/x
    for ids in (("x__1", "x", "x"), ("x_2", "x", "x")):
        colliding = [
            FieldRecord(id=rid, page=1, label=f"L{i}", rect=[0.0, float(i), 10.0, float(i + 5)], field_type="text_field")
            for i, rid in enumerate(ids)
        ]
        c_col, w_col = render_and_capture(colliding)
        field_containers = [k for k in c_col if "p2_field_" in k]
        field_widgets = [k for k in w_col if "p2_f_" in k]
        assert len(field_containers) == 3 and len(set(field_containers)) == 3
        assert len(field_widgets) == 18 and len(set(field_widgets)) == 18


def test_phase1_review_panel_uses_combined_pages_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    annots = [
        AnnotationRecord(
            id="a1",
            page=2,
            content="AGE",
            domain="DM",
            category="sdtm_mapping",
            matched_rule="test",
            rect=[0.0, 0.0, 10.0, 10.0],
        ),
    ]
    src_fields = [
        FieldRecord(id="f1", page=7, label="Later Field", rect=[0.0, 0.0, 10.0, 10.0], field_type="text_field"),
    ]
    assert components.resolve_total_pages(None, [*annots, *src_fields]) == 7

    st = _make_st_mock()
    st.form_submit_button.return_value = False
    tab1, tab2 = MagicMock(), MagicMock()
    for tab in (tab1, tab2):
        tab.__enter__ = MagicMock(return_value=tab)
        tab.__exit__ = MagicMock(return_value=False)
    st.tabs.return_value = (tab1, tab2)
    monkeypatch.setattr(phase1_review, "st", st)

    nav_calls: list[tuple[int, str]] = []

    def spy_nav(total_pages: int, key: str) -> int:
        nav_calls.append((total_pages, key))
        return 1

    monkeypatch.setattr(phase1_review, "render_page_navigator_windowed", spy_nav)
    monkeypatch.setattr(
        phase1_review,
        "render_field_editor_list",
        lambda fields, total_pages, **kw: nav_calls.append((total_pages, kw["nav_key"])),
    )

    phase1_review._render_review_panel(annots, src_fields, None, None)
    assert nav_calls == [(7, "p1_annot_nav"), (7, "p1_fields_nav")]


def test_app_session_switch_clears_source_fields_and_csv_sigs(
    tmp_path: Path,
) -> None:
    app_path = Path(__file__).resolve().parent.parent / "app.py"
    source = app_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    clearable: list[str] = []
    fn_nodes: dict[str, ast.AST] = {}
    loaders_node = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "CLEARABLE_STATE_KEYS":
                    clearable = ast.literal_eval(node.value)
                elif isinstance(target, ast.Name) and target.id == "_ARTIFACT_LOADERS":
                    loaders_node = node.value
        elif isinstance(node, ast.FunctionDef) and node.name in ("_load_session_into_state", "_switch_session"):
            fn_nodes[node.name] = node

    assert {"source_fields", "_p1_csv_sig", "_p2_csv_sig", "_p3_csv_sig"} <= set(clearable)

    # Execute _ARTIFACT_LOADERS, _load_session_into_state, and _switch_session with mocked st
    st_mock = SimpleNamespace(
        session_state={
            "source_fields": [_fake_record("stale", "x")],
            "_p1_csv_sig": ("u1", "a.csv", "hash"),
            "_p2_csv_sig": ("u2", "b.csv", "hash"),
            "_p3_csv_sig": ("u3", "c.csv", "hash"),
        }
    )
    ns: dict = {
        "st": st_mock,
        "Session": object,
        "ValidationError": ValueError,
        "CLEARABLE_STATE_KEYS": clearable,
    }
    ns["_ARTIFACT_LOADERS"] = eval(compile(ast.Expression(loaders_node), str(app_path), "eval"), ns)
    mod_code = compile(
        ast.Module(body=[fn_nodes["_load_session_into_state"], fn_nodes["_switch_session"]], type_ignores=[]),
        str(app_path),
        "exec",
    )
    exec(mod_code, ns)

    ws = tmp_path / "session_20260425_120000"
    ws.mkdir()
    fake_sess = SimpleNamespace(
        workspace=ws,
        load_annotations=lambda: [],
        load_fields=lambda: [],
        load_matches=lambda: [],
        load_qc_report=lambda: None,
        load_arrows=lambda: [],
        load_arrow_matches=lambda: [],
    )
    ns["_switch_session"](fake_sess, clear=True)

    assert st_mock.session_state["source_fields"] == []
    assert "_p1_csv_sig" not in st_mock.session_state
    assert "_p2_csv_sig" not in st_mock.session_state
    assert "_p3_csv_sig" not in st_mock.session_state

    # Renaming the active workspace passes clear=False and must preserve source_fields
    kept_fields = [_fake_record("sf1", "kept")]
    st_mock.session_state["source_fields"] = kept_fields
    renamed_ws = tmp_path / "session_20260425_120500"
    renamed_ws.mkdir()
    renamed_sess = SimpleNamespace(
        workspace=renamed_ws,
        load_annotations=lambda: [],
        load_fields=lambda: [],
        load_matches=lambda: [],
        load_qc_report=lambda: None,
        load_arrows=lambda: [],
        load_arrow_matches=lambda: [],
    )
    ns["_switch_session"](renamed_sess, clear=False)
    assert st_mock.session_state["source_fields"] == kept_fields
