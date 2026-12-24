"""A small client for a GeoNeMo server you already run. It does not install or import GeoNeMo.

GeoNeMo is large (databases, a vector store, GPU images). strands-orbits only talks to its HTTP API, so you can use
the rest of this package with no GeoNeMo at all, and point this client at one when you have it.

The URL must be loopback (``127.0.0.1``), for example an SSM port forward to a GeoNeMo host. The development stack
listens on loopback only and accepts any bearer token.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from .errors import ConfigError, OrbitsError

MAX_RESPONSE = 2_000_000
MAX_MEDIA = 8_000_000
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

    def _read(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: Mapping[str, str] | None = None,
        *,
        limit: int | None = None,
    ) -> tuple[bytes, str]:
        cap = MAX_RESPONSE if limit is None else limit
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(  # noqa: S310 - loopback only, checked in __init__
            self.url + path,
            data,
            {"Authorization": "Bearer " + self.token, "Content-Type": "application/json", **(headers or {})},
            method=method,
        )
        try:
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=self.timeout) as response:
                raw = response.read(cap + 1)
                kind = str(response.headers.get("Content-Type", ""))
        except urllib.error.HTTPError as exc:
            raise GeoNemoError(f"GeoNeMo answered {exc.code} for {method} {path.split('?', 1)[0]}") from exc
        except OSError as exc:
            raise GeoNemoError(f"could not reach GeoNeMo at {self.url}: {type(exc).__name__}") from exc
        if len(raw) > cap:
            raise GeoNemoError("GeoNeMo sent more data than this client accepts")
        return raw, kind

    def _call(self, method: str, path: str, body: Any = None, headers: Mapping[str, str] | None = None) -> Any:
        raw, _kind = self._read(method, path, body, headers)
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

    # ------------------------------------------------------------------------------------------ pictures
    def inspect_media(self, collection: str, record_id: str, asset: str = "") -> Any:
        """What a catalog record's picture is: size, bands, and how pixels sit on the ground."""
        return self._call("GET", _media_path(collection, record_id, "inspect", {"asset": asset} if asset else {}))

    def preview(
        self, collection: str, record_id: str, *, max_width: int = 768, max_height: int = 768, asset: str = ""
    ) -> dict[str, Any]:
        """A small JPEG or PNG of one record. At most 2048 pixels on a side."""
        _span("max_width", max_width, 32, 2048)
        _span("max_height", max_height, 32, 2048)
        params: dict[str, Any] = {"max_width": max_width, "max_height": max_height}
        if asset:
            params["asset"] = asset
        return self._picture(_media_path(collection, record_id, "preview", params))

    def georeferenced_window(
        self,
        collection: str,
        record_id: str,
        *,
        x: int,
        y: int,
        width: int,
        height: int,
        output_width: int = 0,
        output_height: int = 0,
        asset: str = "",
    ) -> dict[str, Any]:
        """One rectangle of a georeferenced picture, in source pixels. At most 4096 on a side."""
        for name, value in (("x", x), ("y", y)):
            _span(name, value, 0, 1_000_000)
        _span("width", width, 1, 4096)
        _span("height", height, 1, 4096)
        params: dict[str, Any] = {"x": x, "y": y, "width": width, "height": height}
        if output_width:
            _span("output_width", output_width, 1, 4096)
            params["output_width"] = output_width
        if output_height:
            _span("output_height", output_height, 1, 4096)
            params["output_height"] = output_height
        if asset:
            params["asset"] = asset
        return self._picture(_media_path(collection, record_id, "georeferenced-window", params))

    def recent_visuals(self, *, days: int = 14, limit: int = 12) -> list[dict[str, Any]]:
        """Records acquired in the last ``days`` days, newest first, across every collection."""
        _span("days", days, 1, 366)
        _span("limit", limit, 1, 50)
        start = (dt.datetime.now(dt.UTC) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        found: list[dict[str, Any]] = []
        failed: list[str] = []
        for name in _collection_names(self.collections()):
            try:
                page = self.search(name, when_from=start, limit=limit)
            except GeoNemoError as exc:
                failed.append(str(exc))
                continue
            items = page.get("items") if isinstance(page, dict) else page
            for item in items or []:
                if isinstance(item, dict) and item.get("id"):
                    found.append(
                        {
                            "collection": str(item.get("collection") or name),
                            "id": str(item["id"]),
                            "text": str(item.get("text") or ""),
                            "acquired_at": str(item.get("acquired_at") or ""),
                        }
                    )
        if not found and failed:
            raise GeoNemoError(failed[0])
        found.sort(key=lambda row: row["acquired_at"], reverse=True)
        return found[:limit]

    def _picture(self, path: str) -> dict[str, Any]:
        raw, kind = self._read("GET", path, limit=MAX_MEDIA)
        if not raw:
            raise GeoNemoError("GeoNeMo returned an empty picture")
        return {"media_type": kind.split(";", 1)[0].strip() or "application/octet-stream", "content": raw}


def _collection_names(payload: Any) -> list[str]:
    items = payload.get("items") if isinstance(payload, dict) else payload
    names = []
    for item in items or []:
        if isinstance(item, str) and item:
            names.append(item)
        elif isinstance(item, dict):
            name = item.get("name") or item.get("id")
            if isinstance(name, str) and name:
                names.append(name)
    return names


def console_base(env: Mapping[str, str] | None = None) -> str:
    """The GeoNeMo web page. Loopback only. Defaults to the local stack's console port."""
    source = os.environ if env is None else env
    url = (source.get("ORBITS_GEONEMO_CONSOLE_URL") or "http://127.0.0.1:3101").strip().rstrip("/")
    if not loopback(url):
        raise ConfigError("the GeoNeMo console URL must be a loopback address")
    return url


def console_link(collection: str, record_id: str, env: Mapping[str, str] | None = None) -> str:
    """The catalog page that opens one record."""
    if not collection or not record_id or len(collection) > 128 or len(record_id) > 512:
        raise GeoNemoError("a visual needs a collection and a record id")
    return console_base(env) + "/catalog?" + urlencode({"collection": collection, "source_id": record_id})


def console_reachable(env: Mapping[str, str] | None = None, timeout: float = 2.0) -> bool:
    """True when the console answers. A refusal still counts: the process is there."""
    request = urllib.request.Request(console_base(env) + "/catalog", method="GET")  # noqa: S310 - loopback only
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def _span(name: str, value: int, low: int, high: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise GeoNemoError(f"{name} must be {low}..{high}")


def _media_path(collection: str, record_id: str, action: str, params: Mapping[str, Any]) -> str:
    base = f"/v1/media/records/{quote(collection, safe='')}/{quote(record_id, safe='')}/{action}"
    query = urlencode({key: value for key, value in params.items() if value != ""})
    return base + ("?" + query if query else "")


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def save_picture(content: bytes, media_type: str, stem: str) -> Any:
    """Write a picture under the package state folder. The name cannot leave that folder."""
    from .ledger import state_dir

    folder = state_dir() / "media"
    folder.mkdir(parents=True, exist_ok=True)
    suffix = ".png" if "png" in media_type else ".jpg"
    name = _SAFE_NAME.sub("_", stem).strip("._")[:80] or "picture"
    target = (folder / f"{name}{suffix}").resolve()
    if target.parent != folder.resolve() or target.is_symlink():
        raise GeoNemoError("refusing to write the picture")
    target.write_bytes(content)
    return target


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
