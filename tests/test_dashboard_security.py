"""Security envelope of the loopback dashboard server (T3)."""

from __future__ import annotations

import ast
import builtins
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import unittest
from typing import Any
from unittest import mock

from strands_orbits import ConfigError
from strands_orbits.dashboard import CSRF_HEADER, MAX_BODY_BYTES, DashboardServer, DashboardSettings

DASHBOARD_SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "strands_orbits" / "dashboard"
WIDE_OR_NON_LOOPBACK_HOSTS = (
    "0.0.0.0",  # noqa: S104 - negative input, must raise
    "::",
    "",
    "localhost",
    "example.com",
    "192.168.1.10",
    "10.0.0.5",
    "127.0.0.2",
    "::ffff:127.0.0.1",
    "[::1]",
    " 127.0.0.1",
    None,
    2130706433,
)


def _free_port(family: socket.AddressFamily = socket.AF_INET, host: str = "127.0.0.1") -> int:
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        port: int = probe.getsockname()[1]
    return port


def _start(host: str = "127.0.0.1", routes: dict[tuple[str, str], Any] | None = None) -> DashboardServer:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    for _ in range(5):
        port = _free_port(family, host)
        if port < 1024:
            continue
        try:
            server = DashboardServer(host, port, routes=routes)
        except OSError:
            continue
        server.start()
        return server
    raise RuntimeError("no free port")


def _get(server: DashboardServer, path: str) -> None:
    with socket.create_connection(("127.0.0.1", server.settings.port), timeout=5) as conn:
        conn.sendall(f"GET {path} HTTP/1.1\r\nHost: {server.url.removeprefix('http://')}\r\n\r\n".encode())
        while conn.recv(65536):
            pass


def _echo(body: Any) -> tuple[int, Any]:
    return 200, {"echo": body}


class Response:
    def __init__(self, raw: bytes) -> None:
        head, _, self.body = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        self.status = int(lines[0].split()[1])
        self.headers = [tuple(part.strip() for part in line.split(":", 1)) for line in lines[1:]]

    def header(self, name: str) -> list[str]:
        return [value for key, value in self.headers if key.lower() == name.lower()]

    def json(self) -> Any:
        return json.loads(self.body)


class DashboardTestCase(unittest.TestCase):
    host = "127.0.0.1"

    def setUp(self) -> None:
        self.server = _start(self.host, routes={("POST", "/api/echo"): _echo, ("DELETE", "/api/echo"): _echo})
        self.addCleanup(self.server.stop)
        self.host_header = self.server.url.removeprefix("http://")

    def request(
        self,
        method: str = "GET",
        path: str = "/api/health",
        headers: dict[str, str] | list[tuple[str, str]] | None = None,
        body: bytes = b"",
        host: str | None = "default",
    ) -> Response:
        lines = [f"{method} {path} HTTP/1.1"]
        if host is not None:
            lines.append(f"Host: {self.host_header if host == 'default' else host}")
        pairs = headers.items() if isinstance(headers, dict) else headers or []
        lines += [f"{key}: {value}" for key, value in pairs]
        return self.raw(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body)

    def raw(self, data: bytes) -> Response:
        family = socket.AF_INET6 if ":" in self.host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            conn.connect((self.host, self.server.settings.port))
            conn.sendall(data)
            chunks = []
            while chunk := conn.recv(65536):
                chunks.append(chunk)
        return Response(b"".join(chunks))

    def write(self, method: str = "POST", body: bytes = b"{}", **headers: str) -> Response:
        merged = {CSRF_HEADER: self.server.csrf_token, "Content-Length": str(len(body))}
        merged.update({key.replace("_", "-"): value for key, value in headers.items()})
        return self.request(method, "/api/echo", {k: v for k, v in merged.items() if v != "omit"}, body)


