"""The single outbound path for orbit feeds."""

from __future__ import annotations

import ipaddress
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NoReturn
from urllib.parse import urlsplit

from .network import SourceRegistry, Transport, TransportRequest, address_is_public
from .parser import FeedAuditEntry, FeedRejected, parse_feed
from .tle import TLE

TRANSIENT_FEED_REASONS = frozenset({"secure transport failed", "DNS resolution failed"})


def fetch_with_retry(
    fetcher: object,
    url: str,
    *,
    attempts: int = 3,
    delay_seconds: float = 1.0,
    backoff: float = 2.0,
    sleep: Callable[[float], None] | None = None,
    on_retry: Callable[[int, int, float, Exception], None] | None = None,
) -> Any:
    """Fetch one URL, retrying only transient network failures.

    Policy, validation and content failures are never retried. ``on_retry``
    receives the failed attempt number, total attempts, delay and exception.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    pause = sleep or time.sleep
    for attempt in range(1, attempts + 1):
        try:
            return fetcher.fetch(url)  # type: ignore[attr-defined]
        except Exception as exc:
            transient = isinstance(exc, (TimeoutError, OSError)) or (
                isinstance(exc, FeedRejected) and exc.reason in TRANSIENT_FEED_REASONS
            )
            if attempt >= attempts or not transient:
                raise
            delay = delay_seconds * (backoff ** (attempt - 1))
            if on_retry is not None:
                on_retry(attempt, attempts, delay, exc)
            pause(delay)
    raise AssertionError("unreachable")


@dataclass(frozen=True)
class FetchResult:
    source_host: str
    url: str
    pinned_address: str
    records: tuple[TLE, ...]


class FeedFetcher:
    """Fetch one allowlisted URL, pin its address, and parse the result.

    The fetcher has one request path. It refuses redirects, private or
    otherwise non-public addresses, unexpected schemes/ports/paths, oversized
    bodies, and malformed feed content. It never returns raw feed text.
    """

    def __init__(
        self,
        *,
        registry: SourceRegistry | None = None,
        resolver: Callable[[str], Sequence[str]] | None = None,
        transport: Transport | None = None,
        max_bytes: int = 1_048_576,
        max_records: int = 100,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.registry = registry or SourceRegistry()
        self.resolver = resolver or (lambda host: _default_resolver(host, 443))
        self.transport = transport or _default_transport()
        self.max_bytes = max_bytes
        self.max_records = max_records
        self.timeout_seconds = timeout_seconds
        self.audit_log: list[FeedAuditEntry] = []

    def _entry(self, outcome: str, reason: str, *, host: str | None, count: int = 0) -> None:
        self.audit_log.append(
            FeedAuditEntry(
                timestamp=datetime.now(UTC),
                outcome=outcome,
                reason=reason,
                host=host,
                record_count=count,
                source="feed-fetch",
            )
        )

    def _reject(self, reason: str, *, host: str | None) -> NoReturn:
        self._entry("rejected", reason, host=host)
        error = FeedRejected(reason, host=host)
        error._audit_logged = True  # type: ignore[attr-defined]
        raise error

    def fetch(
        self,
        url: str,
        *,
        format: str = "tle",
        sink: Callable[[TLE], None] | None = None,
    ) -> FetchResult:
        host: str | None = None
        try:
            if any(ord(char) < 32 or ord(char) == 127 for char in url):
                self._reject("URL contains control characters", host=None)
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"}:
                self._reject("URL scheme is not allowed", host=None)
            if parsed.username is not None or parsed.password is not None:
                self._reject("URL userinfo is not allowed", host=parsed.hostname)
            if parsed.fragment:
                self._reject("URL fragments are not allowed", host=parsed.hostname)
            if parsed.hostname is None:
                self._reject("URL has no host", host=None)
            host = parsed.hostname.lower().rstrip(".")
            if not host or len(host) > 253:
                self._reject("URL host is invalid", host=host)
            try:
                port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
            except ValueError as exc:
                raise FeedRejected("URL port is invalid", host=host) from exc
            path = parsed.path or "/"
            if len(path) > 2048 or len(parsed.query) > 2048:
                self._reject("URL path or query is too long", host=host)
            self.registry.check(
                scheme=parsed.scheme,
                host=host,
                port=port,
                path=path,
                format=format,
            )
            addresses = self._addresses(host, port)
            pinned = addresses[0]
            request = TransportRequest(
                url=url,
                host=host,
                port=port,
                pinned_address=pinned,
                headers={"Host": host},
                timeout_seconds=self.timeout_seconds,
                max_bytes=self.max_bytes,
            )
            response = self.transport.request(request)
            if response.remote_address is not None and (
                not address_is_public(response.remote_address) or response.remote_address != pinned
            ):
                self._reject("connected peer does not match the pinned public address", host=host)
            if 300 <= response.status < 400:
                self._reject("redirect response refused; redirects are never followed", host=host)
            if response.status != 200:
                self._reject(f"unexpected HTTP status {response.status}", host=host)
            if len(response.body) > self.max_bytes:
                self._reject("response body exceeds the byte limit", host=host)
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type and content_type not in {"text/plain", "application/json", "application/octet-stream"}:
                self._reject("response content type is not allowed", host=host)
            records = parse_feed(
                response.body,
                format=format,
                max_records=self.max_records,
                max_bytes=self.max_bytes,
                sink=sink,
            )
            self._entry("accepted", "feed validated", host=host, count=len(records))
            return FetchResult(
                source_host=host,
                url=url,
                pinned_address=pinned,
                records=tuple(records),
            )
        except FeedRejected as exc:
            if not getattr(exc, "_audit_logged", False):
                self._entry("rejected", exc.reason, host=host)
            raise
        except Exception as exc:
            self._entry("rejected", "unexpected fetch failure", host=host)
            raise FeedRejected("unexpected fetch failure", host=host) from exc

    def _addresses(self, host: str, port: int) -> list[str]:
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            if not address_is_public(host):
                self._reject("URL host is a non-public address", host=host)
            return [host]
        try:
            addresses = list(self.resolver(host))
        except Exception as exc:
            raise FeedRejected("DNS resolution failed", host=host) from exc
        if not addresses:
            self._reject("DNS returned no addresses", host=host)
        for address in addresses:
            if not address_is_public(address):
                self._reject("DNS answer contains a non-public address", host=host)
        return addresses


def _default_resolver(host: str, port: int) -> Sequence[str]:
    from .network import resolve_host

    return resolve_host(host, port)


def _default_transport() -> Transport:
    from .network import SecureHTTPTransport

    return SecureHTTPTransport()
