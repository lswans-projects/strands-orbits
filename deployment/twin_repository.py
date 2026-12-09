"""Postgres-backed digital-twin status store for deployments.

Deployment-only: `strands_orbits` core must not import this module. The
connection is any DB-API-like object (`cursor()`, `commit()`, `rollback()`)
using `%s` placeholders, such as psycopg, signed in as the DBA role. The
repository owns the connection: every call ends its transaction.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from strands_orbits.tasking import SatelliteStatus

_SELECT_STATUS = (
    "SELECT satellite_id, version, mode, battery_percent, storage_gb, image_count, "
    "last_confirmed_command_id, status_updated_at, model, tle_epoch, tle_age_hours, "
    "error_range_low_km, error_range_high_km, source, uncertain "
    "FROM twin.satellite_status WHERE satellite_id = %s"
)
_INSERT_STATUS = (
    "INSERT INTO twin.satellite_status "
    "(satellite_id, version, last_confirmed_command_id, source, uncertain, data_tag) "
    "VALUES (%s, 0, NULL, 'unknown', false, 'ITAR') "
    "ON CONFLICT (satellite_id) DO NOTHING RETURNING satellite_id"
)
_UPDATE_STATUS = (
    "UPDATE twin.satellite_status SET version = %s, mode = %s, battery_percent = %s, storage_gb = %s, "
    "image_count = %s, last_confirmed_command_id = %s, status_updated_at = %s, model = %s, tle_epoch = %s, "
    "tle_age_hours = %s, error_range_low_km = %s, error_range_high_km = %s, source = %s, uncertain = %s "
    "WHERE satellite_id = %s AND version = %s"
)
_COMMAND_USED = "SELECT 1 FROM twin.applied_commands WHERE command_id = %s"
_INSERT_COMMAND = (
    "INSERT INTO twin.applied_commands (command_id, satellite_id, applied_at) VALUES (%s, %s, %s) "
    "ON CONFLICT (command_id) DO NOTHING RETURNING command_id"
)


class TwinRepositoryError(RuntimeError):
    """A twin read or write was rejected."""


class TwinConflictError(TwinRepositoryError):
    """`expected_version` did not match the stored version."""


class TwinCommandReused(TwinRepositoryError):
    """The command ID was already applied."""


def _utc(value: datetime | None, *, require_aware: bool = False) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise TwinRepositoryError("expected a datetime")
    if value.tzinfo is None:
        if require_aware:
            raise TwinRepositoryError("datetimes written to the twin must be timezone-aware")
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TwinRepositoryError(f"{name} must be non-empty text")
    return value


def _from_row(row: Sequence[Any]) -> SatelliteStatus:
    low, high = row[11], row[12]
    if (low is None) != (high is None):
        raise TwinRepositoryError("error range columns must both be set or both be null")
    return SatelliteStatus(
        satellite_id=row[0],
        version=row[1],
        mode=row[2],
        battery_percent=row[3],
        storage_gb=row[4],
        image_count=row[5],
        last_confirmed_command_id=row[6],
        status_updated_at=_utc(row[7]),
        model=row[8],
        tle_epoch=_utc(row[9]),
        tle_age_hours=row[10],
        error_range_km=None if low is None else (float(low), float(high)),
        source=row[13],
        uncertain=row[14],
    )


class TwinRepository:
    """Satellite status in Postgres; `apply_confirmed` is the only status write path."""

    def __init__(self, connection: object, *, clock: Callable[[], datetime] | None = None) -> None:
        self._connection: Any = connection
        self._clock = clock or (lambda: datetime.now(UTC))
        self._writer: int | None = None

    def _check_not_reentrant(self) -> None:
        if self._writer == threading.get_ident():
            raise TwinRepositoryError("apply callback must not call back into the repository")

    def register(self, satellite_id: str) -> SatelliteStatus:
        _require_text(satellite_id, "satellite_id")
        self._check_not_reentrant()
        try:
            cursor = self._connection.cursor()
            try:
                cursor.execute(_INSERT_STATUS, (satellite_id,))
                inserted = cursor.fetchone()
            finally:
                cursor.close()
            if inserted is None:
                raise TwinRepositoryError(f"satellite {satellite_id!r} is already registered")
            self._connection.commit()
        except BaseException:
            self._connection.rollback()
            raise
        return SatelliteStatus(satellite_id)

    def get(self, satellite_id: str) -> SatelliteStatus:
        self._check_not_reentrant()
        try:
            cursor = self._connection.cursor()
            try:
                cursor.execute(_SELECT_STATUS, (satellite_id,))
                row = cursor.fetchone()
            finally:
                cursor.close()
        finally:
            self._connection.rollback()
        if row is None:
            raise KeyError(satellite_id)
        return _from_row(row)

    def apply_confirmed(
        self,
        satellite_id: str,
        *,
        command_id: str,
        expected_version: int,
        apply: Callable[[SatelliteStatus], SatelliteStatus],
    ) -> SatelliteStatus:
        _require_text(command_id, "command_id")
        self._check_not_reentrant()
        try:
            cursor = self._connection.cursor()
            try:
                updated = self._apply(cursor, satellite_id, command_id, expected_version, apply)
            finally:
                cursor.close()
            self._connection.commit()
        except BaseException:
            self._connection.rollback()
            raise
        return updated

    def _apply(
        self,
        cursor: Any,
        satellite_id: str,
        command_id: str,
        expected_version: int,
        apply: Callable[[SatelliteStatus], SatelliteStatus],
    ) -> SatelliteStatus:
        cursor.execute(_COMMAND_USED, (command_id,))
        if cursor.fetchone() is not None:
            raise TwinCommandReused(f"command_id {command_id!r} was already applied")
        cursor.execute(_SELECT_STATUS + " FOR UPDATE", (satellite_id,))
        row = cursor.fetchone()
        if row is None:
            raise KeyError(satellite_id)
        current = _from_row(row)
        if expected_version != current.version:
            raise TwinConflictError(
                f"expected version {expected_version} for {satellite_id!r}, found {current.version}"
            )
        self._writer = threading.get_ident()
        try:
            candidate = apply(current)
        finally:
            self._writer = None
        if type(candidate) is not SatelliteStatus:
            raise TwinRepositoryError("apply must return a SatelliteStatus")
        if candidate.satellite_id != current.satellite_id:
            raise TwinRepositoryError("apply must not change satellite_id")
        if candidate.version != current.version:
            raise TwinRepositoryError("apply must not change version")
        now = _utc(self._clock(), require_aware=True)
        updated = replace(
            candidate,
            version=current.version + 1,
            last_confirmed_command_id=command_id,
            status_updated_at=now,
            tle_epoch=_utc(candidate.tle_epoch, require_aware=True),
        )
        low, high = updated.error_range_km if updated.error_range_km is not None else (None, None)
        cursor.execute(
            _UPDATE_STATUS,
            (
                updated.version,
                updated.mode,
                updated.battery_percent,
                updated.storage_gb,
                updated.image_count,
                command_id,
                now,
                updated.model,
                updated.tle_epoch,
                updated.tle_age_hours,
                low,
                high,
                updated.source,
                updated.uncertain,
                satellite_id,
                current.version,
            ),
        )
        if cursor.rowcount != 1:
            raise TwinConflictError(f"status row for {satellite_id!r} changed during apply")
        cursor.execute(_INSERT_COMMAND, (command_id, satellite_id, now))
        if cursor.fetchone() is None:
            raise TwinCommandReused(f"command_id {command_id!r} was applied concurrently")
        return updated