class ConstructorTest(unittest.TestCase):
    def test_rejects_non_loopback_hosts(self) -> None:
        for host in WIDE_OR_NON_LOOPBACK_HOSTS:
            with self.subTest(host=host), self.assertRaises(ConfigError):
                DashboardServer(host, 8765)  # type: ignore[arg-type]

    def test_rejects_port_zero_privileged_and_out_of_range_ports(self) -> None:
        for port in (0, 1, 80, 443, 1023, 65536, -1, True, 8765.0, "8765", None):
            with self.subTest(port=port), self.assertRaises(ConfigError):
                DashboardServer("127.0.0.1", port)  # type: ignore[arg-type]

    def test_rejection_happens_before_any_bind(self) -> None:
        with mock.patch("socket.socket.bind") as bind, self.assertRaises(ConfigError):
            DashboardServer("0.0.0.0", 8765)  # noqa: S104 - negative input, must raise
        bind.assert_not_called()

    def test_default_host_is_ipv4_loopback_even_with_env_override(self) -> None:
        with mock.patch.dict(os.environ, {"ORBITS_DASHBOARD_HOST": "::1"}):
            self.assertEqual(DashboardSettings().host, "127.0.0.1")
            server = _start()
            self.addCleanup(server.stop)
            self.assertEqual(server.settings.host, "127.0.0.1")
            self.assertEqual(server._listener.server_address[0], "127.0.0.1")

    def test_defaults_ignore_env_set_before_import(self) -> None:
        script = (
            "import inspect\n"
            "from strands_orbits.dashboard import DashboardServer, DashboardSettings\n"
            "print(DashboardSettings().host, inspect.signature(DashboardServer).parameters['host'].default)\n"
        )
        env = {**os.environ, "ORBITS_DASHBOARD_HOST": "::1"}
        result = subprocess.run(  # noqa: S603 - fixed interpreter and script
            [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60, check=True
        )
        self.assertEqual(result.stdout.split(), ["127.0.0.1", "127.0.0.1"])

    def test_env_override_is_validated(self) -> None:
        self.assertEqual(DashboardSettings.from_env({}), DashboardSettings())
        self.assertEqual(
            DashboardSettings.from_env({"ORBITS_DASHBOARD_HOST": "::1", "ORBITS_DASHBOARD_PORT": "9000"}),
            DashboardSettings("::1", 9000),
        )
        for host in WIDE_OR_NON_LOOPBACK_HOSTS:
            if not isinstance(host, str):
                continue
            with self.subTest(host=host), self.assertRaises(ConfigError):
                DashboardSettings.from_env({"ORBITS_DASHBOARD_HOST": host})
        bad_ports = ("0", "80", "1023", "65536", "", "abc", "-1", "8765.0", " 8765", "\u0668\u0667\u0666\u0665")
        for port in (*bad_ports, "9" * 5000, "0" * 4999 + "8765"):
            with self.subTest(port=port[:12]), self.assertRaises(ConfigError):
                DashboardSettings.from_env({"ORBITS_DASHBOARD_PORT": port})

    def test_csrf_token_is_random_per_start(self) -> None:
        first, second = _start(), _start()
        self.addCleanup(first.stop)
        self.addCleanup(second.stop)
        self.assertNotEqual(first.csrf_token, second.csrf_token)
        self.assertGreaterEqual(len(first.csrf_token), 32)


class HostHeaderTest(DashboardTestCase):
    def test_exact_host_is_accepted(self) -> None:
        response = self.request()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_wrong_host_returns_421(self) -> None:
        port = self.server.settings.port
        for host in (
            "evil.example",
            f"evil.example:{port}",
            f"localhost:{port}",
            "127.0.0.1",
            f"127.0.0.1:{port + 1}",
            f"[::1]:{port}",
            f"127.0.0.1:{port}.evil",
            "",
        ):
            with self.subTest(host=host):
                self.assertEqual(self.request(host=host).status, 421)

    def test_missing_or_duplicate_host_returns_421(self) -> None:
        self.assertEqual(self.request(host=None).status, 421)
        self.assertEqual(self.request(headers={"Host": "evil.example"}).status, 421)

    def test_wrong_host_is_checked_before_writes(self) -> None:
        response = self.request("POST", "/api/echo", {CSRF_HEADER: self.server.csrf_token}, host="evil.example")
        self.assertEqual(response.status, 421)


class IPv6HostHeaderTest(DashboardTestCase):
    host = "::1"

    def test_bracketed_ipv6_host_is_accepted_and_others_rejected(self) -> None:
        port = self.server.settings.port
        self.assertEqual(self.host_header, f"[::1]:{port}")
        self.assertEqual(self.request().status, 200)
        self.assertEqual(self.request(host=f"::1:{port}").status, 421)
        self.assertEqual(self.request(host=f"127.0.0.1:{port}").status, 421)


class CsrfAndOriginTest(DashboardTestCase):
    def test_write_with_token_succeeds(self) -> None:
        response = self.write(body=b'{"a": 1}')
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json(), {"echo": {"a": 1}})

    def test_write_with_own_origin_succeeds(self) -> None:
        self.assertEqual(self.write(Origin=self.server.url).status, 200)

    def test_write_without_or_with_wrong_token_returns_403(self) -> None:
        wrong = self.server.csrf_token[:-1] + ("A" if self.server.csrf_token[-1] != "A" else "B")
        for token in ("omit", "", wrong, self.server.csrf_token + "x", "é"):
            for method in ("POST", "DELETE"):
                with self.subTest(token=token, method=method):
                    response = self.write(method, **{"X-CSRF-Token": token})
                    self.assertEqual(response.status, 403)
                    self.assertNotIn(b"echo", response.body)

    def test_all_write_methods_require_token_even_on_unknown_paths(self) -> None:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                self.assertEqual(self.request(method, "/nope").status, 403)

    def test_foreign_origin_returns_403_even_with_token(self) -> None:
        port = self.server.settings.port
        for origin in ("http://evil.example", f"http://localhost:{port}", f"https://127.0.0.1:{port}", "null"):
            with self.subTest(origin=origin):
                self.assertEqual(self.write(Origin=origin).status, 403)

    def test_duplicate_token_headers_return_403(self) -> None:
        token = self.server.csrf_token
        for pair in ((token, "bad"), ("bad", token), (token, token)):
            with self.subTest(pair=pair):
                headers = [(CSRF_HEADER, pair[0]), (CSRF_HEADER, pair[1]), ("Content-Length", "2")]
                self.assertEqual(self.request("POST", "/api/echo", headers, b"{}").status, 403)

    def test_token_compared_with_hmac_compare_digest(self) -> None:
        with mock.patch("strands_orbits.dashboard.security.hmac.compare_digest", return_value=False) as compare:
            self.assertEqual(self.write().status, 403)
        compare.assert_called_once()


