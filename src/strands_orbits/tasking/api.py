"""Adapt command-gate results into task results without sending anything."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit, urlunsplit

from ..command import Command, CommandResult, SimulatedCommandService
from ..network import address_is_public, resolve_host
from .task import FailureReport, TaskResult

# stale -> expired and dropped -> retryable failed per D56; no_contact and duplicate follow R13 and R18.
_GATE_TO_TASK_STATUS = {
    "executed": "executed",
    "queued": "queued",
    "held": "held",
    "denied": "denied",
    "stale": "expired",
    "dropped": "failed",
    "no_contact": "held",
    "duplicate": "denied",
}


class UnmappedGateResult(ValueError):
    pass


@runtime_checkable
class TaskingAPI(Protocol):
    def adapt(self, command: Command, gate_result: CommandResult) -> TaskResult: ...


@dataclass(frozen=True)
class Confirmed:
    command_id: str
    confirmed_at: datetime


@dataclass(frozen=True)
class Failed:
    command_id: str
    report: FailureReport


class SimulatedTaskingAPI:
    def __init__(self, service: SimulatedCommandService, *, clock: Callable[[], datetime] | None = None) -> None:
        self._service = service
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)

    def _now(self) -> datetime:
        now = self._clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("tasking clock must return a timezone-aware datetime")
        return now

    def outcome(self, command: Command, gate_result: CommandResult) -> Confirmed | Failed | None:
        if gate_result.status == "executed" and gate_result.executed is True:
            return Confirmed(gate_result.command_id, self._now())
        if gate_result.status == "dropped":
            report = FailureReport(
                code="uplink", message=gate_result.reason, stage="uplink", retryable=True, received_at=self._now()
            )
            return Failed(gate_result.command_id, report)
        return None

    def adapt(self, command: Command, gate_result: CommandResult) -> TaskResult:
        status = _GATE_TO_TASK_STATUS.get(gate_result.status) if isinstance(gate_result.status, str) else None
        if status is None:
            raise UnmappedGateResult("gate status has no task result mapping")
        if status == "executed" and gate_result.executed is not True:
            # Acceptance alone is not confirmation (D52).
            raise UnmappedGateResult("gate status executed without service execution has no task result mapping")
        outcome = self.outcome(command, gate_result) if status == "failed" else None
        return TaskResult(
            command_id=gate_result.command_id,
            task_kind=command.kind,
            satellite_id=command.satellite_id,
            status=status,
            failure_report=outcome.report if isinstance(outcome, Failed) else None,
        )


class TaskingEndpointError(ValueError):
    """A tasking endpoint is not allowed."""


def _normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


class TaskingEndpointConfig:
    """Validated deployment endpoint for a future tasking API. Nothing here opens a connection."""

    def __init__(
        self,
        *,
        url: str,
        allowed_hosts: frozenset[str],
        us_only: bool = True,
        allow_private: bool = False,
        region: str = "",
        resolver: Callable[[str], Sequence[str]] | None = None,
    ) -> None:
        # Error text never echoes the URL, host, or addresses.
        try:
            parts = urlsplit(url.strip())
            port = parts.port
        except ValueError as exc:
            raise TaskingEndpointError("tasking endpoint URL is malformed") from exc
        if parts.scheme.lower() != "https":
            raise TaskingEndpointError("tasking endpoint must use https")
        if parts.username is not None or parts.password is not None:
            raise TaskingEndpointError("tasking endpoint must not carry credentials")
        if parts.query or parts.fragment:
            raise TaskingEndpointError("tasking endpoint must not carry a query or fragment")
        if port not in (None, 443):
            raise TaskingEndpointError("tasking endpoint must use the default https port")
        hosts = frozenset(_normalize_host(host) for host in allowed_hosts) - {""}
        if not hosts:
            raise TaskingEndpointError("tasking endpoint allowlist must not be empty")
        host = _normalize_host(parts.hostname or "")
        if not host or host not in hosts:
            raise TaskingEndpointError("tasking endpoint host is not allowlisted")
        normalized_region = region.strip().lower()
        if us_only and not normalized_region.startswith("us-"):
            raise TaskingEndpointError("tasking endpoint region must be a US region")
        if not allow_private:
            self._check_public(host, resolver)
        netloc = f"[{host}]" if ":" in host else host
        self._url = urlunsplit(("https", netloc, parts.path, "", ""))
        self._allowed_hosts = hosts
        self._region = normalized_region
        self._us_only = us_only

    @staticmethod
    def _check_public(host: str, resolver: Callable[[str], Sequence[str]] | None) -> None:
        try:
            ipaddress.ip_address(host)
            addresses: Sequence[str] = [host]
        except ValueError:
            try:
                addresses = resolver(host) if resolver is not None else resolve_host(host, 443)
            except OSError as exc:
                raise TaskingEndpointError("tasking endpoint host did not resolve") from exc
        if not addresses or not all(address_is_public(address) for address in addresses):
            raise TaskingEndpointError("tasking endpoint must resolve only to public addresses")

    @property
    def url(self) -> str:
        return self._url

    @property
    def allowed_hosts(self) -> frozenset[str]:
        return self._allowed_hosts

    @property
    def region(self) -> str:
        return self._region

    @property
    def us_only(self) -> bool:
        return self._us_only
