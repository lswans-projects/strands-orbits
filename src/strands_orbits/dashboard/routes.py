"""Read-only dashboard routes for the task plan and digital twins. Metadata only."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from ..tasking import SatelliteStatus, TaskResult


class RouteError(ValueError):
    """A dashboard request was refused."""


@dataclass(frozen=True)
class TaskRow:
    command_id: str
    task_kind: str
    satellite_id: str
    status: str
    version: int | None = None
    failure_code: str | None = None
    ist_key: tuple[str, str] | None = None
    simulation_id: str | None = None
    stale_plan: bool = False

    @classmethod
    def from_result(cls, result: TaskResult) -> TaskRow:
        code = getattr(result.failure_report, "code", None)
        return cls(
            command_id=result.command_id,
            task_kind=result.task_kind,
            satellite_id=result.satellite_id,
            status=result.status,
            version=result.version,
            failure_code=code if isinstance(code, str) and code else None,
            ist_key=result.ist_key,
            simulation_id=result.simulation_id,
            stale_plan=result.stale_plan,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "command_id": self.command_id,
            "task_kind": self.task_kind,
            "satellite_id": self.satellite_id,
            "status": self.status,
            "version": self.version,
            "failure_code": self.failure_code,
            "ist_key": list(self.ist_key) if self.ist_key else None,
            "simulation_id": self.simulation_id,
            "stale_plan": self.stale_plan,
        }


@dataclass(frozen=True)
class TwinRow:
    satellite_id: str
    version: int
    status: str
    uncertain: bool
    battery_percent: float | None
    storage_gb: float | None
    image_count: int | None
    mode: str | None
    last_confirmed_command_id: str | None

    @classmethod
    def from_status(cls, status: SatelliteStatus) -> TwinRow:
        known = status.known
        return cls(
            satellite_id=status.satellite_id,
            version=status.version,
            status="confirmed" if known else "unknown",
            uncertain=status.uncertain,
            battery_percent=status.battery_percent if known else None,
            storage_gb=status.storage_gb if known else None,
            image_count=status.image_count if known else None,
            mode=status.mode if known else None,
            last_confirmed_command_id=status.last_confirmed_command_id,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "satellite_id": self.satellite_id,
            "version": self.version,
            "status": self.status,
            "uncertain": self.uncertain,
            "battery_percent": self.battery_percent,
            "storage_gb": self.storage_gb,
            "image_count": self.image_count,
            "mode": self.mode,
            "last_confirmed_command_id": self.last_confirmed_command_id,
        }


class DashboardView:
    def __init__(
        self,
        *,
        plan_rows: Callable[[], Iterable[TaskResult]] = lambda: (),
        twin_rows: Callable[[], Iterable[SatelliteStatus]] = lambda: (),
    ) -> None:
        self._plan_rows = plan_rows
        self._twin_rows = twin_rows

    def plan(self) -> dict[str, object]:
        rows = [TaskRow.from_result(item) for item in self._plan_rows()]
        return {"rows": [row.as_dict() for row in rows]}

    def twins(self) -> dict[str, object]:
        return {"twins": [TwinRow.from_status(item).as_dict() for item in self._twin_rows()]}


def route_table(view: DashboardView) -> dict[tuple[str, str], Callable[[Any], tuple[int, Any]]]:
    """GET-only routes for ``DashboardServer(routes=...)``."""

    def plan(_: Any) -> tuple[int, Any]:
        return HTTPStatus.OK, view.plan()

    def twins(_: Any) -> tuple[int, Any]:
        return HTTPStatus.OK, view.twins()

    return {("GET", "/api/plan"): plan, ("GET", "/api/twins"): twins}
