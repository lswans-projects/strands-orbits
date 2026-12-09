"""Loopback-only dashboard server on stdlib ``http.server``: JSON routes plus a fixed static allowlist."""

from __future__ import annotations

import json
import logging
import socket
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from .security import (
    CSRF_HEADER,
    SECURITY_HEADERS,
    WRITE_METHODS,
    csrf_matches,
    host_header,
    host_matches,
    new_csrf_token,
    origin_allowed,
)
from .settings import DEFAULT_HOST, DEFAULT_PORT, MAX_BODY_BYTES, DashboardSettings

logger = logging.getLogger(__name__)

Handler = Callable[[Any], tuple[int, Any]]
"""Route handler: takes the decoded JSON body (``None`` if empty), returns ``(status, json_value)``."""

STATIC_ROUTES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
}


@dataclass(frozen=True)
class StaticFile:
    body: bytes
    content_type: str


def static_routes(directory: Path) -> dict[tuple[str, str], Handler]:
    """GET handlers for exactly the ``STATIC_ROUTES`` paths, reading fixed file names under ``directory``."""

    def handler(name: str, content_type: str) -> Handler:
        def serve(_: Any) -> tuple[int, Any]:
            root = directory.resolve()
            target = (root / name).resolve()
            if not target.is_relative_to(root):
                return HTTPStatus.FORBIDDEN, {"error": HTTPStatus.FORBIDDEN.phrase}
            try:
                return HTTPStatus.OK, StaticFile(target.read_bytes(), content_type)
            except OSError:
                return HTTPStatus.NOT_FOUND, {"error": HTTPStatus.NOT_FOUND.phrase}

        return serve

    return {("GET", path): handler(name, content_type) for path, (name, content_type) in STATIC_ROUTES.items()}


class _Listener(ThreadingHTTPServer):
    # Non-daemon handler threads let server_close() wait for in-flight requests.
    daemon_threads = False
    routes: dict[tuple[str, str], Handler]
    csrf_token: str
    expected_host: str


class _IPv6Listener(_Listener):
    address_family = socket.AF_INET6


class _RequestHandler(BaseHTTPRequestHandler):
    # Without this, HTTP/0.9-style and garbage request lines get responses with no headers at all.
    default_request_version = "HTTP/1.0"
    timeout = 10

    def version_string(self) -> str:
        return "strands-orbits-dashboard"

    def end_headers(self) -> None:
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("dashboard %s %r", self.address_string(), format % args)

    def _send_json(self, status: int, payload: Any, headers: Mapping[str, str] | None = None) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8", headers)

    def _send(self, status: int, body: bytes, content_type: str, headers: Mapping[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status: HTTPStatus, headers: Mapping[str, str] | None = None) -> None:
        self.close_connection = True
        self._send_json(status, {"error": status.phrase}, headers)

    def _read_body(self) -> bytes | HTTPStatus:
        if self.headers.get_all("Transfer-Encoding"):
            return HTTPStatus.LENGTH_REQUIRED
        lengths = self.headers.get_all("Content-Length") or []
        if not lengths:
            return b""
        raw = lengths[0].strip()
        if len(lengths) != 1 or not (raw.isascii() and raw.isdigit()):
            return HTTPStatus.BAD_REQUEST
        if len(raw) > len(str(MAX_BODY_BYTES)) or int(raw) > MAX_BODY_BYTES:
            return HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        length = int(raw)
        body = self.rfile.read(length)
        return body if len(body) == length else HTTPStatus.BAD_REQUEST

    def _dispatch(self) -> None:
        server = cast(_Listener, self.server)
        if not host_matches(self.headers.get_all("Host") or [], server.expected_host):
            self._error(HTTPStatus.MISDIRECTED_REQUEST)
            return
        body: bytes | HTTPStatus = b""
        if self.command in WRITE_METHODS:
            if not origin_allowed(self.headers.get_all("Origin") or [], server.expected_host):
                self._error(HTTPStatus.FORBIDDEN)
                return
            if not csrf_matches(server.csrf_token, self.headers.get_all(CSRF_HEADER) or []):
                self._error(HTTPStatus.FORBIDDEN)
                return
            body = self._read_body()
        elif self.headers.get_all("Transfer-Encoding") or any(
            value.strip() != "0" for value in self.headers.get_all("Content-Length") or []
        ):
            body = HTTPStatus.BAD_REQUEST
        if isinstance(body, HTTPStatus):
            self._error(body)
            return
        path = self.path.split("?", 1)[0]
        route_method = "GET" if self.command == "HEAD" else self.command
        handler = server.routes.get((route_method, path))
        if handler is None:
            allowed = sorted(method for method, route_path in server.routes if route_path == path)
            if allowed:
                self._error(HTTPStatus.METHOD_NOT_ALLOWED, {"Allow": ", ".join(allowed)})
            else:
                self._error(HTTPStatus.NOT_FOUND)
            return
        try:
            payload = json.loads(body) if body else None
        except (ValueError, RecursionError):
            self._error(HTTPStatus.BAD_REQUEST)
            return
        try:
            status, result = handler(payload)
        except Exception:
            logger.exception("dashboard route %s %s failed", self.command, path)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if isinstance(result, StaticFile):
            self._send(status, result.body, result.content_type)
        else:
            self._send_json(status, result)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _dispatch


def _health(_: Any) -> tuple[int, Any]:
    return HTTPStatus.OK, {"status": "ok"}


class DashboardServer:
    """JSON route table behind a loopback-only listener with Host, Origin, CSRF, and size checks."""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        routes: Mapping[tuple[str, str], Handler] | None = None,
    ) -> None:
        settings = DashboardSettings(host=host, port=port)
        table: dict[tuple[str, str], Handler] = {("GET", "/api/health"): _health}
        table.update(routes or {})
        listener_type = _IPv6Listener if ":" in settings.host else _Listener
        self._listener = listener_type((settings.host, settings.port), _RequestHandler)
        self._listener.routes = table
        self._listener.csrf_token = new_csrf_token()
        self._listener.expected_host = host_header(settings.host, settings.port)
        self.settings = settings
        self._thread: threading.Thread | None = None

    @property
    def csrf_token(self) -> str:
        return self._listener.csrf_token

    @property
    def url(self) -> str:
        return f"http://{self._listener.expected_host}"

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("dashboard server already started")
        self._thread = threading.Thread(target=self._listener.serve_forever, name="orbits-dashboard", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread is not None:
            self._listener.shutdown()
            self._thread.join()
        self._listener.server_close()

    def __enter__(self) -> DashboardServer:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
