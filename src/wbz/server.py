from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import urlparse

from .db import Database
from .orchestrator import Orchestrator


class WBZHTTPServer(ThreadingHTTPServer):
    database: Database
    orchestrator: Orchestrator


class Handler(BaseHTTPRequestHandler):
    server: WBZHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'",
        )

    def _loopback_request(self) -> bool:
        host = self.headers.get("Host", "")
        hostname = host.rsplit(":", 1)[0].strip("[]").lower()
        return hostname in {"127.0.0.1", "localhost", "::1"}

    def _write_request_allowed(self) -> tuple[bool, str]:
        if not self._loopback_request():
            return False, "loopback Host header required"
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return False, "application/json is required"
        fetch_site = self.headers.get("Sec-Fetch-Site", "").lower()
        if fetch_site == "cross-site":
            return False, "cross-site writes are forbidden"
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
                "127.0.0.1",
                "localhost",
                "::1",
            }:
                return False, "external Origin is forbidden"
        return True, ""

    def _json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 1_000_000:
            raise ValueError("request body too large")
        raw = self.rfile.read(length) if length else b"{}"
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def do_GET(self) -> None:  # noqa: N802
        if not self._loopback_request():
            self._json({"error": "loopback Host header required"}, HTTPStatus.FORBIDDEN)
            return
        path = urlparse(self.path).path
        if path == "/":
            body = files("wbz.static").joinpath("index.html").read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/static/app.js":
            body = files("wbz.static").joinpath("app.js").read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/v1/status":
            self._json(self.server.orchestrator.dashboard_snapshot())
            return
        if path == "/api/v1/health":
            self._json({"status": "ok", "control_mode": self.server.database.get_control_mode()})
            return
        self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        try:
            allowed, reason = self._write_request_allowed()
            if not allowed:
                status = (
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE
                    if reason == "application/json is required"
                    else HTTPStatus.FORBIDDEN
                )
                self._json({"error": reason}, status)
                return
            path = urlparse(self.path).path
            body = self._read_json()
            if path == "/api/v1/control":
                action = body.get("action")
                mapping = {"pause": "paused", "resume": "running", "stop": "stopped"}
                if action not in mapping:
                    raise ValueError("action must be pause, resume, or stop")
                self.server.database.set_control_mode(mapping[action])
                self._json({"mode": mapping[action]})
                return
            if path == "/api/v1/goals":
                statement = str(body.get("statement", "")).strip()
                repository = str(body.get("repository", "")).strip()
                if not statement or not repository:
                    raise ValueError("statement and repository are required")
                self._json(
                    self.server.orchestrator.submit(statement, repository),
                    HTTPStatus.CREATED,
                )
                return
            if path.startswith("/api/v1/tasks/") and path.endswith("/rollback"):
                task_id = path.split("/")[4]
                self._json(self.server.orchestrator.rollback_task(task_id))
                return
            if path.startswith("/api/v1/tasks/") and path.endswith("/release"):
                task_id = path.split("/")[4]
                self._json(self.server.orchestrator.release_task(task_id))
                return
            if path.startswith("/api/v1/goals/"):
                goal_id = path.split("/")[4]
                self._json(
                    self.server.database.update_goal(goal_id, str(body.get("statement", "")))
                )
                return
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        except (ValueError, KeyError, RuntimeError, json.JSONDecodeError) as error:
            self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)


def serve(
    database: Database,
    orchestrator: Orchestrator,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> None:
    server = create_server(database, orchestrator, host, port)
    print(f"WBZ dashboard: http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def create_server(
    database: Database,
    orchestrator: Orchestrator,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> WBZHTTPServer:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("WBZ v0.1 dashboard must bind to loopback")
    server = WBZHTTPServer((host, port), Handler)
    server.database = database
    server.orchestrator = orchestrator
    return server
