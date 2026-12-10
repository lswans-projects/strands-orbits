"""Configuration for the demo. Open mission choices stay behind flags."""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .errors import ConfigError

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be finite and greater than zero, got {raw!r}")
    return value


def _boolean(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


def _ground_station_mode(env: Mapping[str, str]) -> str:
    raw = env.get("ORBITS_GROUND_STATION_MODE", "sim")
    value = raw.strip().lower()
    if value != "sim":
        raise ConfigError("ORBITS_GROUND_STATION_MODE must be 'sim'; live integration is not implemented")
    return value


def _itar_model_endpoint(env: Mapping[str, str]) -> str:
    raw = env.get("ORBITS_ITAR_MODEL_ENDPOINT", "")
    if raw.strip():
        raise ConfigError("ORBITS_ITAR_MODEL_ENDPOINT is not implemented; ITAR model calls stay disabled")
    return ""


_TASKING_SETTINGS = (
    "ORBITS_TASKING_ENDPOINT_URL",
    "ORBITS_TASKING_ENDPOINT_REGION",
    "ORBITS_TASKING_ALLOWED_HOSTS",
    "ORBITS_TASKING_US_ONLY",
)


def _tasking_endpoint(
    env: Mapping[str, str], resolver: Callable[[str], Sequence[str]] | None
) -> tuple[str, str, tuple[str, ...], bool]:
    us_only = _boolean(env, "ORBITS_TASKING_US_ONLY", True)
    if not any(name in env for name in _TASKING_SETTINGS):
        return "", "", (), us_only
    url = env.get("ORBITS_TASKING_ENDPOINT_URL", "").strip()
    region = env.get("ORBITS_TASKING_ENDPOINT_REGION", "").strip()
    raw_hosts = env.get("ORBITS_TASKING_ALLOWED_HOSTS", "").split(",")
    hosts = tuple(dict.fromkeys(host for host in (raw.strip().lower().rstrip(".") for raw in raw_hosts) if host))
    if not url or not region or not hosts:
        raise ConfigError("tasking endpoint URL, region and allowed hosts must all be set together")
    # Imported here: tasking.api imports command, which imports this module.
    from .tasking.api import TaskingEndpointConfig, TaskingEndpointError

    try:
        endpoint = TaskingEndpointConfig(
            url=url, allowed_hosts=frozenset(hosts), us_only=us_only, region=region, resolver=resolver
        )
    except TaskingEndpointError as exc:
        raise ConfigError(f"tasking endpoint rejected: {exc}") from exc
    return endpoint.url, endpoint.region, hosts, endpoint.us_only


@dataclass(frozen=True)
class OrbitsConfig:
    """Demo defaults. These are not mission or flight limits."""

    max_tle_age_hours: float = 24.0
    anomaly_threshold_km: float = 10.0
    enable_basilisk: bool = False
    revocation_max_seconds: float = 60.0
    ground_station_mode: str = "sim"
    itar_model_endpoint: str = ""
    tasking_endpoint_url: str = ""
    tasking_endpoint_region: str = ""
    tasking_allowed_hosts: tuple[str, ...] = ()
    tasking_us_only: bool = True

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        resolver: Callable[[str], Sequence[str]] | None = None,
    ) -> OrbitsConfig:
        source = os.environ if env is None else env
        url, region, hosts, us_only = _tasking_endpoint(source, resolver)
        return cls(
            max_tle_age_hours=_number(source, "ORBITS_MAX_TLE_AGE_HOURS", 24.0),
            anomaly_threshold_km=_number(source, "ORBITS_ANOMALY_THRESHOLD_KM", 10.0),
            enable_basilisk=_boolean(source, "ORBITS_ENABLE_BASILISK", False),
            revocation_max_seconds=_number(source, "ORBITS_REVOCATION_MAX_SECONDS", 60.0),
            ground_station_mode=_ground_station_mode(source),
            itar_model_endpoint=_itar_model_endpoint(source),
            tasking_endpoint_url=url,
            tasking_endpoint_region=region,
            tasking_allowed_hosts=hosts,
            tasking_us_only=us_only,
        )