class HeadersTest(DashboardTestCase):
    def test_every_response_has_security_headers_and_no_cors(self) -> None:
        responses = {
            "ok": self.request(),
            "421": self.request(host="evil.example"),
            "403": self.request("POST", "/api/echo"),
            "404": self.request(path="/missing"),
            "405": self.request("GET", "/api/echo"),
            "413": self.write(**{"Content-Length": str(MAX_BODY_BYTES + 1)}, body=b""),
            "options": self.request("OPTIONS", "/api/health", {"Origin": "http://evil.example"}),
            "preflight": self.request(
                "OPTIONS",
                "/api/echo",
                {"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"},
            ),
            "head": self.request("HEAD"),
            "unsupported method": self.request("TRACE"),
            "malformed": self.request("GET", "/api/health HTTP/9"),
            "http/0.9 style": self.raw(f"GET /api/health\r\nHost: {self.host_header}\r\n\r\n".encode()),
            "garbage request line": self.raw(b"\x00\xff\r\n\r\n"),
            "write ok": self.write(),
        }
        for name, response in responses.items():
            with self.subTest(response=name, status=response.status):
                self.assertEqual(response.header("Content-Security-Policy"), ["default-src 'self'"])
                self.assertEqual(response.header("X-Content-Type-Options"), ["nosniff"])
                self.assertFalse([k for k, _ in response.headers if k.lower().startswith("access-control-")])
                self.assertEqual(response.header("Set-Cookie"), [])
        self.assertEqual(responses["options"].status, 405)
        self.assertEqual(responses["options"].header("Allow"), ["GET"])
        self.assertEqual(responses["405"].header("Allow"), ["DELETE, POST"])


