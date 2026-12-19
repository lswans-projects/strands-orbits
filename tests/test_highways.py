"""The highway buffer tool, with a fake Overpass transport and no network."""

from __future__ import annotations

import json
import tempfile
import unittest
from typing import Any
from unittest import mock

from strands_orbits.groundstation import Region
from strands_orbits.highways import (
    ATTRIBUTION,
    HighwayError,
    OverpassClient,
    _dechunk,
    buffer_lines,
    highway_buffer_tool,
    utm_epsg,
)
from strands_orbits.network import TransportRequest, TransportResponse

try:
    import pyproj  # noqa: F401
    import shapely  # noqa: F401

    HAVE_GEO = True
except ImportError:  # pragma: no cover
    HAVE_GEO = False

PUBLIC = "93.184.216.34"
OHIO = "[-84.9, 38.4, -80.5, 42.0]"
LOCAL_API = "http://" + "127.0.0.1" + ":8101"


def overpass_json(lines: list[list[tuple[float, float]]]) -> bytes:
    elements = [
        {"type": "way", "id": i, "geometry": [{"lat": lat, "lon": lon} for lon, lat in line]}
        for i, line in enumerate(lines)
    ]
    return json.dumps({"elements": elements + [{"type": "node", "id": 99}]}).encode()


class FakeTransport:
    def __init__(
        self, body: bytes, status: int = 200, headers: dict[str, str] | None = None, peer: str = PUBLIC
    ) -> None:
        self.body, self.status, self.headers, self.peer = body, status, headers or {}, peer
        self.requests: list[TransportRequest] = []

    def request(self, request: TransportRequest) -> TransportResponse:
        self.requests.append(request)
        return TransportResponse(self.status, self.headers, self.body, self.peer)


def client(body: bytes, **kw: Any) -> tuple[OverpassClient, FakeTransport]:
    transport = FakeTransport(body, **kw)
    return OverpassClient(transport=transport, resolver=lambda host, port: [PUBLIC]), transport


class OverpassClientTest(unittest.TestCase):
    ROAD = [(-83.0, 40.0), (-83.0, 40.1)]

    def test_fetch_pins_the_public_address_and_reads_only_ways(self) -> None:
        overpass, transport = client(overpass_json([self.ROAD]))
        lines = overpass.highways(Region(-84.9, 38.4, -80.5, 42.0))
        self.assertEqual(lines, [self.ROAD])
        (request,) = transport.requests
        self.assertEqual((request.host, request.port, request.pinned_address), ("overpass-api.de", 443, PUBLIC))
        self.assertIn("motorway%7Ctrunk", request.url)
        self.assertIn("38.4%2C-84.9%2C42.0%2C-80.5", request.url)

    def test_refuses_private_dns_a_wrong_peer_and_a_bad_status(self) -> None:
        private = OverpassClient(transport=FakeTransport(b"{}"), resolver=lambda h, p: ["10.0.0.5"])
        with self.assertRaisesRegex(HighwayError, "non-public"):
            private.highways(Region(-84, 38, -83, 39))
        wrong, _t = client(b"{}", peer="93.184.216.99")
        with self.assertRaisesRegex(HighwayError, "pinned"):
            wrong.highways(Region(-84, 38, -83, 39))
        busy, _t = client(b"", status=429)
        with self.assertRaisesRegex(HighwayError, "429"):
            busy.highways(Region(-84, 38, -83, 39))
        junk, _t = client(b"<html>")
        with self.assertRaisesRegex(HighwayError, "JSON"):
            junk.highways(Region(-84, 38, -83, 39))

    def test_a_chunked_response_is_decoded(self) -> None:
        body = overpass_json([self.ROAD])
        chunked = f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
        self.assertEqual(_dechunk(chunked), body)
        overpass, _t = client(chunked, headers={"transfer-encoding": "chunked"})
        self.assertEqual(overpass.highways(Region(-84, 38, -83, 41)), [self.ROAD])
        with self.assertRaises(HighwayError):
            _dechunk(b"zz\r\n")


