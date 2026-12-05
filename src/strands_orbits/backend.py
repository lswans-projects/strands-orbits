"""The backend contract. One call propagates one requested satellite."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from .config import OrbitsConfig
from .errors import BackendUnavailable
from .models import StateVector
from .tle import TLE


class OrbitBackend(ABC):
    name = "base"
    model = "Base"
    frame = "GCRS"

    @abstractmethod
    def propagate(self, tle: TLE, when: datetime) -> StateVector:
        """Return one state at one time. Never propagate a whole catalog."""

    def close(self) -> None:
        """Release backend resources. Stateless backends have nothing to close."""

        return None


def load_backend(name: str, *, config: OrbitsConfig | None = None) -> OrbitBackend:
    settings = config or OrbitsConfig.from_env()
    if name == "sgp4":
        from .backends.sgp4 import SGP4Backend

        return SGP4Backend()
    if name == "skyfield":
        from .backends.skyfield import SkyfieldBackend

        return SkyfieldBackend()
    if name == "basilisk":
        if not settings.enable_basilisk:
            raise BackendUnavailable(
                "Basilisk is disabled; set ORBITS_ENABLE_BASILISK=true to enable this demo backend"
            )
        from .backends.basilisk import BasiliskBackend

        return BasiliskBackend()
    raise BackendUnavailable(f"unknown orbit backend {name!r}; choose from sgp4, skyfield, basilisk")
