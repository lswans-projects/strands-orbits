"""Read-only plan and twin routes of the loopback dashboard (S10-T2)."""

from __future__ import annotations

import ast
import http.client
import json
import pathlib
import types
import unittest
from typing import Any

from strands_orbits.dashboard import CSRF_HEADER, DashboardServer, DashboardView, route_table
from strands_orbits.tasking import SatelliteStatus, TaskResult
from tests.test_dashboard_security import _start

ROUTES_SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "strands_orbits" / "dashboard" / "routes.py"
BANNED_IMPORTS = {"boto3", "botocore", "socket", "requests", "subprocess"}
TASK_ROW_KEYS = {
    "command_id",
    "task_kind",
    "satellite_id",
    "status",
    "version",
    "failure_code",
    "ist_key",
    "simulation_id",
    "stale_plan",
}


def _request(
    server: DashboardServer, method: str, path: str, *, host: str | None = None, headers: dict[str, str] | None = None
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", server.settings.port, timeout=5)
    try:
        body = json.dumps({"x": 1}).encode() if method == "POST" else None
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host or server.url.removeprefix("http://"))
        for name, value in (headers or {}).items():
            conn.putheader(name, value)
        if body is not None:
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


class DashboardRoutesTest(unittest.TestCase):
    def _serve(self, view: DashboardView) -> DashboardServer:
        server = _start(routes=route_table(view))
        self.addCleanup(server.stop)
        return server

    def _get_json(self, server: DashboardServer, path: str) -> Any:
        status, body = _request(server, "GET", path)
        self.assertEqual(status, 200)
        return json.loads(body)

    def test_plan_route_has_metadata_only(self) -> None:
        report = types.SimpleNamespace(code="power_low", message="secret target Alpha")
        result = TaskResult("cmd-1", "charge_sat", "FAKE-1", "failed", version=1, failure_report=report)
        server = self._serve(DashboardView(plan_rows=lambda: [result]))
        status, body = _request(server, "GET", "/api/plan")
        self.assertEqual(status, 200)
        rows = json.loads(body)["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0]), TASK_ROW_KEYS)
        self.assertEqual(rows[0]["failure_code"], "power_low")
        self.assertNotIn(b"secret target Alpha", body)

    def test_twin_route_hides_unconfirmed_physical_values(self) -> None:
        twin = SatelliteStatus("FAKE-1", mode="nominal", battery_percent=50.0, storage_gb=1.5, image_count=3)
        server = self._serve(DashboardView(twin_rows=lambda: [twin]))
        (row,) = self._get_json(server, "/api/twins")["twins"]
        self.assertEqual(row["status"], "unknown")
        for name in ("mode", "battery_percent", "storage_gb", "image_count"):
            self.assertIsNone(row[name], name)

    def test_twin_route_shows_confirmed_status_and_uncertain(self) -> None:
        twin = SatelliteStatus(
            "FAKE-1",
            version=2,
            mode="nominal",
            battery_percent=50.0,
            storage_gb=1.5,
            image_count=3,
            last_confirmed_command_id="cmd-1",
            uncertain=True,
        )
        server = self._serve(DashboardView(twin_rows=lambda: [twin]))
        (row,) = self._get_json(server, "/api/twins")["twins"]
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual(row["version"], 2)
        self.assertIs(row["uncertain"], True)
        self.assertEqual(row["mode"], "nominal")
        self.assertEqual(row["battery_percent"], 50.0)
        self.assertEqual(row["storage_gb"], 1.5)
        self.assertEqual(row["image_count"], 3)
        self.assertEqual(row["last_confirmed_command_id"], "cmd-1")

    def test_no_write_routes(self) -> None:
        server = self._serve(DashboardView())
        for path in ("/api/plan", "/api/twins"):
            status, _ = _request(server, "POST", path, headers={CSRF_HEADER: server.csrf_token})
            self.assertEqual(status, 405, path)

    def test_existing_security_envelope_still_applies(self) -> None:
        server = self._serve(DashboardView())
        status, _ = _request(server, "GET", "/api/plan", host="evil.example:80")
        self.assertEqual(status, 421)
        status, _ = _request(server, "POST", "/api/plan")
        self.assertEqual(status, 403)

    def test_route_table_has_only_plan_and_twins(self) -> None:
        self.assertEqual(set(route_table(DashboardView())), {("GET", "/api/plan"), ("GET", "/api/twins")})

    def test_dashboard_routes_import_no_aws_or_network_clients(self) -> None:
        imported: set[str] = set()
        for node in ast.walk(ast.parse(ROUTES_SRC.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
        self.assertFalse(imported & BANNED_IMPORTS, imported & BANNED_IMPORTS)


if __name__ == "__main__":
    unittest.main()
