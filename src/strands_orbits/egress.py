"""Local egress guard for agent-side network attempts.

The deployed network layer still needs a firewall and flow logs. This guard
provides the same deny-by-default decision inside the demo and records a
flow-log-shaped entry for tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from .network import SourceRegistry


class EgressDenied(Exception):
    """An outbound request is not allowed."""


@dataclass(frozen=True)
class FlowLogEntry:
    timestamp: datetime
    action: str
    method: str
    host: str
    reason: str

    def __str__(self) -> str:
        return f"{self.timestamp.isoformat()} {self.action} {self.method} {self.host} {self.reason}"


class EgressGuard:
    def __init__(self, registry: SourceRegistry | None = None) -> None:
        self.registry = registry or SourceRegistry()
        self.flow_log: list[FlowLogEntry] = []

    def _record(self, action: str, method: str, host: str, reason: str) -> None:
        self.flow_log.append(
            FlowLogEntry(
                timestamp=datetime.now(UTC),
                action=action,
                method=method,
                host=host,
                reason=reason,
            )
        )

    def send(
        self,
        method: str,
        url: str,
        *,
        data: bytes | None = None,
    ) -> FlowLogEntry:
        try:
            parsed = urlsplit(url)
        except ValueError:
            self._record("DROP", method.upper(), "-", "invalid URL")
            raise EgressDenied("destination is not allowlisted") from None
        host = parsed.hostname or "-"
        if method.upper() != "GET" or data is not None:
            self._record("DROP", method.upper(), host, "only allowlisted GET feeds are permitted")
            raise EgressDenied("only allowlisted GET feeds are permitted")
        try:
            port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
            self.registry.check(
                scheme=parsed.scheme,
                host=(parsed.hostname or "").lower().rstrip("."),
                port=port,
                path=parsed.path or "/",
                format="tle",
            )
        except Exception as exc:
            self._record("DROP", method.upper(), host, "destination is not allowlisted")
            raise EgressDenied("destination is not allowlisted") from exc
        self._record("ALLOW", method.upper(), host, "allowlisted feed GET")
        return self.flow_log[-1]
