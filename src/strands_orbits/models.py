"""Small, explicit data types returned to agents."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class StateVector:
    position_km: Vec3
    velocity_km_s: Vec3
    frame: str


@dataclass(frozen=True)
class AnomalyFlag:
    flagged: bool
    difference_km: float
    threshold_km: float
    model_a: str
    model_b: str
    message: str

    @property
    def anomaly(self) -> bool:
        return self.flagged


@dataclass(frozen=True)
class PositionEstimate:
    satellite: str
    model: str
    frame: str
    time: datetime
    position_km: Vec3
    velocity_km_s: Vec3
    tle_epoch: datetime
    tle_age_hours: float
    error_range_km: tuple[float, float]
    error_basis: str
    anomaly: AnomalyFlag | None = None

    @property
    def model_name(self) -> str:
        return self.model

    @property
    def position_m(self) -> Vec3:
        return (self.position_km[0] * 1000.0, self.position_km[1] * 1000.0, self.position_km[2] * 1000.0)

    def as_dict(self) -> dict[str, Any]:
        return {
            "satellite": self.satellite,
            "model": self.model,
            "frame": self.frame,
            "time": self.time.isoformat(),
            "position_km": self.position_km,
            "velocity_km_s": self.velocity_km_s,
            "tle_epoch": self.tle_epoch.isoformat(),
            "tle_age_hours": self.tle_age_hours,
            "error_range_km": self.error_range_km,
            "error_basis": self.error_basis,
            "anomaly": self.anomaly.message if self.anomaly else None,
        }

    def describe(self) -> str:
        anomaly = f" {self.anomaly.message}" if self.anomaly else ""
        return (
            f"{self.satellite}: {self.model} estimate in {self.frame} at {self.time.isoformat()}; "
            f"TLE age {self.tle_age_hours:.2f} hours; "
            f"error range {self.error_range_km[0]:.2f}-{self.error_range_km[1]:.2f} km "
            f"({self.error_basis}).{anomaly}"
        )


@dataclass(frozen=True)
class GroundStation:
    name: str
    latitude_deg: float
    longitude_deg: float
    elevation_m: float = 0.0

    def __post_init__(self) -> None:
        if not -90.0 <= self.latitude_deg <= 90.0:
            raise ValueError("ground-station latitude must be between -90 and 90 degrees")
        if not -180.0 <= self.longitude_deg <= 180.0:
            raise ValueError("ground-station longitude must be between -180 and 180 degrees")
        if not math.isfinite(self.elevation_m):
            raise ValueError("ground-station elevation must be finite")


@dataclass(frozen=True)
class PassWindow:
    satellite: str
    ground_station: str
    start: datetime
    end: datetime
    max_elevation_deg: float
    model: str
    step_seconds: float


@dataclass(frozen=True)
class PassSearchResult:
    satellite: str
    ground_station: str
    passes: tuple[PassWindow, ...]
    requested_step_seconds: float
    effective_step_seconds: float
    step_too_large: bool
    model: str

    @property
    def warning(self) -> str:
        if not self.step_too_large:
            return ""
        return (
            f"requested step {self.requested_step_seconds:g}s is too large for this orbit; "
            f"used {self.effective_step_seconds:.2f}s and midpoint checks so a short pass is not missed"
        )

    def __iter__(self) -> Iterator[PassWindow]:
        return iter(self.passes)

    def __len__(self) -> int:
        return len(self.passes)

    def __bool__(self) -> bool:
        return bool(self.passes)


@dataclass(frozen=True)
class Observation:
    satellite: str
    time: datetime
    position: PositionEstimate

    @property
    def position_km(self) -> Vec3:
        return self.position.position_km

    @property
    def frame(self) -> str:
        return self.position.frame

    @property
    def model(self) -> str:
        return self.position.model


@dataclass
class Action:
    kind: str
    parameters: Mapping[str, Any] = field(default_factory=dict)
    command_id: str | None = None
    simulated: bool = True
    sent: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "parameters": dict(self.parameters),
            "command_id": self.command_id,
            "simulated": self.simulated,
            "sent": self.sent,
        }


@dataclass(frozen=True)
class RunResult:
    satellite: str
    observations: tuple[Observation, ...]
    actions: tuple[Action, ...]

    @property
    def final_observation(self) -> Observation | None:
        return self.observations[-1] if self.observations else None