@unittest.skipUnless(HAVE_GEO, "needs the geo extra (shapely, pyproj)")
class BufferTest(unittest.TestCase):
    def test_utm_zone(self) -> None:
        self.assertEqual(utm_epsg(-83.0, 40.0), 32617)
        self.assertEqual(utm_epsg(18.0, -34.0), 32734)

    def test_a_straight_road_gets_the_euclidean_stadium_area(self) -> None:
        # Area of a straight-line buffer = 2 r L + pi r^2.
        result = buffer_lines([[(-83.0, 40.0), (-83.0, 40.1)]], distance_m=1000, center=(-83.0, 40.05), simplify_m=0)
        expected = 2 * 1.0 * result.length_km + 3.14159
        self.assertAlmostEqual(result.area_km2, expected, delta=expected * 0.01)
        self.assertEqual((result.polygons, result.utm_epsg), (1, 32617))
        self.assertEqual(result.geometry["type"], "Polygon")

    def test_no_highways_is_an_error(self) -> None:
        with self.assertRaisesRegex(HighwayError, "no highways"):
            buffer_lines([], distance_m=1000, center=(0.0, 0.0))

    def test_the_tool_saves_geojson_with_attribution_and_validates_input(self) -> None:
        overpass, _t = client(overpass_json([[(-83.0, 40.0), (-83.0, 40.1)]]))
        with tempfile.TemporaryDirectory() as folder:
            tool = highway_buffer_tool(client=overpass, output_dir=folder)
            out = tool(region_json=OHIO, distance_m=1000)
            with open(out["file"], encoding="utf-8") as saved_file:
                saved = json.load(saved_file)
            self.assertEqual(saved["features"][0]["properties"]["attribution"], ATTRIBUTION)
            self.assertEqual(saved["features"][0]["properties"]["distance_m"], 1000)
            self.assertEqual((out["ways"], out["polygons"]), (1, 1))
            self.assertNotIn("geonemo", out)
            for bad in (
                {"region_json": "[-100, 30, -80, 45]"},
                {"region_json": OHIO, "distance_m": 5},
                {"region_json": OHIO, "distance_m": 100000},
                {"region_json": OHIO, "classes": "residential"},
                {"region_json": OHIO, "simplify_m": 900},
            ):
                with self.assertRaises(HighwayError):
                    tool(**bad)

    def test_publish_posts_one_record_to_a_loopback_geonemo(self) -> None:
        overpass, _t = client(overpass_json([[(-83.0, 40.0), (-83.0, 40.1)]]))
        response = mock.MagicMock()
        response.read.return_value = b'{"accepted":1}'
        response.__enter__.return_value = response
        with tempfile.TemporaryDirectory() as folder:
            tool = highway_buffer_tool(client=overpass, output_dir=folder, geonemo_url=LOCAL_API)
            with mock.patch("urllib.request.urlopen", return_value=response) as opened:
                out = tool(region_json=OHIO, publish=True)
        self.assertEqual(out["geonemo"]["status"], "published")
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, LOCAL_API + "/v1/catalog/ingest")
        body = json.loads(request.data)
        self.assertEqual(body["collection"], "highway-buffers")
        self.assertEqual(body["records"][0]["geometry"]["type"], "Polygon")

    def test_publish_without_a_url_is_skipped_and_a_remote_url_is_refused(self) -> None:
        overpass, _t = client(overpass_json([[(-83.0, 40.0), (-83.0, 40.1)]]))
        with tempfile.TemporaryDirectory() as folder:
            out = highway_buffer_tool(client=overpass, output_dir=folder)(region_json=OHIO, publish=True)
        self.assertEqual(out["geonemo"]["status"], "skipped")
        with self.assertRaises(HighwayError):
            highway_buffer_tool(geonemo_url="http://10.0.0.5:8101")


if __name__ == "__main__":
    unittest.main()
