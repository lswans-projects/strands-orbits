"""One-way adapter from IST schedule-results rows to Orbits tasks. Simulation only."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType

from .safety import sanitize_log_text
from .tasking.task import Task

MAX_TEXT_LENGTH = 120
COMMAND_ACTIVITIES = frozenset({"COLLECTION", "DOWNLINK"})
ACTIVITY_TYPES = COMMAND_ACTIVITIES | {"CHARGING"}
REQUIRED_FIELDS = (
    "spacecraft_id",
    "simulation_id",
    "activity_type",
    "activity_start",
    "activity_end",
    "target_id",
    "data_volume_gb",
    "power_delta_wh",
    "battery_after_wh",
    "storage_after_gb",
)


class IstRowError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class PlanMetadata:
    simulation_id: str
    data_tag: str = ""
    tle_epoch: datetime | None = None
    spacecraft_to_satellite: Mapping[str, str] = field(default_factory=dict)
    max_tle_age_hours: float = 24.0

    def __post_init__(self) -> None:
        if not isinstance(self.simulation_id, str) or not self.simulation_id.strip():
            raise ValueError("simulation_id must be non-empty text")
        if not isinstance(self.data_tag, str):
            raise ValueError("data_tag must be text")
        if not isinstance(self.tle_epoch, datetime) or self.tle_epoch.utcoffset() is None:
            raise ValueError("tle_epoch must be a timezone-aware datetime")
        age = self.max_tle_age_hours
        if type(age) not in (int, float) or not math.isfinite(age) or age <= 0:
            raise ValueError("max_tle_age_hours must be a finite positive number")
        if not isinstance(self.spacecraft_to_satellite, Mapping):
            raise ValueError("spacecraft_to_satellite must be a mapping")
        mapping = dict(self.spacecraft_to_satellite)
        for key, value in mapping.items():
            for item in (key, value):
                if not isinstance(item, str) or not item.strip():
                    raise ValueError(f"spacecraft mapping entries must be non-empty text: {item!r}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("two IST spacecraft IDs must not map to one satellite")
        object.__setattr__(self, "spacecraft_to_satellite", MappingProxyType(mapping))


@dataclass(frozen=True)
class ValidatedRow:
    spacecraft_id: str
    satellite_id: str
    simulation_id: str
    activity_type: str
    activity_start: datetime
    activity_end: datetime
    target_id: str
    target_name: str | None
    data_volume_gb: float
    power_delta_wh: float
    collection_id: str | None
    collection_type: str | None
    linked_collection_ids: tuple[str, ...]
    raw: Mapping[str, object]


@dataclass(frozen=True)
class RowReport:
    command_id: str
    task_digest: str
    ist_key: tuple[str, str]
    task_kind: str
    result: str  # built, skipped, rejected
    code: str


@dataclass(frozen=True)
class AdaptReport:
    simulation_id: str
    rows: tuple[RowReport, ...]
    tasks: tuple[Task, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "simulation_id": self.simulation_id,
            "rows": [
                {
                    "command_id": row.command_id,
                    "task_digest": row.task_digest,
                    "ist_key": list(row.ist_key),
                    "task_kind": row.task_kind,
                    "result": row.result,
                    "code": row.code,
                }
                for row in self.rows
            ],
        }


def _text(value: object, name: str, *, required: bool) -> str:
    if not isinstance(value, str):
        raise IstRowError("invalid_text", f"{name} must be text")
    cleaned = sanitize_log_text(value)
    if len(cleaned) > MAX_TEXT_LENGTH:
        raise IstRowError("invalid_text", f"{name} exceeds {MAX_TEXT_LENGTH} characters")
    if required and not cleaned.strip():
        raise IstRowError("invalid_text", f"{name} must be non-empty")
    return cleaned


def _optional_text(value: object, name: str) -> str | None:
    return None if value is None else _text(value, name, required=False)


def _number(value: object, name: str, *, non_negative: bool) -> float:
    if not isinstance(value, int | float) or type(value) not in (int, float):
        raise IstRowError("invalid_number", f"{name} must be a plain int or float")
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number):
        raise IstRowError("invalid_number", f"{name} must be finite")
    if non_negative and number < 0:
        raise IstRowError("invalid_number", f"{name} must be >= 0")
    return number


def _time(value: str, name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise IstRowError("invalid_time", f"{name} is not an ISO timestamp") from None
    if parsed.utcoffset() is None:
        raise IstRowError("naive_time", f"{name} must be timezone-aware")
    return parsed.astimezone(UTC)


def _require_aware(now: datetime) -> None:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")


class IstRowAdapter:
    def __init__(
        self,
        *,
        task_factory: Callable[[ValidatedRow, PlanMetadata], Task] | None = None,
    ) -> None:
        self._task_factory = task_factory

    def to_task(
        self,
        row: Mapping[str, object],
        plan: PlanMetadata,
        *,
        now: datetime,
    ) -> Task | None:
        _require_aware(now)
        missing = [name for name in REQUIRED_FIELDS if name not in row]
        if missing:
            raise IstRowError("missing_field", f"row is missing fields: {missing}")

        spacecraft_id = _text(row["spacecraft_id"], "spacecraft_id", required=True)
        simulation_id = _text(row["simulation_id"], "simulation_id", required=True)
        if simulation_id != plan.simulation_id:
            raise IstRowError("simulation_mismatch", "row simulation_id does not match the plan")
        activity_type = _text(row["activity_type"], "activity_type", required=True)
        if activity_type not in ACTIVITY_TYPES:
            raise IstRowError("invalid_activity_type", "activity_type must be COLLECTION, DOWNLINK, or CHARGING")
        is_command = activity_type in COMMAND_ACTIVITIES
        start_text = _text(row["activity_start"], "activity_start", required=True)
        end_text = _text(row["activity_end"], "activity_end", required=True)
        target_id = _text(row["target_id"], "target_id", required=is_command)
        target_name = _optional_text(row.get("target_name"), "target_name")
        collection_id = _optional_text(row.get("collection_id"), "collection_id")
        collection_type = _optional_text(row.get("collection_type"), "collection_type")
        linked_raw = row.get("linked_collection_ids")
        if linked_raw is None:
            linked: tuple[str, ...] = ()
        elif isinstance(linked_raw, list | tuple):
            linked = tuple(_text(item, "linked_collection_ids", required=True) for item in linked_raw)
        else:
            raise IstRowError("invalid_text", "linked_collection_ids must be a list of text")

        data_volume_gb = _number(row["data_volume_gb"], "data_volume_gb", non_negative=True)
        power_delta_wh = _number(row["power_delta_wh"], "power_delta_wh", non_negative=False)
        _number(row["battery_after_wh"], "battery_after_wh", non_negative=True)
        _number(row["storage_after_gb"], "storage_after_gb", non_negative=True)

        activity_start = _time(start_text, "activity_start")
        activity_end = _time(end_text, "activity_end")
        if activity_end <= activity_start:
            raise IstRowError("invalid_range", "activity_end must be after activity_start")

        satellite_id = plan.spacecraft_to_satellite.get(spacecraft_id)
        if satellite_id is None:
            raise IstRowError("unmapped_spacecraft", "spacecraft_id has no satellite mapping")
        if not plan.data_tag:
            raise IstRowError("untagged_plan", "plan has no data_tag")
        if plan.tle_epoch is None:
            raise IstRowError("stale_tle", "plan has no TLE epoch")
        age_hours = (now - plan.tle_epoch).total_seconds() / 3600
        if abs(age_hours) > plan.max_tle_age_hours:
            raise IstRowError("stale_tle", "plan TLE epoch is outside the allowed age")
        if is_command and activity_end <= now:
            raise IstRowError("expired", "activity_end is not after now")

        if not is_command:
            return None
        if self._task_factory is None:
            raise IstRowError("mapping_not_configured", "no task factory is configured")
        validated = ValidatedRow(
            spacecraft_id=spacecraft_id,
            satellite_id=satellite_id,
            simulation_id=simulation_id,
            activity_type=activity_type,
            activity_start=activity_start,
            activity_end=activity_end,
            target_id=target_id,
            target_name=target_name,
            data_volume_gb=data_volume_gb,
            power_delta_wh=power_delta_wh,
            collection_id=collection_id,
            collection_type=collection_type,
            linked_collection_ids=linked,
            raw=row,
        )
        return self._task_factory(validated, plan)

    def adapt_plan(
        self,
        rows: Iterable[Mapping[str, object]],
        plan: PlanMetadata,
        *,
        now: datetime,
    ) -> AdaptReport:
        _require_aware(now)
        reports: list[RowReport] = []
        tasks: list[Task] = []
        for row in rows:
            ist_key = (
                sanitize_log_text(row.get("spacecraft_id"))[:MAX_TEXT_LENGTH],
                sanitize_log_text(row.get("activity_start"))[:MAX_TEXT_LENGTH],
            )
            try:
                task = self.to_task(row, plan, now=now)
            except IstRowError as error:
                reports.append(RowReport("", "", ist_key, "", "rejected", error.code))
                continue
            if task is None:
                reports.append(RowReport("", "", ist_key, "", "skipped", "skipped_not_a_command"))
                continue
            reports.append(RowReport(task.command_id, task.digest(), ist_key, task.kind, "built", "ok"))
            tasks.append(task)
        return AdaptReport(simulation_id=plan.simulation_id, rows=tuple(reports), tasks=tuple(tasks))
