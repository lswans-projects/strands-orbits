"""Render-frame data for a 2D map and orbit canvas, built from Simulation.observe."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..geometry import as_utc, state_in_frame
from ..models import GroundStation, PositionEstimate, StateVector, Vec3
from ..simulation import Satellite, Simulation
from .geodetic import GeodeticPoint, ecef_to_geodetic

MAX_FRAMES = 5000


@dataclass(frozen=True)
class RenderFrame:
    satellite: str
    time: datetime
    model: str
    frame: str
    position_km: Vec3
    sub_satellite_point: GeodeticPoint
    tle_age_hours: float
    error_range_km: tuple[float, float]
    error_basis: str

    @classmethod
    def from_estimate(cls, estimate: PositionEstimate) -> RenderFrame:
        state = StateVector(estimate.position_km, estimate.velocity_km_s, estimate.frame)
        itrs = state_in_frame(state, "ITRS", estimate.time)
        return cls(
            satellite=estimate.satellite,
            time=estimate.time,
            model=estimate.model,
            frame=estimate.frame,
            position_km=estimate.position_km,
            sub_satellite_point=ecef_to_geodetic(itrs.position_km),
            tle_age_hours=estimate.tle_age_hours,
            error_range_km=estimate.error_range_km,
            error_basis=estimate.error_basis,
        )

    def as_dict(self) -> dict[str, Any]:
        point = self.sub_satellite_point
        return {
            "satellite": self.satellite,
            "time": self.time.isoformat(),
            "model": self.model,
            "frame": self.frame,
            "position_km": list(self.position_km),
            "sub_satellite_point": {
                "latitude_deg": point.latitude_deg,
                "longitude_deg": point.longitude_deg,
                "altitude_km": point.altitude_km,
            },
            "tle_age_hours": self.tle_age_hours,
            "error_range_km": list(self.error_range_km),
            "error_basis": self.error_basis,
        }


@dataclass(frozen=True)
class PassMarker:
    ground_station: str
    start: datetime
    end: datetime
    max_elevation_deg: float
    model: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "ground_station": self.ground_station,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "max_elevation_deg": self.max_elevation_deg,
            "model": self.model,
        }


@dataclass(frozen=True)
class FrameSet:
    satellite: str
    model: str
    frames: tuple[RenderFrame, ...]
    passes: tuple[PassMarker, ...]
    pass_warning: str = ""

    @property
    def ground_track(self) -> list[tuple[float, float]]:
        return [(f.sub_satellite_point.latitude_deg, f.sub_satellite_point.longitude_deg) for f in self.frames]

    def as_dict(self) -> dict[str, Any]:
        return {
            "satellite": self.satellite,
            "model": self.model,
            "frames": [frame.as_dict() for frame in self.frames],
            "ground_track": [list(point) for point in self.ground_track],
            "passes": [marker.as_dict() for marker in self.passes],
            "pass_warning": self.pass_warning,
        }

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), allow_nan=False)


def build_frames(
    sim: Simulation,
    satellite: str | Satellite,
    start: datetime,
    end: datetime,
    *,
    step_seconds: float = 60.0,
    station: GroundStation | None = None,
    elevation_mask_deg: float = 10.0,
    max_frames: int = MAX_FRAMES,
) -> FrameSet:
    """Sample `sim.observe` from start to end; stale TLEs raise TLEAgeExceeded as observe does."""

    start_utc = as_utc(start)
    end_utc = as_utc(end)
    if end_utc < start_utc:
        raise ValueError("end must not be before start")
    if not math.isfinite(step_seconds) or step_seconds <= 0:
        raise ValueError("step_seconds must be finite and greater than zero")
    if not 1 <= max_frames <= MAX_FRAMES:
        raise ValueError(f"max_frames must be between 1 and {MAX_FRAMES}")
    count = math.floor((end_utc - start_utc).total_seconds() / step_seconds) + 1
    if count > max_frames:
        raise ValueError(f"{count} frames requested; the limit is {max_frames}")
    frames = tuple(
        RenderFrame.from_estimate(sim.observe(satellite, start_utc + timedelta(seconds=i * step_seconds)))
        for i in range(count)
    )
    passes: tuple[PassMarker, ...] = ()
    warning = ""
    if station is not None:
        result = sim.find_passes(satellite, station, start_utc, end_utc, elevation_mask_deg=elevation_mask_deg)
        passes = tuple(
            PassMarker(p.ground_station, p.start, p.end, p.max_elevation_deg, p.model) for p in result.passes
        )
        warning = result.warning
    return FrameSet(
        satellite=frames[0].satellite, model=frames[0].model, frames=frames, passes=passes, pass_warning=warning
    )
