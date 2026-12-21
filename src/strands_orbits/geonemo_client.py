"""A small client for a GeoNeMo server you already run. It does not install or import GeoNeMo.

GeoNeMo is large (databases, a vector store, GPU images). strands-orbits only talks to its HTTP API, so you can use
the rest of this package with no GeoNeMo at all, and point this client at one when you have it.

The URL must be loopback (``127.0.0.1``), for example an SSM port forward to a GeoNeMo host. The development stack
listens on loopback only and accepts any bearer token.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlsplit

from .errors import ConfigError, OrbitsError

MAX_RESPONSE = 2_000_000
MAX_RECORDS = 50


class GeoNemoError(OrbitsError):
    """GeoNeMo could not be reached, or refused the request."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def loopback(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and (parts.hostname or "") in {"127.0.0.1", "localhost", "::1"}


class GeoNemoClient:
    def __init__(self, url: str, token: str = "local", timeout: float = 30.0) -> None:  # noqa: S107 - dev stack token
        if not loopback(url):
            raise ConfigError("the GeoNeMo URL must be a loopback address (use an SSM port forward to the host)")
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GeoNemoClient | None:
        """None when no GeoNeMo is configured, so callers can say how to set one up."""
        source = os.environ if env is None else env
        url = (source.get("ORBITS_GEONEMO_URL") or source.get("ORBITS_GS_GEONEMO_URL") or "").strip()
        if not url:
            return None
        token = (source.get("ORBITS_GEONEMO_TOKEN") or source.get("ORBITS_GS_GEONEMO_TOKEN") or "local").strip()
        return cls(url, token)

    def _call(self, method: str, path: str, body: Any = None, headers: Mapping[str, str] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(  # noqa: S310 - loopback only, checked in __init__
            self.url + path,
            data,
            {"Authorization": "Bearer " + self.token, "Content-Type": "application/json", **(headers or {})},
            method=method,
        )
        try:
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            raise GeoNemoError(f"GeoNeMo answered {exc.code} for {method} {path}") from exc
        except OSError as exc:
            raise GeoNemoError(f"could not reach GeoNeMo at {self.url}: {type(exc).__name__}") from exc
        if len(raw) > MAX_RESPONSE:
            raise GeoNemoError("GeoNeMo sent more data than this client accepts")
        try:
            return json.loads(raw) if raw else {}
        except ValueError as exc:
            raise GeoNemoError("GeoNeMo sent something that is not JSON") from exc

    # ------------------------------------------------------------------------------------------ reads
    def collections(self) -> Any:
        return self._call("GET", "/v1/catalog/collections")

    def search(self, collection: str, *, text: str = "", when_from: str = "", when_to: str = "", limit: int = 5) -> Any:
        body: dict[str, Any] = {"collection": collection, "limit": max(1, min(int(limit), MAX_RECORDS))}
        if text:
            body["text"] = text
        if when_from:
            body["when_from"] = when_from
        if when_to:
            body["when_to"] = when_to
        return self._call("POST", "/v1/catalog/search", body)

    def record(self, collection: str, record_id: str) -> Any:
        return self._call(
            "GET", f"/v1/catalog/collections/{quote(collection, safe='')}/records/{quote(record_id, safe='')}"
        )

    def layers(self, collection: str) -> Any:
        return self._call("GET", f"/v1/catalog/collections/{quote(collection, safe='')}/layers")

    # ----------------------------------------------------------------------------------------- exports
    def ingest(self, collection: str, records: list[dict[str, Any]], idempotency_key: str) -> Any:
        """Add records to a collection. The same key twice does not add them twice."""
        if not records or len(records) > MAX_RECORDS:
            raise GeoNemoError(f"send between 1 and {MAX_RECORDS} records at a time")
        return self._call(
            "POST",
            "/v1/catalog/ingest",
            {"collection": collection, "records": records},
            {"Idempotency-Key": idempotency_key},
        )


def stac_to_record(stac: Mapping[str, Any], contact_id: str = "") -> dict[str, Any]:
    """The GeoNeMo catalog record for one pass, from its STAC item. Same mapping as the pipeline's register step."""
    properties = stac.get("properties") or {}
    band = properties.get("jpss1:band", "band")
    platform = properties.get("platform", "satellite")
    instruments = ", ".join(properties.get("instruments", []))
    record: dict[str, Any] = {
        "id": f"{stac['id']}_{band}",
        "text": f"{platform} {instruments} band {band} pass, from AWS Ground Station.",
        "metadata": {
            "platform": properties.get("platform"),
            "sensor": instruments,
            "band": band,
            "granule_count": len(properties.get("jpss1:granules", [])),
            "crs": properties.get("proj:code"),
            "source": "aws-ground-station",
            "contact_id": contact_id,
        },
        "geometry": stac.get("geometry"),
    }
    if properties.get("start_datetime"):
        record["acquired_at"] = properties["start_datetime"]
    return record
