"""Buffer the main highways of a region by a distance in metres. An optional tool for a launch director.

Data: OpenStreetMap highways from the public Overpass API (Open Database License; keep the attribution).
Method: lines are projected to the local UTM zone and buffered in that plane, so the distance is Euclidean metres
(accurate to a fraction of a percent within one zone), then returned to WGS84. Needs the ``geo`` extra
(``shapely`` and ``pyproj``).

The only outbound path is one pinned, public-address, no-redirect HTTPS GET to ``overpass-api.de``, the same
transport the orbit-feed fetcher uses.
"""

from __future__ import annotations

import hashlib
import json
import math
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from strands import tool

from .errors import OrbitsError
from .groundstation import Region
from .network import Transport, TransportRequest, address_is_public

OVERPASS_HOST = "overpass-api.de"
OVERPASS_PATH = "/api/interpreter"
ALLOWED_CLASSES = ("motorway", "trunk", "primary")
DEFAULT_CLASSES = ("motorway", "trunk")
MAX_RESPONSE_BYTES = 40 * 1024 * 1024
MAX_PUBLISH_BYTES = 1_500_000
ATTRIBUTION = "Contains OpenStreetMap data, (c) OpenStreetMap contributors, ODbL 1.0"
Line = list[tuple[float, float]]  # (longitude, latitude)


class HighwayError(OrbitsError):
    """The highway request was refused or failed."""


def _dechunk(body: bytes) -> bytes:
    """Undo HTTP chunked transfer coding. The shared transport returns the raw body."""

    out = bytearray()
    position = 0
    while True:
        end = body.find(b"\r\n", position)
        if end < 0:
            raise HighwayError("malformed chunked response")
        try:
            size = int(body[position:end].split(b";", 1)[0], 16)
        except ValueError as exc:
            raise HighwayError("malformed chunk size") from exc
        position = end + 2
        if size == 0:
            return bytes(out)
        out += body[position : position + size]
        position += size + 2


class OverpassClient:
    """Fetch highway geometry for a region from Overpass, with pinned DNS and no redirects."""

    def __init__(
        self,
        transport: Transport | None = None,
        resolver: Callable[[str, int], Sequence[str]] | None = None,
        timeout_seconds: float = 90.0,
    ) -> None:
        if transport is None:
            from .network import SecureHTTPTransport

            transport = SecureHTTPTransport()
        if resolver is None:
            from .network import resolve_host

            resolver = resolve_host
        self.transport, self.resolver, self.timeout_seconds = transport, resolver, timeout_seconds

    def highways(self, region: Region, classes: Sequence[str] = DEFAULT_CLASSES) -> list[Line]:
        query = (
            f'[out:json][timeout:60];way["highway"~"^({"|".join(classes)})$"]'
            f"({region.south},{region.west},{region.north},{region.east});out geom;"
        )
        url = f"https://{OVERPASS_HOST}{OVERPASS_PATH}?data={quote(query)}"
        addresses = list(self.resolver(OVERPASS_HOST, 443))
        if not addresses or not all(address_is_public(a) for a in addresses):
            raise HighwayError("Overpass resolved to a non-public address")
        response = self.transport.request(
            TransportRequest(
                url=url,
                host=OVERPASS_HOST,
                port=443,
                pinned_address=addresses[0],
                headers={"Host": OVERPASS_HOST},
                timeout_seconds=self.timeout_seconds,
                max_bytes=MAX_RESPONSE_BYTES,
            )
        )
        if response.remote_address is not None and response.remote_address != addresses[0]:
            raise HighwayError("connected peer does not match the pinned address")
        if response.status != 200:
            raise HighwayError(f"Overpass answered HTTP {response.status}")
        body = response.body
        if response.headers.get("transfer-encoding", "").lower() == "chunked":
            body = _dechunk(body)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HighwayError("Overpass did not return JSON") from exc
        lines: list[Line] = []
        for element in data.get("elements", []):
            geometry = element.get("geometry") if element.get("type") == "way" else None
            if geometry and len(geometry) >= 2:
                lines.append([(float(p["lon"]), float(p["lat"])) for p in geometry])
        return lines


@dataclass(frozen=True)
class BufferResult:
    geometry: dict[str, Any]
    ways: int
    length_km: float
    area_km2: float
    polygons: int
    utm_epsg: int


