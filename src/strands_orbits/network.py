"""Source registry and a pinned, no-redirect HTTPS transport."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import unquote, urlsplit

from .parser import FeedRejected


@dataclass(frozen=True)
class SourceSpec:
    """One recognized source. The registry proves the source, not the content."""

    host: str
    schemes: tuple[str, ...] = ("https",)
    ports: tuple[int, ...] = (443,)
    path_prefixes: tuple[str, ...] = ("/",)
    formats: tuple[str, ...] = ("tle", "omm")

    def match(self, *, scheme: str, host: str, port: int, path: str, format: str) -> str | None:
        if host != self.host.lower():
            return "host is not in the source registry"
        if scheme not in self.schemes:
            return "URL scheme is not allowed for this source"
        if port not in self.ports:
            return "port is not allowed for this source"
        if not any(path.startswith(prefix) for prefix in self.path_prefixes):
            return "path is not allowed for this source"
        decoded_path = path
        while True:
            next_path = unquote(decoded_path)
            if next_path == decoded_path:
                break
            decoded_path = next_path
        if "\\" in decoded_path or any(ord(char) < 32 or ord(char) == 127 for char in decoded_path):
            return "path contains invalid characters"
        if any(segment.partition(";")[0] in {".", ".."} for segment in decoded_path.split("/")):
            return "path contains dot segments"
        if format.lower() not in self.formats:
            return "feed format is not allowed for this source"
        return None


class SourceRegistry:
    """An explicit allowlist. Unlisted hosts are refused before DNS."""

    def __init__(self, specs: Sequence[SourceSpec] | None = None) -> None:
        if specs is None:
            specs = [
                SourceSpec(host="celestrak.org", path_prefixes=("/NORAD/elements/", "/pub/TLE/")),
                SourceSpec(host="www.celestrak.org", path_prefixes=("/NORAD/elements/", "/pub/TLE/")),
            ]
        self._specs = tuple(specs)

    @property
    def specs(self) -> tuple[SourceSpec, ...]:
        return self._specs

    def check(self, *, scheme: str, host: str, port: int, path: str, format: str) -> SourceSpec:
        reasons = [spec.match(scheme=scheme, host=host, port=port, path=path, format=format) for spec in self._specs]
        for spec, reason in zip(self._specs, reasons, strict=True):
            if reason is None:
                return spec
        if not self._specs:
            raise FeedRejected("source registry is empty", host=host)
        raise FeedRejected("source is not recognized and allowed", host=host)


@dataclass(frozen=True)
class TransportRequest:
    url: str
    host: str
    port: int
    pinned_address: str
    headers: Mapping[str, str]
    timeout_seconds: float = 10.0
    max_bytes: int = 1_048_576


@dataclass(frozen=True)
class TransportResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    remote_address: str | None = None


class Transport(Protocol):
    def request(self, request: TransportRequest) -> TransportResponse:
        """Send one request to the pinned address. Never follow redirects."""


def _ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = value.split("%", 1)[0]
    parsed = ipaddress.ip_address(address)
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return parsed.ipv4_mapped
    return parsed


def address_is_public(value: str) -> bool:
    """True only for globally routable unicast addresses."""

    try:
        address = _ip(value)
    except ValueError:
        return False
    return bool(address.is_global and not address.is_multicast)


def resolve_host(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return addresses


class SecureHTTPTransport:
    """HTTPS GET to a pinned IP with the original Host and TLS SNI.

    It never resolves the host, never follows a redirect, and refuses a
    private peer. The caller still applies the source registry and DNS checks.
    """

    def request(self, request: TransportRequest) -> TransportResponse:
        if not address_is_public(request.pinned_address):
            raise FeedRejected("transport refused a non-public pinned address", host=request.host)
        parsed = urlsplit(request.url)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        if any(ord(char) < 32 or ord(char) == 127 for char in path):
            raise FeedRejected("HTTP request path contains control characters", host=request.host)
        context = ssl.create_default_context()
        try:
            raw_socket = socket.create_connection(
                (request.pinned_address, request.port),
                timeout=request.timeout_seconds,
            )
            with context.wrap_socket(raw_socket, server_hostname=request.host) as tls_socket:
                peer = tls_socket.getpeername()[0]
                if not address_is_public(str(peer)):
                    raise FeedRejected("transport refused a non-public peer", host=request.host)
                lines = [
                    f"GET {path} HTTP/1.1",
                    f"Host: {request.host}",
                    "User-Agent: strands-orbits-feed/0.1",
                    "Accept: text/plain, application/json",
                    "Connection: close",
                ]
                for name, value in request.headers.items():
                    if name.lower() not in {"host", "connection", "content-length"}:
                        if any(ord(char) < 32 or ord(char) == 127 for char in f"{name}{value}"):
                            raise FeedRejected("HTTP header contains control characters", host=request.host)
                        lines.append(f"{name}: {value}")
                tls_socket.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = tls_socket.recv(min(65536, request.max_bytes + 1 - total))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > request.max_bytes:
                        raise FeedRejected("HTTP response exceeds the byte limit", host=request.host)
                raw = b"".join(chunks)
        except FeedRejected:
            raise
        except (OSError, ssl.SSLError) as exc:
            raise FeedRejected("secure transport failed", host=request.host) from exc
        return _parse_http_response(raw, host=request.host, peer=peer)


def _parse_http_response(raw: bytes, *, host: str, peer: str) -> TransportResponse:
    header_end = raw.find(b"\r\n\r\n")
    if header_end < 0 or header_end > 65536:
        raise FeedRejected("HTTP response headers are malformed", host=host)
    try:
        header_text = raw[:header_end].decode("iso-8859-1")
        lines = header_text.split("\r\n")
        status = int(lines[0].split(" ", 2)[1])
    except (UnicodeDecodeError, IndexError, ValueError) as exc:
        raise FeedRejected("HTTP status line is malformed", host=host) from exc
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            raise FeedRejected("HTTP header is malformed", host=host)
        name, value = line.split(":", 1)
        headers[name.strip().lower()] = value.strip()
    return TransportResponse(
        status=status,
        headers=headers,
        body=raw[header_end + 4 :],
        remote_address=peer,
    )
