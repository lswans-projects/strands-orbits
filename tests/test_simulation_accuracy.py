"""Independent numerical checks for simulator math.

These checks validate internal physics and frame math. They do not make the
same-input TLE models independent truth or a flight reference.
"""

from __future__ import annotations

import math
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from skyfield.api import wgs84

from strands_orbits import (
    SPEED_OF_LIGHT_KM_S,
    TLE,
    BasiliskBackend,
    CommunicationModel,
    GroundStation,
    Simulation,
    StateVector,
)
from strands_orbits.geometry import elevation_deg, state_in_frame, timescale
from strands_orbits.passes import find_passes
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2

_EARTH_MU_KM3_S2 = 398600.4418


def _fake_tle() -> TLE:
    return TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2)


def _invariants(
    position_km: tuple[float, float, float],
    velocity_km_s: tuple[float, float, float],
) -> tuple[float, float]:
    radius = math.sqrt(sum(value * value for value in position_km))
    speed_squared = sum(value * value for value in velocity_km_s)
    energy = speed_squared / 2.0 - _EARTH_MU_KM3_S2 / radius
    angular_momentum = (
        position_km[1] * velocity_km_s[2] - position_km[2] * velocity_km_s[1],
        position_km[2] * velocity_km_s[0] - position_km[0] * velocity_km_s[2],
        position_km[0] * velocity_km_s[1] - position_km[1] * velocity_km_s[0],
    )
    return energy, math.sqrt(sum(value * value for value in angular_momentum))


class SimulatorAccuracyTest(unittest.TestCase):
    def test_sgp4_and_skyfield_match_in_gcrs_and_itrs(self) -> None:
        sgp4 = Simulation(backend="sgp4")
        skyfield = Simulation(backend="skyfield")
        sgp4.add_satellite("FAKE-1", _fake_tle())
        skyfield.add_satellite("FAKE-1", _fake_tle())

        for minutes in (-120, -10, 0, 10, 120, 720):
            when = FAKE_EPOCH + timedelta(minutes=minutes)
            with self.subTest(minutes=minutes):
                first = sgp4.observe("FAKE-1", when)
                second = skyfield.observe("FAKE-1", when)
                first_gcrs = state_in_frame(first, "GCRS", when)
                for frame in ("GCRS", "ITRS"):
                    left = state_in_frame(first, frame, when)
                    right = state_in_frame(second, frame, when)
                    for a, b in zip(left.position_km, right.position_km, strict=True):
                        self.assertAlmostEqual(a, b, places=6)
                    for a, b in zip(left.velocity_km_s, right.velocity_km_s, strict=True):
                        self.assertAlmostEqual(a, b, places=6)
                self.assertAlmostEqual(first_gcrs.position_km[0], second.position_km[0], places=6)

    def test_basilisk_point_mass_conserves_energy_and_angular_momentum(self) -> None:
        sim = Simulation(backend=BasiliskBackend(), start_time=FAKE_EPOCH)
        sat = sim.add_satellite("FAKE-1", _fake_tle())
        initial = sim.backend.propagate(sat.tle, FAKE_EPOCH)
        initial_energy, initial_momentum = _invariants(initial.position_km, initial.velocity_km_s)

        for minutes in (-60, -10, 10, 60, 120):
            with self.subTest(minutes=minutes):
                state = sim.backend.propagate(sat.tle, FAKE_EPOCH + timedelta(minutes=minutes))
                energy, momentum = _invariants(state.position_km, state.velocity_km_s)
                self.assertAlmostEqual(energy, initial_energy, places=6)
                self.assertAlmostEqual(momentum, initial_momentum, places=3)

    def test_pass_peak_and_crossings_match_dense_scan(self) -> None:
        sim = Simulation(backend="sgp4")
        sat = sim.add_satellite("FAKE-1", _fake_tle())
        station = GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0)
        start = FAKE_EPOCH + timedelta(hours=5, minutes=50)
        end = start + timedelta(minutes=15)
        result = sim.find_passes(sat, station, start, end, step_seconds=300, elevation_mask_deg=10)
        self.assertEqual(len(result.passes), 1)
        found = result.passes[0]

        peak = -90.0
        crossings: list[tuple[object, object]] = []
        previous_time = start
        previous_elevation = elevation_deg(sim.backend.propagate(sat.tle, start), station, start)
        for second in range(1, 901):
            when = start + timedelta(seconds=second)
            elevation = elevation_deg(sim.backend.propagate(sat.tle, when), station, when)
            peak = max(peak, elevation)
            if (previous_elevation >= 10.0) != (elevation >= 10.0):
                crossings.append((previous_time, when))
            previous_time, previous_elevation = when, elevation

        self.assertLess(abs(found.max_elevation_deg - peak), 0.1)
        self.assertEqual(len(crossings), 2)
        self.assertLess(abs((found.start - crossings[0][0]).total_seconds()), 2.0)
        self.assertLess(abs((found.end - crossings[1][1]).total_seconds()), 2.0)

    def test_midpoint_only_pass_is_closed(self) -> None:
        class DummyBackend:
            model = "Dummy"

            def propagate(self, tle: TLE, when: datetime) -> StateVector:
                return StateVector(
                    position_km=(0.0, 0.0, 0.0),
                    velocity_km_s=(0.0, 0.0, 0.0),
                    frame="GCRS",
                )

        start = FAKE_EPOCH
        station = GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0)

        def elevation(_state: object, _station: object, when: datetime) -> float:
            offset = abs((when - start).total_seconds() - 10.0)
            return max(0.0, 20.0 - 10.0 * offset)

        with patch("strands_orbits.passes.elevation_deg", new=elevation):
            result = find_passes(
                DummyBackend(),  # type: ignore[arg-type]
                _fake_tle(),
                satellite="FAKE-1",
                station=station,
                start=start,
                end=start + timedelta(seconds=100),
                step_seconds=100,
                elevation_mask_deg=10,
            )

        self.assertEqual(len(result.passes), 1)
        found = result.passes[0]
        self.assertLess(abs((found.start - (start + timedelta(seconds=9))).total_seconds()), 0.5)
        self.assertLess(abs((found.end - (start + timedelta(seconds=11))).total_seconds()), 0.5)

    def test_geometric_light_time_matches_skyfield_range(self) -> None:
        station = GroundStation("FAKE-GS", latitude_deg=0.0, longitude_deg=0.0)
        communication = CommunicationModel(use_geometry=True, ground_station=station)
        sim = Simulation(start_time=FAKE_EPOCH, communication=communication)
        sim.add_satellite("FAKE-1", _fake_tle())

        when = FAKE_EPOCH
        estimate = sim.observe("FAKE-1", when)
        gcrs = state_in_frame(estimate, "GCRS", when)
        instant = timescale().from_datetime(when)
        observer = wgs84.latlon(
            station.latitude_deg,
            station.longitude_deg,
            elevation_m=station.elevation_m,
        ).at(instant)
        distance = math.sqrt(
            sum((float(a) - float(b)) ** 2 for a, b in zip(gcrs.position_km, observer.position.km, strict=True))
        )
        expected = distance / SPEED_OF_LIGHT_KM_S

        self.assertAlmostEqual(communication.light_time(sim, "FAKE-1", when), expected, places=9)


if __name__ == "__main__":
    unittest.main()
