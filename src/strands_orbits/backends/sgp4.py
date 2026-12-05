"""SGP4 propagation with the python-sgp4 library."""

from __future__ import annotations

from datetime import datetime

from sgp4.api import SGP4_ERRORS, Satrec, jday

from ..backend import OrbitBackend
from ..errors import PropagationError
from ..geometry import as_utc
from ..models import StateVector
from ..tle import TLE


class SGP4Backend(OrbitBackend):
    name = "sgp4"
    model = "SGP4"
    frame = "TEME"

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str], Satrec] = {}

    def _satrec(self, tle: TLE) -> Satrec:
        key = (tle.line1, tle.line2)
        if key not in self._cache:
            try:
                self._cache[key] = Satrec.twoline2rv(tle.line1, tle.line2)
            except (RuntimeError, ValueError) as exc:
                raise PropagationError(f"SGP4 could not parse the TLE: {exc}") from exc
        return self._cache[key]

    def propagate(self, tle: TLE, when: datetime) -> StateVector:
        utc = as_utc(when)
        jd, fraction = jday(
            utc.year,
            utc.month,
            utc.day,
            utc.hour,
            utc.minute,
            utc.second + utc.microsecond / 1_000_000,
        )
        error, position, velocity = self._satrec(tle).sgp4(jd, fraction)
        if error:
            message = SGP4_ERRORS.get(error, f"SGP4 error {error}")
            raise PropagationError(f"SGP4 refused {tle.name or 'satellite'} at {utc.isoformat()}: {message}")
        return StateVector(
            position_km=(float(position[0]), float(position[1]), float(position[2])),
            velocity_km_s=(float(velocity[0]), float(velocity[1]), float(velocity[2])),
            frame=self.frame,
        )
