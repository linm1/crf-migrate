"""End-to-end test of the standalone web UI API (stdlib urllib against a live server thread)."""
import json
import threading
import urllib.error
import urllib.request

import fitz
import pytest

from web.server import make_server

FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


@pytest.fixture()
def api(tmp_path):
    srv = make_server(0, sessions_dir=tmp_path / "sessions")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, data=None, method=None, raw=False, headers=None):
        if isinstance(data, (dict, type(None))) and not raw:
            body = json.dumps(data or {}).encode() if method == "POST" or data is not None else None
        else:
            body = data
        req = urllib.request.Request(base + path, data=body, headers=headers or {},
                                     method=method or ("POST" if body is not None else "GET"))
        try:
            with urllib.request.urlopen(req) as r:
                payload = r.read()
                return r.status, r.headers.get("Content-Type", ""), payload
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", ""), e.read()

    call.port = srv.server_address[1]
    yield call
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def blank_target(tmp_path):
    """Target CRF = the sample aCRF with its annotations stripped."""
    doc = fitz.open(str(FIXTURES / "sample_acrf.pdf"))
    for page in doc:
        for annot in list(page.annots() or []):
            page.delete_annot(annot)
    out = tmp_path / "target.pdf"
    doc.save(str(out))
    doc.close()
    return out.read_bytes()


def jget(call, path):
    status, _, body = call(path)
    return status, json.loads(body)


def jpost(call, path, data=None):
    status, _, body = call(path, data if data is not None else {}, method="POST")
    return status, json.loads(body)


def test_full_flow_and_security(api, blank_target):
    source = (FIXTURES / "sample_acrf.pdf").read_bytes()

    # static + state
    status, ctype, _ = api("/")
    assert status == 200 and ctype.startswith("text/html")
    status, st = jget(api, "/api/state")
    assert st["profile"] == "cdisc_standard" and set(st["phases"].values()) == {"pending"}

    # security: non-PDF rejected, traversal rejected, unknown doc rejected, no stack trace
    status, _, body = api("/api/upload?doc=source", b"not a pdf", method="POST", raw=True)
    assert status == 400 and json.loads(body)["ok"] is False
    for bad in ("/../pipeline.py", "/..%2fpipeline.py", "/%2e%2e/pipeline.py"):
        assert api(bad)[0] == 404
    assert api("/api/page.png?doc=../x&page=1")[0] == 404
    assert api("/api/download?what=../../etc/passwd")[0] == 404

    # phase gating
    assert jpost(api, "/api/phase/1")[0] == 404  # no source uploaded yet
    status, res = jpost(api, "/api/phase/3")
    assert status == 400 and res["ok"] is False

    # uploads + phases 1, 2, 3
    assert api("/api/upload?doc=source", source, method="POST", raw=True)[0] == 200
    assert api("/api/upload?doc=target", blank_target, method="POST", raw=True)[0] == 200
    status, st = jpost(api, "/api/phase/1")
    assert status == 200 and st["phases"]["1"] == "done" and st["counts"]["annotations"] > 0
    status, st = jpost(api, "/api/phase/2")
    assert st["phases"]["2"] == "done" and st["counts"]["fields"] > 0
    status, st = jpost(api, "/api/phase/3")
    assert st["phases"]["3"] == "done" and st["summary"]["total"] == st["counts"]["annotations"]

    # review: approve exact, toggle one row, manual assign
    status, st = jpost(api, "/api/matches/approve_exact")
    assert st["summary"]["by_status"].get("approved", 0) >= 1
    _, m = jget(api, "/api/matches")
    row, field = m["matches"][0], m["fields"][0]
    status, st = jpost(api, "/api/matches/status", {"annotation_id": row["annotation_id"], "status": "re-pairing"})
    assert status == 200
    status, st = jpost(api, "/api/matches/assign", {"annotation_id": row["annotation_id"], "field_id": field["id"]})
    assert status == 200
    _, m = jget(api, "/api/matches")
    assert m["matches"][0]["match_type"] == "manual" and m["matches"][0]["status"] == "approved"
    assert jpost(api, "/api/matches/status", {"annotation_id": "nope", "status": "approved"})[0] == 404

    # page preview + range validation
    status, ctype, png = api("/api/page.png?doc=source&page=1")
    assert status == 200 and ctype == "image/png" and png.startswith(b"\x89PNG")
    assert api("/api/page.png?doc=source&page=99")[0] == 400
    assert api("/api/page.png?doc=output&page=1")[0] == 404

    # phase 4 + downloads
    status, st = jpost(api, "/api/phase/4")
    assert status == 200 and st["phases"]["4"] == "done" and st["has_output"] and st["qc"]
    status, ctype, pdf = api("/api/download?what=output")
    assert status == 200 and pdf.startswith(b"%PDF-")
    assert json.loads(api("/api/download?what=qc")[2])
    assert api("/api/page.png?doc=output&page=1")[0] == 200

    # invalidation: editing a match marks phase 4 stale and drops the output; rerunning phase 1 stales 3
    jpost(api, "/api/matches/status", {"annotation_id": row["annotation_id"], "status": "re-pairing"})
    _, st = jget(api, "/api/state")
    assert st["phases"]["4"] == "stale" and not st["has_output"]
    status, st = jpost(api, "/api/phase/1")
    assert st["phases"]["3"] == "stale" and st["summary"]["total"] == 0


