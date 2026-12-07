"""Standalone web UI server: JSON API + static files. Run: python -m web.server [--port N]."""
from __future__ import annotations

import argparse
import json
import logging
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from web.pipeline import MAX_UPLOAD, ApiError, State

log = logging.getLogger("web.server")
STATIC = (Path(__file__).resolve().parent / "static").resolve()
HOST = "127.0.0.1"
MAX_JSON = 1024 * 1024
PHASE_RUNNERS = {"1": "run_phase1", "2": "run_phase2", "3": "run_phase3", "4": "run_phase4"}


class Handler(BaseHTTPRequestHandler):
    server_version = "crf-web"
    state: State  # set on the server class by make_server

    def log_message(self, fmt, *args):  # route access log through logging
        log.info("%s %s", self.address_string(), fmt % args)

    # ----- plumbing ------------------------------------------------------
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict, status: int = 200) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _body(self, limit: int) -> bytes:
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "Bad Content-Length.")
        if n < 0 or n > limit:
            raise ApiError(413, f"Body too large (max {limit // (1024 * 1024) or 1} MB).")
        return self.rfile.read(n)

    def _json_body(self) -> dict:
        try:
            data = json.loads(self._body(MAX_JSON) or b"{}")
        except json.JSONDecodeError:
            raise ApiError(400, "Invalid JSON.")
        if not isinstance(data, dict):
            raise ApiError(400, "JSON object expected.")
        return data

    def _guard(self, fn) -> None:
        try:
            fn()
        except ApiError as e:
            self._json({"ok": False, "error": e.message}, e.status)
        except Exception:
            log.exception("unhandled error on %s", self.path)
            self._json({"ok": False, "error": "Internal server error (see server log)."}, 500)

    # ----- routes --------------------------------------------------------
    def do_GET(self) -> None:
        self._guard(self._get)

    def do_POST(self) -> None:
        self._guard(self._post)

    def _get(self) -> None:
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not url.path.startswith("/api/"):
            return self._static(url.path)
        st = self.state
        with st.lock:
            if url.path == "/api/state":
                return self._json(st.view())
            if url.path == "/api/matches":
                return self._json({"ok": True, "matches": st.matches_view(), "fields": st.fields_view()})
            if url.path == "/api/page.png":
                png = st.render_page(q.get("doc", ""), self._int(q.get("page"), "page"),
                                     self._int(q.get("dpi", "100"), "dpi"))
                return self._send(200, png, "image/png")
            if url.path == "/api/download":
                path, name, ctype = st.download_path(q.get("what", ""))
                return self._send(200, path.read_bytes(), ctype,
                                  {"Content-Disposition": f'attachment; filename="{name}"'})
        raise ApiError(404, "Not found.")

    def _post(self) -> None:
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")
        st = self.state
        if url.path == "/api/upload":
            data = self._body(MAX_UPLOAD)  # read outside the lock: slow clients must not block others
            with st.lock:
                st.save_upload(q.get("doc", ""), data)
                return self._json(st.view())
        body = self._json_body()
        with st.lock:
            if parts[:2] == ["api", "phase"] and len(parts) == 3 and parts[2] in PHASE_RUNNERS:
                getattr(st, PHASE_RUNNERS[parts[2]])()
            elif url.path == "/api/profile":
                st.set_profile(str(body.get("name", "")))
            elif url.path == "/api/matches/status":
                st.set_status(str(body.get("annotation_id", "")), str(body.get("status", "")))
            elif url.path == "/api/matches/approve_exact":
                st.approve_exact()
            elif url.path == "/api/matches/assign":
                st.assign(str(body.get("annotation_id", "")), str(body.get("field_id", "")))
            else:
                raise ApiError(404, "Not found.")
            self._json(st.view())

    @staticmethod
    def _int(value: str | None, name: str) -> int:
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise ApiError(400, f"{name} must be an integer.")

    def _static(self, req_path: str) -> None:
        rel = "index.html" if req_path in ("", "/") else req_path.lstrip("/")
        target = (STATIC / rel).resolve()
        if not target.is_relative_to(STATIC) or not target.is_file():
            raise ApiError(404, "Not found.")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)


def make_server(port: int = 8600, sessions_dir: Path | None = None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"state": State(sessions_dir)})
    return ThreadingHTTPServer((HOST, port), handler)


def main() -> None:
    ap = argparse.ArgumentParser(description="CRF-Migrate web UI")
    ap.add_argument("--port", type=int, default=8600)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    srv = make_server(args.port)
    log.info("Serving on http://%s:%d", HOST, args.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
