"""SkyFi tasking: validate before any order, and deliver into the pipeline bucket. No network."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from strands_orbits.geonemo_client import stac_to_record
from strands_orbits.imagery import ImageryError, ImageryRequest, Quote
from strands_orbits.purchasing import PurchasingStatus
from strands_orbits.skyfi import SkyFiProvider, landing, resolution_band, stac_item

REQUEST = ImageryRequest(
    -84.0, 39.0, -83.0, 40.0, "2026-12-20T00:00:00Z", "2026-12-21T00:00:00Z", sensor="optical", resolution_m=3
)
KEY = REQUEST.key("skyfi")
BUCKET, PREFIX = "pipeline-bucket", "managed-demod/workshop-pipeline/skyfi/"


class FakeSkyFi:
    def __init__(self, cents: int = 2500, price_change: int | None = None) -> None:
        self.cents, self.price_change, self.calls = cents, price_change, []

    def call(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        if name == "skyfi_validate_tasking_order":
            cents = self.price_change if self.price_change is not None else self.cents
            return {"estimatedCostCents": cents, "provider": "PLANET", "aoiSqkm": 12.5}
        if name == "skyfi_place_tasking_order":
            return {"id": "order-1", "status": "CREATED"}
        if name == "skyfi_get_order":
            return {"id": arguments["order_id"], "status": "DELIVERY_COMPLETED", "deliveryParams": {"bucket": BUCKET}}
        raise AssertionError(name)


class FakeS3:
    def __init__(self) -> None:
        self.puts: list[dict] = []

    def put_object(self, **kwargs: object) -> None:
        self.puts.append(dict(kwargs))


def provider(fake: FakeSkyFi | None = None) -> tuple[SkyFiProvider, FakeSkyFi]:
    fake = fake or FakeSkyFi()
    return SkyFiProvider(fake, bucket=BUCKET, prefix=PREFIX), fake


class LandingTest(unittest.TestCase):
    def test_the_folder_is_inside_the_pipeline_prefix(self) -> None:
        landed = landing(BUCKET, PREFIX, KEY)
        self.assertEqual(landed["delivery_method"], "S3_SERVICE_ACCOUNT")
        self.assertEqual(landed["delivery_params"], {"bucket": BUCKET, "subfolder": PREFIX + KEY})
        self.assertEqual(landed["s3_uri"], f"s3://{BUCKET}/{PREFIX}{KEY}/")
        for bad in ("", "/skyfi/", "skyfi", "skyfi/../x/", "SKYFI/"):
            with self.assertRaises(ImageryError):
                landing(BUCKET, bad, KEY)

    def test_the_stac_item_registers_in_geonemo(self) -> None:
        item = stac_item(REQUEST, item_id=KEY, s3_uri=f"s3://{BUCKET}/{PREFIX}{KEY}/", provider="skyfi")
        record = stac_to_record(item, "")
        self.assertEqual(record["id"], f"{KEY}_band")
        self.assertEqual(record["geometry"]["type"], "Polygon")
        self.assertEqual(record["acquired_at"], REQUEST.start)


class OrderTest(unittest.TestCase):
    def test_a_quote_validates_and_never_places(self) -> None:
        desk, fake = provider()
        quote = desk.quote(REQUEST)
        self.assertEqual((quote.price, quote.currency, quote.details["provider"]), (25.0, "USD", "PLANET"))
        self.assertEqual([name for name, _ in fake.calls], ["skyfi_validate_tasking_order"])

    def test_an_order_rechecks_the_price_and_names_the_pipeline_folder(self) -> None:
        desk, fake = provider()
        quote = desk.quote(REQUEST)
        order = desk.order(REQUEST, quote, KEY)
        self.assertEqual(order.order_id, "order-1")
        self.assertEqual(order.delivery["s3_uri"], f"s3://{BUCKET}/{PREFIX}{KEY}/")
        placed = fake.calls[-1]
        self.assertEqual(placed[0], "skyfi_place_tasking_order")
        params = placed[1]["delivery_params"]
        self.assertEqual(set(params), {"bucket", "subfolder"})
        self.assertNotIn("secret", str(placed[1]).lower())
        self.assertEqual(placed[1]["metadata"]["idempotency_key"], KEY)
        self.assertEqual(placed[1]["productType"], "DAY")
        self.assertEqual(placed[1]["resolution"], "HIGH")
        store = FakeS3()
        writing, _fake = provider()
        writing.s3 = store
        quote = writing.quote(REQUEST)
        written = writing.order(REQUEST, quote, KEY)
        self.assertEqual(store.puts[0]["Key"], f"{PREFIX}{KEY}/item_stac.json")
        self.assertEqual(written.delivery["stac_uri"], f"s3://{BUCKET}/{PREFIX}{KEY}/item_stac.json")
        saved = json.loads(store.puts[0]["Body"])
        self.assertEqual(saved["id"], KEY)

    def test_a_changed_price_orders_nothing(self) -> None:
        desk, fake = provider(FakeSkyFi(price_change=9900))
        quote = Quote(provider="skyfi", price=25.0, currency="USD")
        with self.assertRaisesRegex(ImageryError, "price changed"):
            desk.order(REQUEST, quote, KEY)
        self.assertNotIn("skyfi_place_tasking_order", [name for name, _ in fake.calls])

    def test_status_maps_delivery_and_cancel_is_refused(self) -> None:
        desk, _fake = provider()
        self.assertEqual(desk.status("order-1").status, "delivered")
        with self.assertRaisesRegex(ImageryError, "no cancel"):
            desk.cancel("order-1")

    def test_resolution_bands(self) -> None:
        self.assertEqual(
            [resolution_band(m) for m in (None, 0.3, 0.5, 1, 5, 10, 30)],
            ["HIGH", "ULTRA HIGH", "SUPER HIGH", "VERY HIGH", "HIGH", "MEDIUM", "LOW"],
        )


class SwitchOn:
    def status(self) -> PurchasingStatus:
        return PurchasingStatus(True, "on")


class DeskToolTest(unittest.TestCase):
    def test_the_chat_orders_through_the_desk_into_the_pipeline_bucket(self) -> None:
        from strands_orbits.imagery import ImageryDesk
        from strands_orbits.ledger import Ledger
        from strands_orbits.skyfi import SkyFiProvider, configured, desk_tools

        class Yes:
            def approve(self, summary: str, code: str, ttl_seconds: int) -> str:
                return "tester"

        fake = FakeSkyFi()
        with tempfile.TemporaryDirectory() as folder:
            desk = ImageryDesk(
                {"skyfi": SkyFiProvider(fake, bucket=BUCKET, prefix=PREFIX)},
                Yes(),
                purchasing=SwitchOn(),
                max_usd=100,
                max_km2=20000,
                ledger=Ledger(Path(folder) / "ledger.jsonl"),
            )
            tools = {item.tool_name: item for item in desk_tools(desk)}
            quoted = tools["skyfi_quote"](-84.0, 39.0, -83.0, 40.0, REQUEST.start, REQUEST.end)
            self.assertEqual(quoted["status"], "quoted")
            ordered = tools["skyfi_order"](-84.0, 39.0, -83.0, 40.0, REQUEST.start, REQUEST.end)
        self.assertEqual(ordered["status"], "ordered")
        self.assertEqual(ordered["status"], "ordered")
        self.assertTrue(ordered["delivery"]["s3_uri"].startswith(f"s3://{BUCKET}/{PREFIX}"))
        self.assertEqual([name for name, _ in fake.calls].count("skyfi_place_tasking_order"), 1)
        env = {
            "ORBITS_SKYFI_TOKEN": "token-value",
            "ORBITS_PIPELINE_BUCKET": BUCKET,
            "ORBITS_PIPELINE_OUTPUT_PREFIX": "managed-demod/workshop-pipeline/",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            found = configured()
        self.assertEqual(found["skyfi"].bucket, BUCKET)
        self.assertEqual(found["skyfi"].prefix, "managed-demod/workshop-pipeline/skyfi/")

    def test_a_saved_pipeline_bucket_reaches_skyfi_without_a_second_export(self) -> None:
        from strands_orbits import awssetup, features

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "features.toml").write_text("enabled = []\n")
            awssetup.save_settings(
                awssetup.AwsSettings(pipeline_bucket=BUCKET, pipeline_output_prefix="managed-demod/workshop-pipeline/"),
                root / "aws.toml",
            )
            env = {"ORBITS_CONFIG_DIR": folder, "ORBITS_SKYFI_TOKEN": "token-value"}
            features.apply_environment(env)
        self.assertEqual(env["ORBITS_PIPELINE_BUCKET"], BUCKET)
        with mock.patch.dict(os.environ, env, clear=True):
            from strands_orbits.skyfi import configured

            found = configured()
        self.assertEqual(found["skyfi"].bucket, BUCKET)
        self.assertEqual(found["skyfi"].prefix, "managed-demod/workshop-pipeline/skyfi/")


class LoginTest(unittest.TestCase):
    def test_login_stores_the_token_and_configured_reads_the_file(self) -> None:
        import threading
        import urllib.request
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from urllib.parse import parse_qs, urlsplit

        from strands_orbits.skyfi import configured, login, read_token

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if self.path.endswith("/register"):
                    payload = b'{"client_id":"client-1"}'
                else:
                    self.server.form = body  # type: ignore[attr-defined]
                    payload = b'{"access_token":"access-token-value","refresh_token":"refresh-token-value"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt: str, *args: object) -> None:
                return None

        fake = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        self.addCleanup(fake.shutdown)
        base = f"http://127.0.0.1:{fake.server_address[1]}"

        def opener(url: str) -> None:
            query = parse_qs(urlsplit(url).query)
            urllib.request.urlopen(  # noqa: S310 - the loopback sign-in callback this test just opened
                query["redirect_uri"][0] + "?code=good&state=" + query["state"][0], timeout=5
            )

        with tempfile.TemporaryDirectory() as folder:
            token_file = Path(folder) / "skyfi-token"
            saved = {
                "ORBITS_SKYFI_TOKEN_FILE": str(token_file),
                "ORBITS_PIPELINE_BUCKET": BUCKET,
                "ORBITS_SKYFI_PREFIX": PREFIX,
            }
            with mock.patch.dict(os.environ, saved, clear=True):
                self.assertEqual(
                    login(
                        register_url=base + "/register",
                        authorize_url=base + "/authorize",
                        token_url=base + "/token",
                        opener=opener,
                        timeout=5,
                    ),
                    "signed in",
                )
                self.assertEqual(read_token(), "access-token-value")
                self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(configured()["skyfi"].bucket, BUCKET)
            self.assertEqual((Path(folder) / "skyfi-refresh").read_text().strip(), "refresh-token-value")