def _to_phase4(api, blank_target):
    source = (FIXTURES / "sample_acrf.pdf").read_bytes()
    api("/api/upload?doc=source", source, method="POST", raw=True)
    api("/api/upload?doc=target", blank_target, method="POST", raw=True)
    for n in (1, 2, 3):
        assert jpost(api, f"/api/phase/{n}")[0] == 200
    jpost(api, "/api/matches/approve_exact")
    status, st = jpost(api, "/api/phase/4")
    assert status == 200 and st["has_output"]


def test_corrupt_pdf_upload_is_rejected_and_state_stays_healthy(api):
    status, _, body = api("/api/upload?doc=source", b"%PDF-1.4 this is not really a pdf", method="POST", raw=True)
    assert status == 400 and json.loads(body)["error"] == "Could not read that PDF."
    status, st = jget(api, "/api/state")
    assert status == 200 and st["uploads"] == {"source": False, "target": False}


def test_noop_review_actions_keep_phase4_output(api, blank_target):
    _to_phase4(api, blank_target)
    _, m = jget(api, "/api/matches")
    approved = next(r for r in m["matches"] if r["status"] == "approved")
    # approving an already-approved row and re-approving exact (nothing left to change) are no-ops
    assert jpost(api, "/api/matches/status", {"annotation_id": approved["annotation_id"], "status": "approved"})[0] == 200
    assert jpost(api, "/api/matches/approve_exact")[0] == 200
    _, st = jget(api, "/api/state")
    assert st["phases"]["4"] == "done" and st["has_output"] and st["qc"]
    assert api("/api/download?what=output")[0] == 200
    # a real change still invalidates it
    jpost(api, "/api/matches/status", {"annotation_id": approved["annotation_id"], "status": "pending"})
    _, st = jget(api, "/api/state")
    assert st["phases"]["4"] == "stale" and not st["has_output"]


def test_manual_assign_sets_confidence(api, blank_target):
    _to_phase4(api, blank_target)
    _, m = jget(api, "/api/matches")
    row = m["matches"][0]
    jpost(api, "/api/matches/assign", {"annotation_id": row["annotation_id"], "field_id": m["fields"][0]["id"]})
    _, m2 = jget(api, "/api/matches")
    new = next(r for r in m2["matches"] if r["annotation_id"] == row["annotation_id"])
    assert new["match_type"] == "manual" and 0.0 <= new["confidence"] <= 1.0


def test_origin_and_host_checks(api):
    port = api.port
    status, _, body = api("/api/profile", {"name": "cdisc_standard"}, method="POST", headers={"Origin": "http://evil.example"})
    assert status == 403 and json.loads(body)["ok"] is False
    assert api("/api/profile", {"name": "cdisc_standard"}, method="POST",
               headers={"Origin": f"http://localhost:{port}"})[0] == 200
    assert api("/api/profile", {"name": "cdisc_standard"}, method="POST",
               headers={"Origin": f"http://127.0.0.1:{port}"})[0] == 200
    assert api("/api/state", headers={"Host": "evil.example"})[0] == 403


def test_negative_content_length_is_400(api):
    status, _, body = api("/api/profile", b"{}", method="POST", raw=True, headers={"Content-Length": "-1"})
    assert status == 400 and json.loads(body)["error"] == "Bad Content-Length."


def test_state_stays_responsive_during_a_phase_run_and_mutators_get_409(api, blank_target, monkeypatch):
    import web.pipeline as pipeline

    api("/api/upload?doc=source", (FIXTURES / "sample_acrf.pdf").read_bytes(), method="POST", raw=True)
    started, release = threading.Event(), threading.Event()
    real = pipeline.extract_annotations

    def slow(*a, **k):
        started.set()
        assert release.wait(10)
        return real(*a, **k)

    monkeypatch.setattr(pipeline, "extract_annotations", slow)
    result = {}
    t = threading.Thread(target=lambda: result.update(r=jpost(api, "/api/phase/1")))
    t.start()
    try:
        assert started.wait(10)
        assert jget(api, "/api/state")[0] == 200          # not blocked by the run
        assert jpost(api, "/api/phase/1")[0] == 409        # second run refused
        assert api("/api/upload?doc=target", blank_target, method="POST", raw=True)[0] == 409
        assert jpost(api, "/api/profile", {"name": "cdisc_standard"})[0] == 409
    finally:
        release.set()
        t.join(30)
    assert result["r"][0] == 200 and result["r"][1]["phases"]["1"] == "done"
    assert jpost(api, "/api/profile", {"name": "cdisc_standard"})[0] == 200