class BodyLimitTest(DashboardTestCase):
    def test_declared_body_over_64kb_returns_413_before_reading(self) -> None:
        # No body bytes are sent: a 413 proves the server rejected on Content-Length alone.
        response = self.write(**{"Content-Length": str(MAX_BODY_BYTES + 1)}, body=b"")
        self.assertEqual(response.status, 413)

    def test_oversized_or_zero_padded_lengths_return_413_without_int_parsing_huge_values(self) -> None:
        for length in ("9" * 5000, "0" * 4999 + "2", "000065536", "99999999999"):
            with self.subTest(length=length[:12]):
                self.assertEqual(self.write(**{"Content-Length": length}, body=b"").status, 413)

    def test_actual_body_over_64kb_returns_413(self) -> None:
        body = b'{"x": "' + b"a" * MAX_BODY_BYTES + b'"}'
        self.assertEqual(self.write(body=body).status, 413)

    def test_body_at_limit_is_read_exactly(self) -> None:
        body = b'{"x": "' + b"a" * (MAX_BODY_BYTES - 10) + b'"}'
        self.assertEqual(len(body), MAX_BODY_BYTES - 1)
        response = self.write(body=body)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(response.json()["echo"]["x"]), MAX_BODY_BYTES - 10)

    def test_bad_lengths_and_chunked_bodies_are_rejected(self) -> None:
        cases = {"-1": 400, "abc": 400, "1e3": 400, "+5": 400, "\u0665": 400}
        for length, status in cases.items():
            with self.subTest(length=length):
                self.assertEqual(self.write(**{"Content-Length": length}, body=b"").status, status)
        chunked = self.write(**{"Content-Length": "omit", "Transfer-Encoding": "chunked"}, body=b"2\r\n{}\r\n0\r\n\r\n")
        self.assertEqual(chunked.status, 411)

    def test_invalid_json_returns_400(self) -> None:
        for body in (b"{not json", b"\xff\xfe", b"[" * 60000, b"[" * 30000 + b"]" * 30000, b"9" * 5000):
            with self.subTest(body=body[:12]):
                self.assertEqual(self.write(body=body).status, 400)

    def test_reads_allow_an_empty_content_length_but_no_body(self) -> None:
        self.assertEqual(self.request(headers={"Content-Length": "0"}).status, 200)
        self.assertEqual(self.request(headers={"Content-Length": "2"}, body=b"{}").status, 400)


class RoutingTest(DashboardTestCase):
    def test_unknown_paths_return_404(self) -> None:
        for path in ("/", "/missing", "/api/health/", "/api", "/index.html", "/favicon.ico"):
            with self.subTest(path=path):
                response = self.request(path=path)
                self.assertEqual(response.status, 404)
                self.assertEqual(response.json(), {"error": "Not Found"})

    def test_known_path_with_wrong_method_returns_405(self) -> None:
        self.assertEqual(self.request("GET", "/api/echo").status, 405)

    def test_handler_errors_return_generic_500(self) -> None:
        def boom(_: Any) -> tuple[int, Any]:
            raise RuntimeError("secret detail")

        self.server.stop()
        self.server = _start(routes={("GET", "/api/boom"): boom})
        self.addCleanup(self.server.stop)
        self.host_header = self.server.url.removeprefix("http://")
        with self.assertLogs("strands_orbits.dashboard.server", "ERROR"):
            response = self.request(path="/api/boom")
        self.assertEqual(response.status, 500)
        self.assertNotIn(b"secret", response.body)


