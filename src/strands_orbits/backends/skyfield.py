"""Skyfield propagation and ground math."""

from __future__ import annotations

from datetime import datetime

from skyfield.api import EarthSatellite

from ..backend import OrbitBackend
from ..errors import PropagationError
from ..geometry import as_utc, timescale
from ..models import StateVector
from ..tle import TLE


class SkyfieldBackend(OrbitBackend):
    name = "skyfield"
    model = "Skyfield/SGP4"
    frame = "GCRS"

    def __init__(self) -> None:
        self._timescale = timescale()
        self._cache: dict[tuple[str, str, str], EarthSatellite] = {}

    def _satellite(self, tle: TLE) -> EarthSatellite:
        key = (tle.name, tle.line1, tle.line2)
        if key not in self._cache:
            self._cache[key] = EarthSatellite(tle.line1, tle.line2, tle.name, self._timescale)
        return self._cache[key]

    def propagate(self, tle: TLE, when: datetime) -> StateVector:
        utc = as_utc(when)
        try:
            state = self._satellite(tle).at(self._timescale.from_datetime(utc))
            position = state.position.km
            velocity = state.velocity.km_per_s
        except (RuntimeError, ValueError) as exc:
            raise PropagationError(f"Skyfield could not propagate {tle.name or 'satellite'}: {exc}") from exc
        return StateVector(
            position_km=(float(position[0]), float(position[1]), float(position[2])),
            velocity_km_s=(float(velocity[0]), float(velocity[1]), float(velocity[2])),
            frame=self.frame,
        )
