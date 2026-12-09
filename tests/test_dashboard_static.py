"""Static dashboard UI: fixed allowlist, no external URLs, same security envelope (S10-T5)."""

from __future__ import annotations

import re
import socket
import tempfile
import unittest
from pathlib import Path

from strands_orbits.dashboard import STATIC_ROUTES, DashboardServer, static_routes

STATIC_DIR = Path(__file__).resolve().parents[1] / "src" / "strands_orbits" / "dashboard" / "static"
LOADER = '<script src="/static/app.js" defer></script>'


def _start(routes: dict) -> DashboardServer:
    for _ in range(5):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        if port < 1024:
            continue
        try:
            server = DashboardServer("127.0.0.1", port, routes=routes)
        except OSError:
            continue
        server.start()
        return server
    raise RuntimeError("no free port")


def _request(server: DashboardServer, method: str, path: str, host: str | None = None) -> tuple[int, dict, bytes]:
    host = host or server.url.removeprefix("http://")
    with socket.create_connection(("127.0.0.1", server.settings.port), timeout=5) as conn:
        conn.sendall(f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
        raw = b""
        while chunk := conn.recv(65536):
            raw += chunk
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(":") for line in lines[1:])}
    return int(lines[0].split()[1]), headers, body


class StaticFilesTest(unittest.TestCase):
    def test_static_routes_are_fixed_allowlist(self) -> None:
        routes = static_routes(Path("/tmp"))  # noqa: S108 - directory is never read here
        self.assertEqual(set(routes), {("GET", path) for path in STATIC_ROUTES})
        self.assertEqual(set(STATIC_ROUTES), {"/", "/index.html", "/static/app.js", "/static/style.css"})

    def test_static_files_have_no_external_urls_or_inline_script(self) -> None:
        for name in ("index.html", "app.js", "style.css"):
            text = (STATIC_DIR / name).read_text(encoding="utf-8")
            for banned in ("http://", "https://", "innerHTML", "outerHTML", "eval(", "document.write"):
                self.assertNotIn(banned, text, f"{name} contains {banned}")
            self.assertIsNone(re.search(r"<[^>]*\son[a-z]+\s*=", text, re.IGNORECASE), name)
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"<script\b.*?</script>", html, re.IGNORECASE | re.DOTALL), [LOADER])

    def test_index_references_same_origin_assets(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("/static/app.js", html)
        self.assertIn("/static/style.css", html)


class StaticServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.server = _start(static_routes(STATIC_DIR))
        self.addCleanup(self.server.stop)

    def test_static_route_serves_and_escapes(self) -> None:
        expected = {
            "/": "text/html; charset=utf-8",
            "/static/app.js": "text/javascript; charset=utf-8",
            "/static/style.css": "text/css; charset=utf-8",
        }
        for path, content_type in expected.items():
            status, headers, body = _request(self.server, "GET", path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers["content-type"], content_type, path)
            self.assertEqual(headers["content-security-policy"], "default-src 'self'", path)
            self.assertNotIn("access-control-allow-origin", headers, path)
            self.assertEqual(body, (STATIC_DIR / STATIC_ROUTES[path][0]).read_bytes(), path)
        status, _, _ = _request(self.server, "GET", "/static/missing.js")
        self.assertEqual(status, 404)
        status, _, _ = _request(self.server, "GET", "/static/")
        self.assertEqual(status, 404)

    def test_static_routes_do_not_allow_path_traversal(self) -> None:
        for path in ("/static/../server.py", "/static/%2e%2e/server.py", "/../server.py"):
            status, _, body = _request(self.server, "GET", path)
            self.assertIn(status, (403, 404), path)
            self.assertNotIn(b"ThreadingHTTPServer", body, path)

    def test_security_envelope_applies_to_static_routes(self) -> None:
        status, _, body = _request(self.server, "GET", "/", host="evil.example:80")
        self.assertEqual(status, 421)
        self.assertNotIn(b"SIMULATION ONLY", body)
        status, _, body = _request(self.server, "POST", "/")
        self.assertEqual(status, 403)
        self.assertNotIn(b"SIMULATION ONLY", body)


class StaticHandlerTest(unittest.TestCase):
    def test_missing_file_is_404_and_symlink_escape_is_403(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "static"
            root.mkdir()
            (Path(tmp) / "secret.txt").write_text("secret", encoding="utf-8")
            (root / "index.html").symlink_to(Path(tmp) / "secret.txt")
            handlers = static_routes(root)
            status, payload = handlers[("GET", "/")](None)
            self.assertEqual(status, 403)
            self.assertNotIn("secret", str(payload))
            status, _ = handlers[("GET", "/static/app.js")](None)
            self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
