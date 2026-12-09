"""Dashboard bind settings. Loopback only; every value is validated."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from ..errors import ConfigError

ALLOWED_HOSTS: Final[tuple[str, ...]] = ("127.0.0.1", "::1")
DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8765
MIN_PORT: Final = 1024
MAX_PORT: Final = 65535
MAX_BODY_BYTES: Final = 64 * 1024


def validate_host(host: object) -> str:
    """Return ``host`` if it is an allowed loopback literal, else raise ``ConfigError``."""
    if not isinstance(host, str) or host not in ALLOWED_HOSTS:
        raise ConfigError(f"dashboard host must be one of {ALLOWED_HOSTS}, got {host!r}")
    return host


def validate_port(port: object) -> int:
    """Return ``port`` if it is an int in 1024-65535, else raise ``ConfigError``."""
    if isinstance(port, bool) or not isinstance(port, int) or not MIN_PORT <= port <= MAX_PORT:
        raise ConfigError(f"dashboard port must be an integer in {MIN_PORT}-{MAX_PORT}, got {port!r}")
    return port


@dataclass(frozen=True)
class DashboardSettings:
    """Where the dashboard listens. Defaults ignore the environment; use ``from_env`` to read it."""

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT

    def __post_init__(self) -> None:
        validate_host(self.host)
        validate_port(self.port)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> DashboardSettings:
        source = os.environ if env is None else env
        raw_port = source.get("ORBITS_DASHBOARD_PORT")
        if raw_port is None:
            port = DEFAULT_PORT
        elif raw_port.isascii() and raw_port.isdigit() and len(raw_port) <= len(str(MAX_PORT)):
            port = int(raw_port)
        else:
            raise ConfigError(f"ORBITS_DASHBOARD_PORT must be an integer, got {raw_port!r}")
        return cls(host=source.get("ORBITS_DASHBOARD_HOST", DEFAULT_HOST), port=port)
