"""Adapt command-gate results into task results without sending anything."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit, urlunsplit

from ..command import Command, CommandResult, SimulatedCommandService
from ..network import resolve_host
from .task import TaskResult

# stale, dropped, no_contact and duplicate wait on OD-055 and are deliberately unmapped.
_MAPPED_GATE_STATUSES = frozenset({"executed", "queued", "held", "denied"})


class UnmappedGateResult(ValueError):
    pass


@runtime_checkable
class TaskingAPI(Protocol):
    def adapt(self, command: Command, gate_result: CommandResult) -> TaskResult: ...


class SimulatedTaskingAPI:
    def __init__(self, service: SimulatedCommandService) -> None:
        self._service = service

    def adapt(self, command: Command, gate_result: CommandResult) -> TaskResult:
        if gate_result.status not in _MAPPED_GATE_STATUSES:
            raise UnmappedGateResult(f"gate status {gate_result.status!r} has no task result mapping")
        return TaskResult(
            command_id=gate_result.command_id,
            task_kind=command.kind,
            satellite_id=command.satellite_id,
            status=gate_result.status,
        )


class TaskingEndpointError(ValueError):
    """A tasking endpoint is not allowed."""


# Explicit ranges: ipaddress.is_private also covers documentation nets such as 198.51.100.0/24.
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
)


def _normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def _is_public(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return not (
        any(address in net for net in _PRIVATE_NETWORKS)
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
    )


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
        if not addresses or not all(_is_public(address) for address in addresses):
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
