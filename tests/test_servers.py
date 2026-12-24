"""The three MCP servers (tasking, geoprocessing, orchestration). No AWS, no real vendor, no real GeoNeMo."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from strands_orbits.errors import OrbitsError
from strands_orbits.geonemo_client import GeoNemoClient, GeoNemoError, stac_to_record
from strands_orbits.groundstation import ground_station_tool
from strands_orbits.imagery import ImageryDesk, ImageryError, ImageryRequest, Order, Quote
from strands_orbits.ledger import Ledger
from strands_orbits.monitor import CronTab, PlanStore
from strands_orbits.pipeline import Pipeline, PipelineClients, PipelineSettings
from strands_orbits.purchasing import PurchasingStatus
from strands_orbits.servers import NAMES, build
from strands_orbits.servers.base import call
from strands_orbits.servers.geoprocessing import build_geoprocessing_server, read_source
from strands_orbits.servers.orchestration import build_orchestration_server
from strands_orbits.servers.tasking import build_tasking_server
from tests.test_groundstation import NOW, FakeGroundStation, ScriptedApprover, make_tasker, sub_point_box, window

ERRORS = (OrbitsError, ValueError, OSError)
CONTACT = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-2222-3333-4444-555555555555"


def run(server: Any, name: str, **arguments: Any) -> Any:
    return asyncio.run(call(server, name, arguments))


def tools_of(server: Any) -> dict[str, Any]:
    return {t.name: t for t in asyncio.run(server.list_tools())}


def hint(tool: Any, wire: str) -> Any:
    annotations = tool.annotations
    snake = "".join("_" + c.lower() if c.isupper() else c for c in wire)
    return getattr(annotations, wire, getattr(annotations, snake, None))


# ------------------------------------------------------------------------------------------------ shape
class ShapeTest(unittest.TestCase):
    def test_there_are_exactly_three_servers_and_unknown_names_are_refused(self) -> None:
        self.assertEqual(NAMES, ("tasking", "geoprocessing", "orchestration"))
        with self.assertRaises(ValueError):
            build("everything")

    def test_each_server_owns_its_own_tools(self) -> None:
        names = {n: set(tools_of(build(n))) for n in NAMES}
        self.assertTrue({"plan_passes", "reserve_pass", "order_imagery"} <= names["tasking"])
        self.assertTrue({"geonemo_search", "export_stac_item", "geonemo_list_layers"} <= names["geoprocessing"])
        self.assertTrue(
            {"check_contact_complete", "start_processing", "schedule_monitor", "monitor_check"}
            <= names["orchestration"]
        )
        for a in NAMES:
            for b in NAMES:
                if a < b:
                    self.assertFalse(names[a] & names[b], (a, b))

    def test_every_tool_says_whether_it_reads_writes_or_spends(self) -> None:
        for name in NAMES:
            for tool_name, tool in tools_of(build(name)).items():
                self.assertIsNotNone(tool.annotations, tool_name)
                self.assertIsNotNone(hint(tool, "readOnlyHint"), tool_name)

    def test_the_tools_that_spend_money_are_marked_and_the_reads_are_read_only(self) -> None:
        tasking, orchestration = tools_of(build("tasking")), tools_of(build("orchestration"))
        for tool in (tasking["reserve_pass"], tasking["order_imagery"], orchestration["start_processing"]):
            self.assertFalse(hint(tool, "readOnlyHint"))
            self.assertTrue(hint(tool, "openWorldHint"))
        for tool in (
            tasking["plan_passes"],
            tasking["pass_status"],
            orchestration["check_processing"],
            orchestration["list_products"],
        ):
            self.assertTrue(hint(tool, "readOnlyHint"))

    def test_the_guard_adds_authorize_and_check_but_no_second_way_to_reserve(self) -> None:
        plain = set(tools_of(build_tasking_server(guarded=False)))
        guarded = set(tools_of(build_tasking_server(guarded=True)))
        self.assertEqual(guarded - plain, {"authorize_pass", "check_authorization"})
        self.assertFalse([n for n in guarded if "approve" in n])

    def test_the_servers_start_with_nothing_configured(self) -> None:
        self.assertEqual(run(build("geoprocessing"), "geonemo_status")["status"], "unavailable")
        self.assertEqual(run(build("tasking"), "tasking_describe")["status"], "unavailable")

    def test_geonemo_is_never_imported(self) -> None:
        build("geoprocessing")
        self.assertFalse([m for m in sys.modules if m.split(".")[0] in {"geonemo", "geonemo_client_lib"}])

    def test_the_real_stdio_protocol_works(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def go() -> list[str]:
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "strands_orbits.cli", "mcp", "geoprocessing"],
                env={"ORBITS_NO_PROMPT": "1", "PATH": "/usr/bin:/bin"},
            )
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                return [t.name for t in (await session.list_tools()).tools]

        self.assertIn("geonemo_search", asyncio.run(asyncio.wait_for(go(), 60)))


# ------------------------------------------------------------------------------------------------ tasking
class TaskingTest(unittest.TestCase):
    def make(
        self, approver: ScriptedApprover | None = None
    ) -> tuple[Any, FakeGroundStation, ScriptedApprover, list[float]]:
        start = NOW + timedelta(hours=3)
        gs = FakeGroundStation([window(start)])
        tasker, _c, chosen = make_tasker(gs, approver=approver)
        region = sub_point_box(tasker, start + timedelta(minutes=4)).as_list()
        return build_tasking_server(tool=ground_station_tool(tasker), guarded=False), gs, chosen, region

    def test_plan_then_reserve_needs_a_person(self) -> None:
        server, gs, approver, region = self.make()
        west, south, east, north = region
        planned = run(server, "plan_passes", west=west, south=south, east=east, north=north, hours_ahead=24)
        self.assertEqual(planned["count"], 1)
        cid = planned["candidates"][0]["candidate_id"]
        self.assertEqual(gs.reserved, [])
        self.assertEqual(run(server, "reserve_pass", candidate_id=cid)["status"], "reserved")
        self.assertEqual(len(approver.calls), 1)
        self.assertEqual(len(gs.reserved), 1)

    def test_no_approval_means_nothing_is_booked(self) -> None:
        server, gs, _a, region = self.make(ScriptedApprover(None))
        west, south, east, north = region
        cid = run(server, "plan_passes", west=west, south=south, east=east, north=north)["candidates"][0][
            "candidate_id"
        ]
        self.assertEqual(run(server, "reserve_pass", candidate_id=cid)["status"], "denied")
        self.assertEqual(gs.reserved, [])

    def test_a_bad_candidate_is_a_readable_refusal_not_a_crash(self) -> None:
        server, _g, _a, _r = self.make()
        out = run(server, "reserve_pass", candidate_id="cand-nope")
        self.assertEqual(out["status"], "denied")
        self.assertIn("plan again", out["reason"])


class FakeVendor:
    name = "fakevendor"

    def __init__(self, price: float = 120.0) -> None:
        self.price, self.orders, self.cancelled = price, [], []

    def quote(self, request: ImageryRequest) -> Quote:
        return Quote(self.name, self.price, quote_id="q1", details={"area_km2": request.area_km2})

    def order(self, request: ImageryRequest, quote: Quote, idempotency_key: str) -> Order:
        self.orders.append(idempotency_key)
        return Order(self.name, "ord-1", "queued", {"s3_uri": "s3://bucket/ord-1/"})

    def status(self, order_id: str) -> Order:
        return Order(self.name, order_id, "delivered", {"s3_uri": "s3://bucket/ord-1/"})

    def cancel(self, order_id: str) -> Order:
        self.cancelled.append(order_id)
        return Order(self.name, order_id, "cancelled")


AREA = {
    "west": -84.0,
    "south": 40.0,
    "east": -83.9,
    "north": 40.1,
    "start": "2026-12-22T00:00:00Z",
    "end": "2026-12-24T00:00:00Z",
}


class SwitchOn:
    def status(self) -> PurchasingStatus:
        return PurchasingStatus(True, "on")


class ImageryTest(unittest.TestCase):
    def make(
        self, *, cap: float = 500.0, approver: ScriptedApprover | None = None, price: float = 120.0
    ) -> tuple[Any, FakeVendor, ScriptedApprover]:
        vendor, chosen = FakeVendor(price), approver or ScriptedApprover()
        with tempfile.TemporaryDirectory() as folder:
            desk = ImageryDesk(
                {"fakevendor": vendor},
                chosen,
                max_usd=cap,
                max_km2=2500,
                ledger=Ledger(Path(folder) / "l.jsonl"),
                purchasing=SwitchOn(),
            )
            self.ledger = desk.ledger
            return build_tasking_server(tool=lambda **k: {}, desk=desk), vendor, chosen

    def test_no_provider_means_an_empty_list_and_orders_off(self) -> None:
        with mock.patch.dict("os.environ", {"ORBITS_IMAGERY_PROVIDERS": ""}):
            out = run(build_tasking_server(tool=lambda **k: {}), "list_imagery_providers")
        self.assertEqual(out["providers"], [])
        self.assertFalse(out["orders_enabled"])

    def test_orders_are_off_until_a_spending_cap_is_set(self) -> None:
        server, vendor, approver = self.make(cap=0)
        out = run(server, "order_imagery", provider="fakevendor", **AREA)
        self.assertEqual(out["status"], "denied")
        self.assertIn("ORBITS_IMAGERY_MAX_USD", out["reason"])
        self.assertEqual((vendor.orders, approver.calls), ([], []))

    def test_a_quote_orders_nothing(self) -> None:
        server, vendor, approver = self.make()
        out = run(server, "quote_imagery", provider="fakevendor", **AREA)
        self.assertEqual((out["status"], out["price"]), ("quoted", 120.0))
        self.assertEqual((vendor.orders, approver.calls), ([], []))

    def test_an_order_needs_a_person_and_shows_the_price(self) -> None:
        server, vendor, approver = self.make()
        out = run(server, "order_imagery", provider="fakevendor", **AREA)
        self.assertEqual((out["status"], out["order_id"]), ("ordered", "ord-1"))
        self.assertIn("$120.00", approver.calls[0][0])
        self.assertIn("COST WARNING", approver.calls[0][0])
        self.assertEqual(len(vendor.orders), 1)

    def test_no_approval_no_order(self) -> None:
        server, vendor, _a = self.make(approver=ScriptedApprover(None))
        self.assertEqual(run(server, "order_imagery", provider="fakevendor", **AREA)["status"], "denied")
        self.assertEqual(vendor.orders, [])

    def test_a_quote_over_the_cap_is_refused_before_anyone_is_asked(self) -> None:
        server, vendor, approver = self.make(cap=100.0, price=400.0)
        out = run(server, "order_imagery", provider="fakevendor", **AREA)
        self.assertEqual(out["status"], "denied")
        self.assertEqual((vendor.orders, approver.calls), ([], []))

    def test_the_same_request_never_orders_twice(self) -> None:
        server, vendor, _a = self.make()
        run(server, "order_imagery", provider="fakevendor", **AREA)
        self.assertEqual(run(server, "order_imagery", provider="fakevendor", **AREA)["status"], "denied")
        self.assertEqual(len(vendor.orders), 1)

    def test_a_huge_area_and_bad_input_are_refused(self) -> None:
        server, vendor, _a = self.make()
        big = {**AREA, "west": -90.0, "east": -80.0, "south": 30.0, "north": 40.0}
        self.assertEqual(run(server, "quote_imagery", provider="fakevendor", **big)["status"], "denied")
        self.assertEqual(
            run(server, "quote_imagery", provider="fakevendor", **{**AREA, "sensor": "xray"})["status"], "denied"
        )
        self.assertEqual(
            run(server, "quote_imagery", provider="fakevendor", **{**AREA, "end": "2026-12-21T00:00:00Z"})["status"],
            "denied",
        )
        self.assertEqual(run(server, "quote_imagery", provider="nobody", **AREA)["status"], "denied")
        self.assertEqual(vendor.orders, [])

    def test_status_and_cancel_go_to_the_vendor(self) -> None:
        server, vendor, _a = self.make()
        self.assertEqual(run(server, "imagery_order_status", provider="fakevendor", order_id="ord-1")["status"], "ok")
        run(server, "cancel_imagery_order", provider="fakevendor", order_id="ord-1")
        self.assertEqual(vendor.cancelled, ["ord-1"])

    def test_the_request_key_is_stable_and_specific(self) -> None:
        a = ImageryRequest(**AREA)
        self.assertEqual(a.key("v"), ImageryRequest(**AREA).key("v"))
        self.assertNotEqual(a.key("v"), a.key("w"))
        self.assertNotEqual(a.key("v"), ImageryRequest(**{**AREA, "end": "2026-12-25T00:00:00Z"}).key("v"))
        with self.assertRaises(ImageryError):
            ImageryRequest(**{**AREA, "west": float("nan")})


# -------------------------------------------------------------------------------------------- geoprocessing
class FakeGeoNeMo(BaseHTTPRequestHandler):
    seen: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []

    def _send(self, body: Any, code: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length)) if length else {}

    def _send_bytes(self, body: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        from urllib.parse import urlsplit

        self.seen.append(("GET", self.path, {}, dict(self.headers)))
        path = urlsplit(self.path).path
        if path == "/v1/catalog/collections":
            self._send(["groundstation-viirs"])
        elif path.endswith("/inspect"):
            self._send({"width": 100, "height": 80})
        elif path.endswith("/preview"):
            self._send_bytes(b"\xff\xd8preview", "image/jpeg")
        elif path.endswith("/georeferenced-window"):
            self._send_bytes(b"\x89PNGwindow", "image/png")
        elif path.endswith("/layers"):
            self._send([{"name": "chip"}])
        elif "/records/" in path:
            self._send({"id": path.rsplit("/", 1)[1]})
        else:
            self._send({}, 404)

    def do_POST(self) -> None:  # noqa: N802
        body = self._body()
        self.seen.append(("POST", self.path, body, dict(self.headers)))
        if self.path == "/v1/catalog/search":
            self._send({"items": [{"id": "r1"}]})
        elif self.path == "/v1/catalog/ingest":
            self._send({"ingested": len(body["records"])})
        else:
            self._send({}, 404)

    def log_message(self, *args: Any) -> None:
        return None


STAC = {
    "id": "n20_20261220_0737",
    "geometry": {"type": "Polygon", "coordinates": [[[-85, 38], [-80, 38], [-80, 42], [-85, 42], [-85, 38]]]},
    "properties": {
        "platform": "NOAA-20",
        "instruments": ["VIIRS"],
        "jpss1:band": "I05",
        "jpss1:granules": ["a", "b"],
        "proj:code": "EPSG:4326",
        "start_datetime": "2026-12-20T07:37:00Z",
    },
}


class GeoprocessingTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeGeoNeMo.seen = []
        self.http = HTTPServer(("127.0.0.1", 0), FakeGeoNeMo)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.shutdown)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.s3 = mock.Mock()
        self.s3.get_object.return_value = {"Body": mock.Mock(read=lambda n: json.dumps(STAC).encode())}
        self.server = build_geoprocessing_server(
            client=GeoNemoClient(self.url, "tok"), s3_client=self.s3, ledger=Ledger(Path(self.folder.name) / "l.jsonl")
        )

    def test_status_search_record_and_layers_read_the_catalog(self) -> None:
        self.assertEqual(run(self.server, "geonemo_status")["status"], "reachable")
        self.assertEqual(
            run(self.server, "geonemo_search", collection="c", text="ohio", limit=2)["result"]["items"][0]["id"], "r1"
        )
        self.assertEqual(run(self.server, "geonemo_get_record", collection="c", record_id="r1")["record"]["id"], "r1")
        self.assertEqual(run(self.server, "geonemo_list_layers", collection="c")["layers"][0]["name"], "chip")
        search = next(s for s in FakeGeoNeMo.seen if s[1] == "/v1/catalog/search")
        self.assertEqual(search[2], {"collection": "c", "limit": 2, "text": "ohio"})
        self.assertEqual(search[3]["Authorization"], "Bearer tok")

    def test_recent_visuals_search_each_collection_from_the_window(self) -> None:
        rows = GeoNemoClient(self.url, "tok").recent_visuals(days=14, limit=5)
        self.assertEqual(rows, [{"collection": "groundstation-viirs", "id": "r1", "text": "", "acquired_at": ""}])
        search = next(item for item in FakeGeoNeMo.seen if item[1] == "/v1/catalog/search")
        self.assertIn("when_from", search[2])
        self.assertEqual(search[2]["collection"], "groundstation-viirs")

    def test_a_preview_and_a_window_are_saved_as_files(self) -> None:
        with mock.patch.dict("os.environ", {"ORBITS_STATE_DIR": self.folder.name}):
            preview = run(self.server, "geonemo_preview", collection="coast", record_id="r1")
            window = run(
                self.server, "geonemo_window", collection="coast", record_id="r1", x=0, y=0, width=64, height=64
            )
            inspected = run(self.server, "geonemo_inspect", collection="coast", record_id="r1")
        self.assertEqual(inspected["inspection"], {"width": 100, "height": 80})
        self.assertEqual(Path(preview["path"]).read_bytes(), b"\xff\xd8preview")
        self.assertEqual(Path(window["path"]).read_bytes(), b"\x89PNGwindow")
        self.assertTrue(preview["path"].endswith(".jpg"))
        self.assertTrue(window["path"].endswith(".png"))
        asked = [item[1] for item in FakeGeoNeMo.seen if "media" in item[1]]
        self.assertTrue(any("max_width=768" in item for item in asked))
        self.assertEqual(
            run(self.server, "geonemo_preview", collection="c", record_id="r", max_width=10)["status"], "denied"
        )

    def test_the_stac_mapping_matches_the_pipelines_register_step(self) -> None:
        record = stac_to_record(STAC, CONTACT)
        self.assertEqual(record["id"], "n20_20261220_0737_I05")
        self.assertEqual(record["metadata"]["granule_count"], 2)
        self.assertEqual(record["metadata"]["source"], "aws-ground-station")
        self.assertEqual(record["acquired_at"], "2026-12-20T07:37:00Z")
        self.assertEqual(record["geometry"], STAC["geometry"])

    def test_exporting_a_pass_is_one_ingest_with_a_stable_idempotency_key(self) -> None:
        with mock.patch.dict("os.environ", {"ORBITS_EXPORT_BUCKETS": "mybucket"}):
            first = run(
                self.server,
                "export_stac_item",
                source="s3://mybucket/run/x_stac.json",
                collection="c",
                contact_id=CONTACT,
            )
            run(
                self.server,
                "export_stac_item",
                source="s3://mybucket/run/x_stac.json",
                collection="c",
                contact_id=CONTACT,
            )
        self.assertEqual((first["status"], first["record"]), ("exported", "n20_20261220_0737_I05"))
        posts = [s for s in FakeGeoNeMo.seen if s[1] == "/v1/catalog/ingest"]
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0][3]["Idempotency-Key"], posts[1][3]["Idempotency-Key"])
        self.assertEqual(posts[0][2]["collection"], "c")

    def test_only_named_buckets_and_plain_local_files_can_be_exported(self) -> None:
        self.assertEqual(
            run(self.server, "export_stac_item", source="s3://stranger/x.json", collection="c")["status"], "denied"
        )
        with mock.patch.dict("os.environ", {"ORBITS_EXPORT_BUCKETS": "mybucket"}):
            self.assertEqual(
                run(self.server, "export_stac_item", source="s3://mybucket/../x.json", collection="c")["status"],
                "denied",
            )
        self.s3.get_object.assert_not_called()
        root = Path(self.folder.name)
        good, link = root / "stac.json", root / "link.json"
        good.write_text(json.dumps(STAC))
        link.symlink_to(good)
        self.assertEqual(read_source("stac.json", base=root)["id"], STAC["id"])
        for bad in ("link.json", "../etc/passwd", "/etc/passwd"):
            with self.assertRaises(ERRORS):
                read_source(bad, base=root)

    def test_export_record_sends_what_it_is_given(self) -> None:
        out = run(
            self.server,
            "export_record",
            collection="c",
            record_id="r9",
            text="hello",
            geometry_json='{"type":"Point","coordinates":[1,2]}',
            metadata_json='{"a":1}',
        )
        self.assertEqual(out["status"], "exported")
        body = [s for s in FakeGeoNeMo.seen if s[1] == "/v1/catalog/ingest"][-1][2]
        self.assertEqual(body["records"][0]["geometry"]["type"], "Point")
        self.assertEqual(
            run(self.server, "export_record", collection="c", record_id="r", text="t", metadata_json="{nope")["status"],
            "error",
        )

    def test_every_export_is_written_to_the_ledger(self) -> None:
        run(self.server, "export_record", collection="c", record_id="r9", text="hello", contact_id=CONTACT)
        events = Ledger(Path(self.folder.name) / "l.jsonl").read(contact_id=CONTACT)
        self.assertEqual(events[0]["event"], "geonemo_export")

    def test_an_unreachable_geonemo_is_reported_not_raised(self) -> None:
        down = build_geoprocessing_server(client=GeoNemoClient("http://127.0.0.1:1", "t", timeout=1))
        self.assertEqual(run(down, "geonemo_status")["status"], "unavailable")
        self.assertEqual(run(down, "geonemo_search", collection="c")["status"], "denied")

    def test_only_loopback_urls_are_accepted(self) -> None:
        for url in ("https://example.com", "http://10.0.0.5:8101", "http://169.254.169.254"):
            with self.assertRaises(ERRORS):
                GeoNemoClient(url)
        self.assertIsNone(GeoNemoClient.from_env({}))
        self.assertEqual(
            GeoNemoClient.from_env({"ORBITS_GEONEMO_URL": "http://127.0.0.1:8101"}).url, "http://127.0.0.1:8101"
        )  # type: ignore[union-attr]

    def test_a_response_too_large_is_refused(self) -> None:
        with mock.patch("strands_orbits.geonemo_client.MAX_RESPONSE", 5), self.assertRaises(GeoNemoError):
            GeoNemoClient(self.url).collections()


# ----------------------------------------------------------------------------------------- orchestration
class FakeS3:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items

    def list_objects_v2(self, Bucket: str, Prefix: str, MaxKeys: int, **kw: Any) -> dict[str, Any]:
        return {"Contents": [i for i in self.items if i["Key"].startswith(Prefix)]}


class FakeContacts:
    def __init__(self, status: str = "COMPLETED", start: datetime | None = None) -> None:
        self.status = status
        self.start = start or NOW

    def describe_contact(self, contactId: str) -> dict[str, Any]:
        return {
            "contactStatus": self.status,
            "startTime": self.start,
            "endTime": self.start + timedelta(minutes=9),
            "groundStation": "Ohio 1",
        }


class FakeSfn:
    def __init__(self, runs: list[tuple[str, str]] | None = None) -> None:
        self.runs, self.started = runs or [], []

    def list_executions(self, **kw: Any) -> dict[str, Any]:
        return {
            "executions": [{"executionArn": f"arn:{n}", "name": n, "status": s, "startDate": NOW} for n, s in self.runs]
        }

    def describe_execution(self, executionArn: str) -> dict[str, Any]:
        return {"input": json.dumps({"contactId": CONTACT})}

    def start_execution(self, **kw: Any) -> dict[str, Any]:
        self.started.append(kw)
        return {"executionArn": "arn:started"}


class FakeEc2:
    def __init__(self, state: str = "running") -> None:
        self.state, self.started = state, []

    def describe_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        return {"Reservations": [{"Instances": [{"State": {"Name": self.state}}]}]}

    def start_instances(self, InstanceIds: list[str]) -> None:
        self.started.extend(InstanceIds)


def capture(bytes_: int, when: datetime) -> dict[str, Any]:
    return {"Key": "caps/x/managed-demod-1.pcap", "Size": bytes_, "LastModified": when}


SETTINGS = PipelineSettings(
    data_bucket="b",
    output_prefix="out/",
    capture_prefix="caps/x/",
    state_machine_arn="arn:aws:states:us-east-2:111122223333:stateMachine:p",
    receiver_instance_id="i-0123456789abcdef0",
)


def pipeline(
    *,
    status: str = "COMPLETED",
    captured: int = 60_000_000,
    runs: list[tuple[str, str]] | None = None,
    ec2: str = "running",
) -> tuple[Pipeline, PipelineClients, Ledger]:
    items = [capture(captured, NOW + timedelta(minutes=5))] if captured else []
    items += [
        {"Key": f"out/{CONTACT}/20261220-073900/products/n20_stac.json", "Size": 900, "LastModified": NOW},
        {
            "Key": f"out/{CONTACT}/20261220-073900/products/n20_I05_wgs84_375m_science.tif",
            "Size": 5000,
            "LastModified": NOW,
        },
    ]
    clients = PipelineClients(FakeContacts(status), FakeS3(items), FakeSfn(runs), FakeEc2(ec2))
    ledger = Ledger(Path(tempfile.mkdtemp()) / "l.jsonl")
    return Pipeline(SETTINGS, clients, ledger=ledger, now=lambda: NOW + timedelta(hours=1)), clients, ledger


class OrchestrationTest(unittest.TestCase):
    def server(self, **kw: Any) -> tuple[Any, PipelineClients, ScriptedApprover, PlanStore, list[str]]:
        flow, clients, ledger = pipeline(**kw)
        approver, store = ScriptedApprover(), PlanStore(Path(tempfile.mkdtemp()))
        cron: list[str] = []
        runner = mock.Mock(side_effect=lambda cmd, **k: mock.Mock(returncode=0, stdout="\n".join(cron), stderr=""))

        def fake(cmd: list[str], **k: Any) -> Any:
            if cmd == ["crontab", "-"]:
                cron[:] = k["input"].splitlines()
            return mock.Mock(returncode=0, stdout="\n".join(cron), stderr="")

        runner.side_effect = fake
        server = build_orchestration_server(
            pipeline=flow, store=store, crontab=CronTab(runner), approver=approver, ledger=ledger
        )
        return server, clients, approver, store, cron

    def test_check_contact_complete_says_complete_and_captured(self) -> None:
        server, *_ = self.server()
        out = run(server, "check_contact_complete", contact_id=CONTACT)
        self.assertEqual((out["complete"], out["captured"], out["capture_bytes"]), (True, True, 60_000_000))

    def test_a_tiny_capture_is_not_captured(self) -> None:
        server, *_ = self.server(captured=500)
        self.assertFalse(run(server, "check_contact_complete", contact_id=CONTACT)["captured"])

    def test_a_malformed_contact_id_is_refused(self) -> None:
        server, *_ = self.server()
        self.assertEqual(run(server, "check_contact_complete", contact_id="../x")["status"], "denied")

    def test_processing_never_starts_for_an_unfinished_contact_or_empty_capture(self) -> None:
        for kw, word in (({"status": "SCHEDULED"}, "not COMPLETED"), ({"captured": 0}, "nothing to process")):
            server, clients, approver, *_ = self.server(**kw)
            out = run(server, "start_processing", contact_id=CONTACT)
            self.assertEqual(out["status"], "denied")
            self.assertIn(word, out["reason"])
            self.assertEqual((clients.stepfunctions.started, approver.calls), ([], []))

    def test_processing_needs_a_person_then_starts_once(self) -> None:
        server, clients, approver, *_ = self.server()
        out = run(server, "start_processing", contact_id=CONTACT)
        self.assertEqual(out["status"], "started")
        self.assertIn("costs money", approver.calls[0][0])
        started = clients.stepfunctions.started[0]
        self.assertEqual(json.loads(started["input"]), {"contactId": CONTACT, "phase3": "nodd"})
        self.assertTrue(started["name"].startswith(f"orbits-{CONTACT}-"))

    def test_no_approval_means_no_run(self) -> None:
        server, clients, approver, *_ = self.server()
        approver.decision = None
        self.assertEqual(run(server, "start_processing", contact_id=CONTACT)["status"], "denied")
        self.assertEqual(clients.stepfunctions.started, [])

    def test_a_contact_that_already_has_a_run_is_not_started_again(self) -> None:
        for state in ("RUNNING", "SUCCEEDED"):
            server, clients, approver, *_ = self.server(runs=[("auto-1", state)])
            out = run(server, "start_processing", contact_id=CONTACT)
            self.assertEqual(out["status"], "already_started")
            self.assertEqual((clients.stepfunctions.started, approver.calls), ([], []))

    def test_a_failed_run_can_be_started_again(self) -> None:
        server, clients, *_ = self.server(runs=[("auto-1", "FAILED")])
        self.assertEqual(run(server, "start_processing", contact_id=CONTACT)["status"], "started")

    def test_check_processing_and_list_products(self) -> None:
        server, *_ = self.server(runs=[("auto-1", "RUNNING")])
        self.assertEqual(run(server, "check_processing", contact_id=CONTACT)["status"], "RUNNING")
        products = run(server, "list_products", contact_id=CONTACT)["runs"][0]
        self.assertTrue(products["stac"].endswith("n20_stac.json"))
        self.assertEqual(len(products["geotiffs"]), 1)
        self.assertEqual(run(self.server(runs=[])[0], "check_processing", contact_id=CONTACT)["status"], "no run yet")

    def test_describe_names_the_missing_settings(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            out = run(build_orchestration_server(), "orchestration_describe")
        self.assertIn("ORBITS_PIPELINE_BUCKET", out["missing_settings"])

    def test_scheduling_a_monitor_writes_a_plan_and_cron_lines_timed_to_the_contact(self) -> None:
        flow, *_ = pipeline()
        flow.clients.groundstation.start = datetime.now(UTC) + timedelta(days=2)
        approver, store, cron = ScriptedApprover(), PlanStore(Path(tempfile.mkdtemp())), []

        def fake(cmd: list[str], **k: Any) -> Any:
            if cmd == ["crontab", "-"]:
                cron[:] = k["input"].splitlines()
            return mock.Mock(returncode=0, stdout="\n".join(cron), stderr="")

        server = build_orchestration_server(pipeline=flow, store=store, crontab=CronTab(fake), approver=approver)
        out = run(server, "schedule_monitor", contact_id=CONTACT)
        self.assertEqual(out["status"], "installed")
        self.assertEqual(len(cron), 3)
        self.assertEqual([line.rsplit(":", 1)[1] for line in cron], ["preflight", "capture", "settle"])
        self.assertEqual(approver.calls, [])  # a read-only monitor asks nobody
        plan = store.load(CONTACT)
        self.assertFalse(plan.auto_process)
        self.assertEqual(run(server, "list_monitors")["monitors"][0]["contact_id"], CONTACT)
        self.assertEqual(run(server, "cancel_monitor", contact_id=CONTACT)["cron_lines_removed"], 3)
        self.assertEqual(cron, [])

    def test_unattended_processing_needs_a_person_and_is_recorded(self) -> None:
        flow, *_ = pipeline()
        flow.clients.groundstation.start = datetime.now(UTC) + timedelta(days=2)
        approver, store = ScriptedApprover("alex"), PlanStore(Path(tempfile.mkdtemp()))
        server = build_orchestration_server(
            pipeline=flow,
            store=store,
            crontab=CronTab(lambda *a, **k: mock.Mock(returncode=0, stdout="", stderr="")),
            approver=approver,
        )
        run(server, "schedule_monitor", contact_id=CONTACT, auto_process=True)
        self.assertIn("without asking again", approver.calls[0][0])
        plan = store.load(CONTACT)
        self.assertEqual((plan.auto_process, plan.approved_by), (True, "alex"))
        approver.decision = None
        out = run(server, "schedule_monitor", contact_id=OTHER, auto_process=True)
        self.assertEqual(out["status"], "denied")
        with self.assertRaises(ERRORS):
            store.load(OTHER)


if __name__ == "__main__":
    unittest.main()
