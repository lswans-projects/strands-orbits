"""Task a commercial satellite through SkyFi's MCP server, and land the image in the pipeline bucket.

SkyFi's MCP server is ``https://mcp.skyfi.com/mcp``. A quote calls ``skyfi_validate_tasking_order``, which
does not charge. An order calls ``skyfi_place_tasking_order`` only after :class:`ImageryDesk` has a person's
approval. Delivery is ``S3_SERVICE_ACCOUNT``: SkyFi writes with its own identity, so this module never sends
bucket keys. The folder is the one the GeoNeMo register step reads, ``export_stac_item``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Protocol

from .errors import ConfigError
from .imagery import ImageryDesk, ImageryError, ImageryRequest, Order, Quote

MCP_URL = "https://mcp.skyfi.com/mcp"
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_PRODUCT = {"optical": "DAY", "sar": "SAR", "thermal": "THERMAL", "multispectral": "MULTISPECTRAL"}
_STATUS = {
    "CREATED": "queued",
    "STARTED": "queued",
    "PROVIDER_PENDING": "tasked",
    "PROVIDER_COMPLETE": "collected",
    "PROCESSING_PENDING": "collected",
    "PROCESSING_COMPLETE": "collected",
    "DELIVERY_PENDING": "collected",
    "DELIVERY_COMPLETED": "delivered",
    "PAYMENT_FAILED": "failed",
    "PLATFORM_FAILED": "failed",
    "PROVIDER_FAILED": "failed",
    "PROCESSING_FAILED": "failed",
    "DELIVERY_FAILED": "failed",
}


class SkyFiCaller(Protocol):
    """One MCP tool call. Tests pass a fake. The real one is :class:`McpSkyFi`."""

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


def resolution_band(meters: float | None) -> str:
    """SkyFi's resolution word for a ground sample distance in meters."""
    if meters is None:
        return "HIGH"
    if meters <= 0.3:
        return "ULTRA HIGH"
    if meters <= 0.5:
        return "SUPER HIGH"
    if meters <= 1:
        return "VERY HIGH"
    if meters <= 5:
        return "HIGH"
    if meters <= 10:
        return "MEDIUM"
    return "LOW"


def landing(bucket: str, prefix: str, order_key: str) -> dict[str, Any]:
    """The S3 folder SkyFi writes, and the arguments its MCP order tool expects.

    ``prefix`` is inside the pipeline bucket, so a finished image sits where GeoNeMo export reads.
    """
    if not _BUCKET.match(bucket or ""):
        raise ImageryError(f"bad bucket name {bucket!r}")
    if not prefix or prefix.startswith("/") or not prefix.endswith("/") or ".." in prefix:
        raise ImageryError(f"prefix must be a folder ending in '/', got {prefix!r}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9/_-]{0,120}", prefix):
        raise ImageryError(f"prefix has characters SkyFi's folder cannot hold, got {prefix!r}")
    if not re.fullmatch(r"[a-f0-9]{32}", order_key):
        raise ImageryError("the order key is not the desk's idempotency key")
    subfolder = f"{prefix}{order_key}"
    return {
        "s3_uri": f"s3://{bucket}/{subfolder}/",
        "delivery_method": "S3_SERVICE_ACCOUNT",
        "delivery_params": {"bucket": bucket, "subfolder": subfolder},
    }


def stac_item(request: ImageryRequest, *, item_id: str, s3_uri: str, provider: str) -> dict[str, Any]:
    """A STAC item :func:`stac_to_record` can register once the image is in ``s3_uri``."""
    ring = [
        [request.west, request.south],
        [request.east, request.south],
        [request.east, request.north],
        [request.west, request.north],
        [request.west, request.south],
    ]
    return {
        "type": "Feature",
        "stac_version": "1.0.0",
        "id": item_id,
        "geometry": {"type": "Polygon", "coordinates": [ring]},
        "bbox": [request.west, request.south, request.east, request.north],
        "properties": {
            "datetime": request.start,
            "start_datetime": request.start,
            "platform": provider,
            "instruments": [request.sensor],
        },
        "assets": {"visual": {"href": s3_uri, "roles": ["data"]}},
    }


def _wkt(request: ImageryRequest) -> str:
    return (
        f"POLYGON(({request.west} {request.south}, {request.east} {request.south}, "
        f"{request.east} {request.north}, {request.west} {request.north}, {request.west} {request.south}))"
    )