def utm_epsg(longitude: float, latitude: float) -> int:
    zone = int((longitude + 180.0) // 6.0) % 60 + 1
    return (32600 if latitude >= 0 else 32700) + zone


def buffer_lines(
    lines: Sequence[Line], *, distance_m: float, center: tuple[float, float], simplify_m: float = 50.0
) -> BufferResult:
    """Buffer WGS84 lines by distance_m in the UTM plane of the region centre."""

    try:
        from pyproj import Transformer
        from shapely.geometry import LineString, mapping
        from shapely.ops import transform, unary_union
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise HighwayError("install the geo extra: pip install 'strands-orbits[geo]'") from exc
    if not lines:
        raise HighwayError("no highways found in that region")
    epsg = utm_epsg(*center)
    forward = Transformer.from_crs(4326, epsg, always_xy=True).transform
    backward = Transformer.from_crs(epsg, 4326, always_xy=True).transform
    metric = [transform(forward, LineString(line)) for line in lines]
    merged = unary_union(metric)
    shape = merged.buffer(distance_m)
    if simplify_m > 0:
        shape = shape.simplify(simplify_m)
    length_km = float(merged.length) / 1000.0
    area_km2 = float(shape.area) / 1e6
    polygons = len(shape.geoms) if hasattr(shape, "geoms") else 1
    geometry = mapping(transform(backward, shape))
    return BufferResult(
        json.loads(json.dumps(geometry)),
        ways=len(lines),
        length_km=length_km,
        area_km2=area_km2,
        polygons=polygons,
        utm_epsg=epsg,
    )


def _loopback(url: str) -> bool:
    return (urlsplit(url).hostname or "") in {"127.0.0.1", "localhost", "::1"}


def highway_buffer_tool(
    *,
    client: OverpassClient | None = None,
    output_dir: str | Path | None = None,
    geonemo_url: str = "",
    geonemo_token: str = "local",  # noqa: S107 - the development stack accepts any token
    geonemo_collection: str = "highway-buffers",
) -> Any:
    """A Strands tool: buffer the main highways of a region and save the result as GeoJSON."""

    if geonemo_url and not _loopback(geonemo_url):
        raise HighwayError("geonemo_url must be a loopback address (use an SSM port forward)")
    overpass = client or OverpassClient()
    out_dir = Path(output_dir) if output_dir else Path.cwd() / "orbits-out"

    @tool(
        name="orbits_highway_buffer",
        description=(
            "Buffer the main highways (motorway and trunk by default) of a region by a distance in metres, as a "
            "Euclidean buffer in the local UTM plane. Input region_json is [west, south, east, north] in degrees, "
            "at most 8 x 8 degrees. Saves a GeoJSON file and returns its path and size. Data is OpenStreetMap "
            "(ODbL): keep the attribution. Set publish=true to also add it to GeoNeMo as a catalog record."
        ),
    )
    def highway_buffer(
        region_json: str,
        distance_m: float = 1000.0,
        classes: str = "motorway,trunk",
        simplify_m: float = 50.0,
        publish: bool = False,
    ) -> dict[str, Any]:
        region = Region.from_json(region_json)
        if region.east - region.west > 8 or region.north - region.south > 8:
            raise HighwayError("highway buffers are limited to 8 x 8 degrees; ask for a smaller region")
        if not math.isfinite(distance_m) or not 10 <= distance_m <= 20_000:
            raise HighwayError("distance_m must be between 10 and 20000")
        if not math.isfinite(simplify_m) or not 0 <= simplify_m <= distance_m / 2:
            raise HighwayError("simplify_m must be between 0 and half the distance")
        wanted = tuple(sorted({c.strip() for c in classes.split(",") if c.strip()}))
        if not wanted or not set(wanted) <= set(ALLOWED_CLASSES):
            raise HighwayError(f"classes must be from {', '.join(ALLOWED_CLASSES)}")
        lines = overpass.highways(region, wanted)
        centre = ((region.west + region.east) / 2.0, (region.south + region.north) / 2.0)
        result = buffer_lines(lines, distance_m=distance_m, center=centre, simplify_m=simplify_m)
        key = json.dumps([region.as_list(), distance_m, wanted, simplify_m], sort_keys=True)
        name = "highway-buffer-" + hashlib.sha256(key.encode()).hexdigest()[:10]
        feature: dict[str, Any] = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": result.geometry,
                    "properties": {
                        "distance_m": distance_m,
                        "classes": list(wanted),
                        "region": region.as_list(),
                        "method": f"Euclidean buffer in EPSG:{result.utm_epsg}, simplified to {simplify_m:g} m",
                        "attribution": ATTRIBUTION,
                    },
                }
            ],
        }
        payload = json.dumps(feature, separators=(",", ":"))
        out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = out_dir / f"{name}.geojson"
        path.write_text(payload, encoding="utf-8")
        summary: dict[str, Any] = {
            "file": str(path),
            "ways": result.ways,
            "highway_length_km": round(result.length_km, 1),
            "buffer_area_km2": round(result.area_km2, 1),
            "polygons": result.polygons,
            "bytes": len(payload),
            "method": feature["features"][0]["properties"]["method"],
            "attribution": ATTRIBUTION,
        }
        if publish:
            summary["geonemo"] = _publish(
                geonemo_url, geonemo_token, geonemo_collection, name, result.geometry, region, distance_m, payload
            )
        return summary

    return highway_buffer


def _publish(
    url: str,
    token: str,
    collection: str,
    name: str,
    geometry: dict[str, Any],
    region: Region,
    distance: float,
    payload: str,
) -> dict[str, Any]:
    if not url:
        return {"status": "skipped", "reason": "no GeoNeMo URL is configured"}
    if len(payload) > MAX_PUBLISH_BYTES:
        return {
            "status": "skipped",
            "reason": "buffer is too large for one record; raise simplify_m or shrink the region",
        }
    body = json.dumps(
        {
            "collection": collection,
            "records": [
                {
                    "id": name,
                    "text": f"Euclidean {distance:g} m buffer of the main highways of {region.as_list()} (OSM)",
                    "metadata": {"product": "highway-buffer", "distance_m": distance, "attribution": ATTRIBUTION},
                    "geometry": geometry,
                }
            ],
        }
    ).encode()
    request = urllib.request.Request(  # noqa: S310 - loopback only, checked in highway_buffer_tool
        url.rstrip("/") + "/v1/catalog/ingest",
        body,
        {"Authorization": "Bearer " + token, "Content-Type": "application/json", "Idempotency-Key": "hwy-" + name},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return {
                "status": "published",
                "collection": collection,
                "record": name,
                "response": json.loads(response.read()),
            }
    except Exception as exc:  # noqa: BLE001 - report, do not hide the saved file
        return {"status": "failed", "error": type(exc).__name__}
