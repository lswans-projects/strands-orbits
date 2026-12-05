"""Basilisk point-mass demo backend. Optional and never a flight model."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..backend import OrbitBackend
from ..errors import BackendUnavailable, PropagationError
from ..geometry import as_utc, state_in_frame
from ..models import StateVector
from ..tle import TLE
from .sgp4 import SGP4Backend


class BasiliskBackend(OrbitBackend):
    """Propagate a TLE-seeded spacecraft with Basilisk point-mass gravity.

    The TLE supplies the initial state at its epoch. Basilisk then integrates a
    simple Earth point-mass model, so differences from SGP4 are expected. This
    is useful for anomaly checks, not for flight planning.
    """

    name = "basilisk"
    model = "Basilisk (point-mass Earth demo)"
    frame = "GCRS"

    def __init__(self) -> None:
        try:
            from Basilisk.simulation import spacecraft
            from Basilisk.utilities import SimulationBaseClass, macros, simIncludeGravBody
        except ImportError as exc:
            raise BackendUnavailable("Basilisk is not installed; install the 'basilisk' extra") from exc
        self._spacecraft_module: Any = spacecraft
        self._simulation_base: Any = SimulationBaseClass
        self._macros: Any = macros
        self._gravity_module: Any = simIncludeGravBody
        self._sgp4 = SGP4Backend()

    def _initial_state(self, tle: TLE) -> StateVector:
        teme = self._sgp4.propagate(tle, tle.epoch)
        return state_in_frame(teme, "GCRS", tle.epoch)

    def propagate(self, tle: TLE, when: datetime) -> StateVector:
        utc = as_utc(when)
        delta_seconds = (utc - tle.epoch).total_seconds()
        initial = self._initial_state(tle)
        if abs(delta_seconds) < 1e-9:
            return initial
        backward = delta_seconds < 0
        duration_seconds = abs(delta_seconds)
        step_seconds = min(10.0, max(duration_seconds, 0.001))
        initial_velocity = tuple(-value for value in initial.velocity_km_s) if backward else initial.velocity_km_s
        try:
            sim = self._simulation_base.SimBaseClass()
            process = sim.CreateNewProcess("orbits")
            process.addTask(sim.CreateNewTask("dynamics", self._macros.sec2nano(step_seconds)))
            spacecraft = self._spacecraft_module.Spacecraft()
            spacecraft.ModelTag = "fakeSatellite"
            sim.AddModelToTask("dynamics", spacecraft)
            gravity = self._gravity_module.gravBodyFactory()
            earth = gravity.createEarth()
            earth.isCentralBody = True
            gravity.addBodiesTo(spacecraft)
            spacecraft.hub.r_CN_NInit = [value * 1000.0 for value in initial.position_km]
            spacecraft.hub.v_CN_NInit = [value * 1000.0 for value in initial_velocity]
            sim.InitializeSimulation()
            sim.ConfigureStopTime(self._macros.sec2nano(duration_seconds))
            sim.ExecuteSimulation()
            message = spacecraft.scStateOutMsg.read()
            position = [float(value) / 1000.0 for value in message.r_BN_N]
            velocity = [float(value) / 1000.0 for value in message.v_BN_N]
            if backward:
                velocity = [-value for value in velocity]
        except Exception as exc:
            raise PropagationError(f"Basilisk could not propagate {tle.name or 'satellite'}: {exc}") from exc
        return StateVector(
            position_km=(position[0], position[1], position[2]),
            velocity_km_s=(velocity[0], velocity[1], velocity[2]),
            frame=self.frame,
        )
