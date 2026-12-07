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

    def call(path, data=None, method=None, raw=False):
        if isinstance(data, (dict, type(None))) and not raw:
            body = json.dumps(data or {}).encode() if method == "POST" or data is not None else None
        else:
            body = data
        req = urllib.request.Request(base + path, data=body, method=method or ("POST" if body is not None else "GET"))
        try:
            with urllib.request.urlopen(req) as r:
                payload = r.read()
                return r.status, r.headers.get("Content-Type", ""), payload
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", ""), e.read()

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