class ShutdownTest(unittest.TestCase):
    def test_stop_waits_for_in_flight_handlers(self) -> None:
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()

        def slow(_: Any) -> tuple[int, Any]:
            entered.set()
            release.wait(5)
            finished.set()
            return 200, {}

        server = _start(routes={("GET", "/api/slow"): slow})
        client = threading.Thread(target=lambda: _get(server, "/api/slow"))
        client.start()
        self.assertTrue(entered.wait(5))
        # Release well after serve_forever's 0.5 s shutdown poll, so a non-waiting stop() returns first.
        threading.Timer(1.5, release.set).start()
        server.stop()
        self.assertTrue(finished.is_set())
        client.join(5)


class NoFileServingTest(DashboardTestCase):
    def test_file_paths_in_requests_are_never_opened(self) -> None:
        real_file = pathlib.Path(__file__).resolve()
        paths = [
            "/etc/passwd",
            "/../../../../etc/passwd",
            "/%2e%2e/%2e%2e/pyproject.toml",
            "/pyproject.toml",
            "/src/strands_orbits/__init__.py",
            f"/{real_file}",
            f"/api/health/../../{real_file.name}",
            "file:///etc/passwd",
        ]
        guard = mock.Mock(side_effect=AssertionError("dashboard opened a file"))
        with (
            mock.patch.object(builtins, "open", guard),
            mock.patch.object(os, "open", guard),
            mock.patch.object(pathlib.Path, "open", guard),
            mock.patch.object(pathlib.Path, "read_bytes", guard),
            mock.patch.object(pathlib.Path, "read_text", guard),
        ):
            responses = {path: self.request(path=path) for path in paths}
        guard.assert_not_called()
        for path, response in responses.items():
            with self.subTest(path=path):
                self.assertEqual(response.status, 404)
                self.assertNotIn(b"root:", response.body)
                self.assertNotIn(b"[project]", response.body)

    def test_dashboard_source_has_no_file_or_remote_access(self) -> None:
        banned_calls = {"open", "read_text", "read_bytes", "urlopen", "SimpleHTTPRequestHandler", "set_cookie"}
        banned_modules = {"pathlib", "urllib", "ssl", "http.client", "http.cookies", "shutil"}
        for source in DASHBOARD_SRC.glob("*.py"):
            # static_files.py may use pathlib and one read_bytes; see test_static_files_has_one_scoped_read.
            is_static = source.name == "static_files.py"
            calls = banned_calls - {"read_bytes"} if is_static else banned_calls
            modules = banned_modules - {"pathlib"} if is_static else banned_modules
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                with self.subTest(file=source.name, line=getattr(node, "lineno", None)):
                    if isinstance(node, ast.Call):
                        self.assertNotIn(_call_name(node), calls)
                    if isinstance(node, ast.Import):
                        self.assertFalse({alias.name for alias in node.names} & modules)
                    if isinstance(node, ast.ImportFrom):
                        self.assertNotIn(node.module, modules)

    def test_static_files_has_one_scoped_read(self) -> None:
        tree = ast.parse((DASHBOARD_SRC / "static_files.py").read_text(encoding="utf-8"))
        calls = [_call_name(node) for node in ast.walk(tree) if isinstance(node, ast.Call)]
        self.assertEqual(calls.count("read_bytes"), 1)
        self.assertFalse(set(calls) & {"open", "read_text", "urlopen", "SimpleHTTPRequestHandler", "set_cookie"})
        static_routes = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "static_routes")
        scoped = [n for n in ast.walk(static_routes) if isinstance(n, ast.Call) and _call_name(n) == "read_bytes"]
        self.assertEqual(len(scoped), 1)


def _call_name(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


if __name__ == "__main__":
    unittest.main()
