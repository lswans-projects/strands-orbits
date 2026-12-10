"""Satellite digital-twin status and its single write path."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime

_PHYSICAL_FIELDS = ("mode", "battery_percent", "storage_gb", "image_count")


class StatusWriteError(RuntimeError):
    """A status write was rejected."""


class StaleStatusError(RuntimeError):
    """A status write used an out-of-date version."""


@dataclass(frozen=True)
class SatelliteStatus:
    satellite_id: str
    version: int = 0
    mode: str | None = None
    battery_percent: float | None = None
    storage_gb: float | None = None
    image_count: int | None = None
    last_confirmed_command_id: str | None = None
    status_updated_at: datetime | None = None
    model: str | None = None
    tle_epoch: datetime | None = None
    tle_age_hours: float | None = None
    error_range_km: tuple[float, float] | None = None
    source: str = "unknown"
    uncertain: bool = False

    @property
    def known(self) -> bool:
        return bool(self.last_confirmed_command_id)

    def as_dict(self) -> dict[str, object]:
        data: dict[str, object] = {"status": "confirmed" if self.known else "unknown"}
        for item in fields(self):
            value = getattr(self, item.name)
            if not self.known and item.name in _PHYSICAL_FIELDS:
                value = None
            elif isinstance(value, datetime):
                value = value.isoformat()
            elif isinstance(value, tuple):
                value = list(value)
            data[item.name] = value
        return data


class SatelliteStatusStore:
    """Holds one status per satellite. `apply_confirmed` is the only path that changes confirmed state;
    `mark_uncertain` only raises the uncertain flag."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._statuses: dict[str, SatelliteStatus] = {}
        self._used_command_ids: set[str] = set()
        self._writer: int | None = None

    def _check_not_reentrant(self) -> None:
        if self._writer == threading.get_ident():
            raise StatusWriteError("apply callback must not call back into the store")

    def register(self, satellite_id: str) -> SatelliteStatus:
        if not isinstance(satellite_id, str) or not satellite_id.strip():
            raise ValueError("satellite_id must be non-empty text")
        self._check_not_reentrant()
        with self._lock:
            if satellite_id in self._statuses:
                raise ValueError(f"satellite {satellite_id!r} is already registered")
            status = SatelliteStatus(satellite_id)
            self._statuses[satellite_id] = status
            return status

    def get(self, satellite_id: str) -> SatelliteStatus:
        self._check_not_reentrant()
        with self._lock:
            return self._statuses[satellite_id]

    def mark_uncertain(self, satellite_id: str) -> SatelliteStatus:
        self._check_not_reentrant()
        with self._lock:
            status = replace(self._statuses[satellite_id], uncertain=True)
            self._statuses[satellite_id] = status
            return status

    def apply_confirmed(
        self,
        satellite_id: str,
        *,
        command_id: str,
        expected_version: int,
        apply: Callable[[SatelliteStatus], SatelliteStatus],
    ) -> SatelliteStatus:
        if not isinstance(command_id, str) or not command_id.strip():
            raise StatusWriteError("command_id must be non-empty text")
        self._check_not_reentrant()
        with self._lock:
            current = self._statuses[satellite_id]
            if command_id in self._used_command_ids:
                raise StatusWriteError(f"command_id {command_id!r} was already applied")
            if expected_version != current.version:
                raise StaleStatusError(
                    f"expected version {expected_version} for {satellite_id!r}, found {current.version}"
                )
            self._writer = threading.get_ident()
            try:
                candidate = apply(current)
            finally:
                self._writer = None
            if type(candidate) is not SatelliteStatus:
                raise StatusWriteError("apply must return a SatelliteStatus")
            if candidate.satellite_id != current.satellite_id:
                raise StatusWriteError("apply must not change satellite_id")
            if candidate.version != current.version:
                raise StatusWriteError("apply must not change version")
            if candidate.uncertain != current.uncertain:
                raise StatusWriteError("apply must not change uncertain")
            now = self._clock()
            if not isinstance(now, datetime):
                raise StatusWriteError("clock must return a datetime")
            updated = replace(
                candidate,
                version=current.version + 1,
                last_confirmed_command_id=command_id,
                status_updated_at=now,
            )
            self._statuses[satellite_id] = updated
            self._used_command_ids.add(command_id)
            return updated
