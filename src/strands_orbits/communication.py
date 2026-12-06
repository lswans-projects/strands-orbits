"""Simulated light-time, processing delay, contact, and drops."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime

from .geometry import state_in_frame, timescale
from .models import GroundStation

SPEED_OF_LIGHT_KM_S = 299792.458


@dataclass(frozen=True)
class ContactWindow:
    """A simulated contact window. `verified` marks external confirmation."""

    satellite_id: str
    start: datetime
    end: datetime
    ground_station: str
    verified: bool = False

    def __post_init__(self) -> None:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("contact window times must be timezone-aware")
        if self.end <= self.start:
            raise ValueError("contact window end must be after start")
        if not self.ground_station:
            raise ValueError("contact window needs a ground station")

    def contains(self, when: datetime) -> bool:
        return self.start <= when <= self.end


@dataclass(frozen=True)
class TransmissionDecision:
    status: str
    deliver_at: datetime
    light_time_seconds: float
    processing_delay_seconds: float
    contact_verified: bool
    reason: str


@dataclass(frozen=True)
class DeliveryRecord:
    command_id: str
    status: str
    reason: str
    deliver_at: datetime
    light_time_seconds: float
    processing_delay_seconds: float
    contact_verified: bool


@dataclass(frozen=True)
class CommunicationModel:
    """Deterministic-by-seed communication model for the simulator."""

    light_time_delay_seconds: float = 0.0
    processing_delay_seconds: float = 0.0
    drop_probability: float = 0.0
    seed: int = 0
    contact_windows: tuple[ContactWindow, ...] = ()
    ground_station: GroundStation | None = None
    use_geometry: bool = False

    def __post_init__(self) -> None:
        for label, value in (
            ("light_time_delay_seconds", self.light_time_delay_seconds),
            ("processing_delay_seconds", self.processing_delay_seconds),
        ):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{label} must be finite and non-negative")
        if not math.isfinite(self.drop_probability) or not 0.0 <= self.drop_probability <= 1.0:
            raise ValueError("drop_probability must be between zero and one")
        if not isinstance(self.seed, int):
            raise ValueError("seed must be an integer")
        if self.use_geometry and self.ground_station is None:
            raise ValueError("geometric light time needs a ground station")

    def light_time(self, sim: object, satellite_id: str, when: datetime) -> float:
        if not self.use_geometry:
            return self.light_time_delay_seconds
        if self.ground_station is None:
            raise ValueError("geometric light time needs a ground station")
        from skyfield.api import wgs84

        estimate = sim.observe(satellite_id, when)  # type: ignore[attr-defined]
        gcrs = state_in_frame(estimate, "GCRS", when)
        t = timescale().from_datetime(when)
        observer = wgs84.latlon(
            self.ground_station.latitude_deg,
            self.ground_station.longitude_deg,
            elevation_m=self.ground_station.elevation_m,
        ).at(t)
        distance = math.sqrt(
            sum((float(a) - float(b)) ** 2 for a, b in zip(gcrs.position_km, observer.position.km, strict=True))
        )
        return distance / SPEED_OF_LIGHT_KM_S

    def delay_seconds(self, sim: object, satellite_id: str, when: datetime) -> float:
        return self.light_time(sim, satellite_id, when) + self.processing_delay_seconds

    def in_contact(self, satellite_id: str, when: datetime) -> tuple[bool, bool]:
        windows = [window for window in self.contact_windows if window.satellite_id == satellite_id]
        if not windows:
            return True, False
        for window in windows:
            if window.contains(when):
                return (window.verified, window.verified)
        return False, False

    def should_drop(self, rng: random.Random) -> bool:
        return rng.random() < self.drop_probability