def _body(request: ImageryRequest, destination: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "aoi": _wkt(request),
        "windowStart": request.start,
        "windowEnd": request.end,
        "productType": _PRODUCT[request.sensor],
        "resolution": resolution_band(request.resolution_m),
        "delivery_method": destination["delivery_method"],
        "delivery_params": destination["delivery_params"],
        "orderLabel": f"strands-orbits-{idempotency_key[:12]}",
        "metadata": {"idempotency_key": idempotency_key, "pipeline": "geonemo"},
    }
    if request.max_cloud_percent is not None:
        body["maxCloudCoveragePercent"] = request.max_cloud_percent
    return body


def _price(payload: dict[str, Any]) -> float:
    cents = payload.get("estimatedCostCents")
    if isinstance(cents, bool) or not isinstance(cents, int) or cents <= 0:
        raise ImageryError("SkyFi did not return a price in cents")
    return cents / 100


def _as_dict(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        return result
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    content = getattr(result, "content", None) or []
    for block in content:
        text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
        if isinstance(text, str):
            try:
                loaded = json.loads(text)
            except ValueError:
                continue
            if isinstance(loaded, dict):
                return loaded
    raise ImageryError("SkyFi returned something that is not a JSON object")


class McpSkyFi:
    """Calls one tool on SkyFi's MCP server. The token stays in the header, never in the arguments."""

    def __init__(self, token: str, url: str = MCP_URL) -> None:
        if not token or any(c.isspace() for c in token) or len(token) > 4096:
            raise ConfigError("ORBITS_SKYFI_TOKEN must be the SkyFi access token, with no spaces")
        if url != MCP_URL:
            raise ConfigError(f"SkyFi MCP URL must be {MCP_URL}")
        self._token, self._url = token, url

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from strands.tools.mcp import MCPClient

        client = MCPClient(url=self._url, headers={"Authorization": "Bearer " + self._token})
        client.start()
        try:
            result = client.call_tool_sync("skyfi-call", name, arguments)
        finally:
            client.stop(None, None, None)
        if getattr(result, "isError", False):
            raise ImageryError(f"SkyFi tool {name} failed")
        return _as_dict(result)


class SkyFiProvider:
    """The imagery desk's SkyFi plug-in. ``quote`` never orders."""

    name = "skyfi"

    def __init__(self, caller: SkyFiCaller, *, bucket: str, prefix: str, s3: Any = None) -> None:
        self.caller, self.bucket, self.prefix, self.s3 = caller, bucket, prefix, s3

    def _destination(self, key: str) -> dict[str, Any]:
        return landing(self.bucket, self.prefix, key)

    def quote(self, request: ImageryRequest) -> Quote:
        key = request.key(self.name)
        payload = self.caller.call("skyfi_validate_tasking_order", _body(request, self._destination(key), key))
        return Quote(
            provider=self.name,
            price=_price(payload),
            currency="USD",
            details={"provider": str(payload.get("provider") or ""), "aoi_sqkm": payload.get("aoiSqkm")},
        )

    def order(self, request: ImageryRequest, quote: Quote, idempotency_key: str) -> Order:
        destination = self._destination(idempotency_key)
        body = _body(request, destination, idempotency_key)
        fresh = self.caller.call("skyfi_validate_tasking_order", body)
        fresh_price = _price(fresh)
        if abs(fresh_price - quote.price) > 0.009:
            raise ImageryError(
                f"SkyFi's price changed from {quote.price:.2f} to {fresh_price:.2f}; nothing was ordered"
            )
        placed = self.caller.call("skyfi_place_tasking_order", body)
        order_id = str(placed.get("id") or placed.get("orderId") or "")
        if not order_id:
            raise ImageryError("SkyFi accepted the order but returned no id")
        item = stac_item(request, item_id=idempotency_key, s3_uri=destination["s3_uri"], provider=self.name)
        stac_uri, stac_error = self._publish(idempotency_key, item)
        delivery: dict[str, Any] = {"s3_uri": destination["s3_uri"], "stac_uri": stac_uri, "stac": item}
        if stac_error:
            delivery["stac_error"] = stac_error
        return Order(provider=self.name, order_id=order_id, status="queued", delivery=delivery)

    def _publish(self, order_key: str, item: dict[str, Any]) -> tuple[str, str]:
        """Write the STAC item where export_stac_item reads it. A write failure does not undo the order."""
        object_key = f"{self.prefix}{order_key}/item_stac.json"
        uri = f"s3://{self.bucket}/{object_key}"
        if self.s3 is None:
            return uri, ""
        try:
            self.s3.put_object(
                Bucket=self.bucket, Key=object_key, Body=json.dumps(item).encode(), ContentType="application/geo+json"
            )
        except Exception as exc:  # noqa: BLE001 - the order is already placed, so the failure is reported
            return uri, type(exc).__name__
        return uri, ""

    def status(self, order_id: str) -> Order:
        payload = self.caller.call("skyfi_get_order", {"order_id": order_id})
        word = _STATUS.get(str(payload.get("status") or ""), "queued")
        raw = payload.get("deliveryParams")
        delivery: dict[str, Any] = raw if isinstance(raw, dict) else {}
        return Order(provider=self.name, order_id=order_id, status=word, delivery=delivery)

    def cancel(self, order_id: str) -> Order:
        raise ImageryError(f"SkyFi has no cancel tool; cancel order {order_id} in the SkyFi account")


class _LazyS3:
    """Opens S3 only when an order has already been placed."""

    def put_object(self, **kwargs: Any) -> Any:
        import boto3

        return boto3.client("s3").put_object(**kwargs)


def _bucket() -> str:
    return os.environ.get("ORBITS_SKYFI_BUCKET", "").strip() or os.environ.get("ORBITS_PIPELINE_BUCKET", "").strip()


def _prefix() -> str:
    explicit = os.environ.get("ORBITS_SKYFI_PREFIX", "").strip()
    if explicit:
        return explicit if explicit.endswith("/") else explicit + "/"
    base = os.environ.get("ORBITS_PIPELINE_OUTPUT_PREFIX", "").strip()
    if base and not base.endswith("/"):
        base += "/"
    return f"{base}skyfi/"


def configured() -> dict[str, SkyFiProvider]:
    """The SkyFi provider when a token is set. The bucket defaults to the pipeline bucket."""
    token = os.environ.get("ORBITS_SKYFI_TOKEN", "").strip() or read_token()
    bucket = _bucket()
    if not token and not os.environ.get("ORBITS_SKYFI_BUCKET", "").strip():
        return {}
    if not token or not bucket:
        raise ImageryError(
            "SkyFi needs ORBITS_SKYFI_TOKEN and a bucket (ORBITS_SKYFI_BUCKET or ORBITS_PIPELINE_BUCKET)"
        )
    return {"skyfi": SkyFiProvider(McpSkyFi(token), bucket=bucket, prefix=_prefix(), s3=_LazyS3())}


def _request(
    west: float,
    south: float,
    east: float,
    north: float,
    start: str,
    end: str,
    sensor: str,
    resolution_m: float | None,
    max_cloud_percent: int | None,
) -> ImageryRequest:
    return ImageryRequest(
        west=west,
        south=south,
        east=east,
        north=north,
        start=start,
        end=end,
        sensor=sensor,
        resolution_m=resolution_m,
        max_cloud_percent=max_cloud_percent,
    )


def desk_tools(desk: ImageryDesk | None = None) -> list[Any]:
    """Chat tools. An order still waits for a typed code and stays under the spending cap."""
    if desk is None:
        providers = configured()
        if not providers:
            return []
        from .groundstation import TerminalApprover

        desk = ImageryDesk(providers, TerminalApprover())
    if "skyfi" not in desk.providers:
        return []
    from strands import tool

    @tool
    def skyfi_quote(
        west: float,
        south: float,
        east: float,
        north: float,
        start: str,
        end: str,
        sensor: str = "optical",
        resolution_m: float | None = None,
        max_cloud_percent: int | None = None,
    ) -> dict[str, Any]:
        """Price a SkyFi tasking order. Does not charge. The image would land in the pipeline bucket."""
        try:
            return desk.quote(
                "skyfi", _request(west, south, east, north, start, end, sensor, resolution_m, max_cloud_percent)
            )
        except (ImageryError, ConfigError) as exc:
            return {"status": "denied", "reason": str(exc)}

    @tool
    def skyfi_order(
        west: float,
        south: float,
        east: float,
        north: float,
        start: str,
        end: str,
        sensor: str = "optical",
        resolution_m: float | None = None,
        max_cloud_percent: int | None = None,
    ) -> dict[str, Any]:
        """Order a SkyFi capture. Costs money. Needs a code typed on the terminal. Lands in the pipeline bucket."""
        try:
            return desk.order(
                "skyfi", _request(west, south, east, north, start, end, sensor, resolution_m, max_cloud_percent)
            )
        except (ImageryError, ConfigError) as exc:
            return {"status": "denied", "reason": str(exc)}

    @tool
    def skyfi_order_status(order_id: str) -> dict[str, Any]:
        """Where a SkyFi order is, and the S3 folder it delivers to."""
        try:
            return desk.status("skyfi", order_id)
        except (ImageryError, ConfigError) as exc:
            return {"status": "denied", "reason": str(exc)}

    return [skyfi_quote, skyfi_order, skyfi_order_status]


def token_path() -> Path:
    """Where the SkyFi access token is kept. Mode 0600. Never a symlink."""
    explicit = os.environ.get("ORBITS_SKYFI_TOKEN_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    config = os.environ.get("ORBITS_CONFIG_DIR", "").strip()
    if config:
        return Path(config).expanduser() / "skyfi-token"
    return Path.home() / ".config" / "strands-orbits" / "skyfi-token"


def read_token() -> str:
    path = token_path()
    if path.is_symlink():
        raise ConfigError(f"{path} is a symlink; SkyFi's token file must be a regular file")
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
    if text.startswith("{"):
        try:
            loaded = json.loads(text)
        except ValueError:
            return ""
        token = loaded.get("access_token") if isinstance(loaded, dict) else ""
        return token.strip() if isinstance(token, str) else ""
    return text.splitlines()[0].strip() if text else ""


def write_token(token: str, path: Path | None = None) -> Path:
    if not token or any(c.isspace() for c in token):
        raise ConfigError("SkyFi returned an unusable access token")
    target = path or token_path()
    if target.is_symlink():
        raise ConfigError(f"{target} is a symlink; refusing to write the SkyFi token")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(token + "\n", encoding="utf-8")
    target.chmod(0o600)
    return target


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


class _Callback(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        self.server.got = {key: values[0] for key, values in query.items() if values}  # type: ignore[attr-defined]
        body = b"Signed in to SkyFi. You can close this tab."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        return None


def _post_json(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(  # noqa: S310 - SkyFi's HTTPS host, or the loopback test server
        url, json.dumps(payload).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - SkyFi's own HTTPS, or the test server
        loaded = json.loads(response.read())
    if not isinstance(loaded, dict):
        raise ImageryError("SkyFi's sign-in returned something that is not JSON")
    return loaded


def _post_form(url: str, payload: dict[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(  # noqa: S310 - SkyFi's HTTPS host, or the loopback test server
        url, urllib.parse.urlencode(payload).encode(), {"Content-Type": "application/x-www-form-urlencoded"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
        loaded = json.loads(response.read())
    if not isinstance(loaded, dict):
        raise ImageryError("SkyFi's token response was not JSON")
    return loaded


def login(
    *,
    register_url: str = "https://mcp.skyfi.com/oauth/register",
    authorize_url: str = "https://mcp.skyfi.com/oauth/authorize",
    token_url: str = "https://mcp.skyfi.com/oauth/token",  # noqa: S107 - this is a URL, not a password
    opener: Any = None,
    timeout: float = 180,
) -> str:
    """Sign in through SkyFi's browser page and store the access token. The token is not returned."""
    server = HTTPServer(("127.0.0.1", 0), _Callback)
    server.got = {}  # type: ignore[attr-defined]
    redirect = f"http://127.0.0.1:{server.server_address[1]}/callback"
    try:
        registered = _post_json(
            register_url,
            {
                "client_name": "strands-orbits",
                "redirect_uris": [redirect],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
                "scope": "skyfi:read skyfi:write skyfi:order",
            },
        )
        client_id = str(registered.get("client_id") or "")
        if not client_id:
            raise ImageryError("SkyFi did not register a client id")
        verifier, challenge = _pkce()
        state = secrets.token_urlsafe(24)
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
                "scope": "skyfi:read skyfi:write skyfi:order",
            }
        )
        url = authorize_url + "?" + query

        threading.Thread(target=lambda: (opener or webbrowser.open)(url), daemon=True).start()
        server.timeout = timeout
        server.handle_request()
        got = dict(server.got)  # type: ignore[attr-defined]
    finally:
        server.server_close()
    if not got.get("code") or not secrets.compare_digest(str(got.get("state") or ""), state):
        raise ImageryError("SkyFi sign-in did not finish. Run: strands-orbits skyfi login")
    issued = _post_form(
        token_url,
        {
            "grant_type": "authorization_code",
            "code": got["code"],
            "redirect_uri": redirect,
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )
    access = issued.get("access_token")
    if not isinstance(access, str):
        raise ImageryError("SkyFi did not return an access token")
    write_token(access)
    refresh = issued.get("refresh_token")
    if isinstance(refresh, str) and refresh and not any(c.isspace() for c in refresh):
        write_token(refresh, token_path().with_name("skyfi-refresh"))
    return "signed in"
