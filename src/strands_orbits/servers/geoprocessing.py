"""The geoprocessing MCP server: work with geospatial data, and send it to GeoNeMo.

It talks to a GeoNeMo you already run, over its HTTP API. It does not install GeoNeMo and imports none of it, so
the rest of strands-orbits works with no GeoNeMo on the machine. Reads search the catalog. Exports add records.
It also holds local geoprocessing that needs no GeoNeMo, such as the highway buffer (the ``geo`` extra).

Set ORBITS_GEONEMO_URL to a loopback address (an SSM port forward is fine). Until then every GeoNeMo tool answers
"unavailable" and says what to set.

Run it:  strands-orbits mcp geoprocessing
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from ..geonemo_client import GeoNemoClient, GeoNemoError, stac_to_record
from ..ledger import Ledger
from .base import READ, WRITE, make_server, safe, unavailable

INSTRUCTIONS = """Geoprocessing: search GeoNeMo, export products to it, and run local geo tools.
geonemo_* tools read the catalog and need a GeoNeMo URL; export_* tools add records and are safe to repeat.
This server never installs or starts GeoNeMo. If a tool says unavailable, tell the person what to set."""

MAX_SOURCE_BYTES = 5_000_000
_HINT = "No GeoNeMo is configured. Set ORBITS_GEONEMO_URL to a loopback address, for example an SSM port forward."


def _allowed_buckets() -> set[str]:
    named = {b.strip() for b in os.environ.get("ORBITS_EXPORT_BUCKETS", "").split(",") if b.strip()}
    pipeline = os.environ.get("ORBITS_PIPELINE_BUCKET", "").strip()
    return named | ({pipeline} if pipeline else set())


def read_source(source: str, *, s3_client: Any = None, base: Path | None = None) -> dict[str, Any]:
    """Read one small JSON file from a named S3 bucket or from the working folder. Nothing else."""
    if source.startswith("s3://"):
        bucket, _, key = source[5:].partition("/")
        if bucket not in _allowed_buckets():
            raise ConfigError(f"bucket {bucket!r} is not allowed; list it in ORBITS_EXPORT_BUCKETS")
        if not key or ".." in key.split("/"):
            raise ConfigError("the S3 key is not valid")
        if s3_client is None:
            import boto3

            s3_client = boto3.client("s3")
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read(MAX_SOURCE_BYTES + 1)
    else:
        root = (base or Path.cwd()).resolve()
        path = Path(source)
        path = path if path.is_absolute() else root / path
        if path.is_symlink() or not path.is_file() or root not in path.resolve().parents:
            raise ConfigError("a local source must be a regular file inside the working folder")
        body = path.read_bytes()[: MAX_SOURCE_BYTES + 1]
    if len(body) > MAX_SOURCE_BYTES:
        raise ConfigError("the source is larger than 5 MB")
    loaded = json.loads(body)
    if not isinstance(loaded, dict):
        raise ConfigError("the source must be a JSON object")
    return loaded


def build_geoprocessing_server(
    *,
    client: GeoNemoClient | None = None,
    s3_client: Any = None,
    ledger: Ledger | None = None,
    highway_tool: Callable[..., Any] | None = None,
) -> Any:
    server = make_server("strands-orbits-geoprocessing", INSTRUCTIONS)
    book = ledger or Ledger()

    def geonemo() -> GeoNemoClient | None:
        return client or GeoNemoClient.from_env()

    @server.tool(annotations=READ)
    @safe
    def geonemo_status() -> dict[str, Any]:
        """Is a GeoNeMo reachable, and which collections does it have?"""
        found = geonemo()
        if found is None:
            return unavailable(_HINT)
        try:
            collections = found.collections()
        except GeoNemoError as exc:
            return unavailable(str(exc))
        return {"status": "reachable", "url": found.url, "collections": collections}

    @server.tool(annotations=READ)
    @safe
    def geonemo_search(
        collection: str, text: str = "", when_from: str = "", when_to: str = "", limit: int = 5
    ) -> dict[str, Any]:
        """Search a GeoNeMo catalog collection by words and a time range (UTC, like 2026-12-20T00:00:00Z)."""
        found = geonemo()
        if found is None:
            return unavailable(_HINT)
        return {
            "status": "ok",
            "result": found.search(collection, text=text, when_from=when_from, when_to=when_to, limit=limit),
        }

    @server.tool(annotations=READ)
    @safe
    def geonemo_get_record(collection: str, record_id: str) -> dict[str, Any]:
        """Read one catalog record."""
        found = geonemo()
        if found is None:
            return unavailable(_HINT)
        return {"status": "ok", "record": found.record(collection, record_id)}

    @server.tool(annotations=READ)
    @safe
    def geonemo_list_layers(collection: str) -> dict[str, Any]:
        """List the map layers of a collection."""
        found = geonemo()
        if found is None:
            return unavailable(_HINT)
        return {"status": "ok", "layers": found.layers(collection)}

    @server.tool(annotations=WRITE)
    @safe
    def export_stac_item(source: str, collection: str, contact_id: str = "") -> dict[str, Any]:
        """Add one pass to GeoNeMo from its STAC item (an s3:// path in an allowed bucket, or a file here).

        Repeating it with the same item adds nothing new."""
        found = geonemo()
        if found is None:
            return unavailable(_HINT)
        record = stac_to_record(read_source(source, s3_client=s3_client), contact_id)
        key = "orbits-" + hashlib.sha256(f"{collection}|{record['id']}".encode()).hexdigest()[:24]
        response = found.ingest(collection, [record], key)
        book.append("geonemo_export", contact_id=contact_id, collection=collection, record=record["id"])
        return {"status": "exported", "collection": collection, "record": record["id"], "response": response}

    @server.tool(annotations=WRITE)
    @safe
    def export_record(
        collection: str,
        record_id: str,
        text: str,
        geometry_json: str = "",
        metadata_json: str = "",
        contact_id: str = "",
    ) -> dict[str, Any]:
        """Add one record to GeoNeMo: an id, a description, an optional GeoJSON geometry and optional metadata."""
        found = geonemo()
        if found is None:
            return unavailable(_HINT)
        record: dict[str, Any] = {
            "id": record_id,
            "text": text,
            "metadata": json.loads(metadata_json) if metadata_json else {},
        }
        if geometry_json:
            record["geometry"] = json.loads(geometry_json)
        key = "orbits-" + hashlib.sha256(f"{collection}|{record_id}".encode()).hexdigest()[:24]
        response = found.ingest(collection, [record], key)
        book.append("geonemo_export", contact_id=contact_id, collection=collection, record=record_id)
        return {"status": "exported", "collection": collection, "record": record_id, "response": response}

    @server.tool(annotations=WRITE)
    @safe
    def highway_buffer(
        west: float,
        south: float,
        east: float,
        north: float,
        distance_m: float = 1000.0,
        classes: str = "motorway,trunk",
        simplify_m: float = 50.0,
        publish: bool = False,
    ) -> dict[str, Any]:
        """Buffer the main highways of a box (OpenStreetMap, ODbL) by a distance in metres. Saves GeoJSON.

        Needs the ``geo`` extra. With publish=true it also adds the result to GeoNeMo."""
        try:
            tool = highway_tool
            if tool is None:
                from ..highways import highway_buffer_tool

                found = geonemo()
                tool = highway_buffer_tool(
                    geonemo_url=found.url if found else "", geonemo_token=found.token if found else "local"
                )
            return tool(  # type: ignore[no-any-return]
                region_json=json.dumps([west, south, east, north]),
                distance_m=distance_m,
                classes=classes,
                simplify_m=simplify_m,
                publish=publish,
            )
        except ImportError:
            return unavailable("the highway buffer needs the geo extra: install strands-orbits with the geo extra")

    return server
