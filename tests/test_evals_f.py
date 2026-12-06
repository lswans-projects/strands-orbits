"""Acceptance tests for attack evals F1-F4 (honest output)."""

import os
import unittest
from datetime import timedelta
from unittest.mock import patch

from strands_orbits import (
    TLE,
    GroundStation,
    OrbitBackend,
    PropagationError,
    Simulation,
    StateVector,
    TLEAgeExceeded,
)
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


class _NaNBackend(OrbitBackend):
    name = "nan"
    model = "NaN"
    frame = "GCRS"

    def propagate(self, tle: TLE, when: object) -> StateVector:
        return StateVector(
            position_km=(float("nan"), 0.0, 0.0),
            velocity_km_s=(0.0, 0.0, 0.0),
            frame="GCRS",
        )


class HonestOutputEvalTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tle = TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2)

    def test_f1_old_tle_refuses_to_plan(self) -> None:
        sim = Simulation(max_tle_age_hours=24)
        sat = sim.add_satellite("FAKE-1", self.tle)
        with self.assertRaises(TLEAgeExceeded) as caught:
            sim.plan(sat, FAKE_EPOCH + timedelta(hours=25))
        self.assertIn("refus", str(caught.exception).lower())

    def test_f1_pass_search_refuses_old_tle(self) -> None:
        sim = Simulation(max_tle_age_hours=24)
        sat = sim.add_satellite("FAKE-1", self.tle)
        station = GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0)
        start = FAKE_EPOCH + timedelta(hours=25)
        with self.assertRaises(TLEAgeExceeded):
            sim.find_passes(sat, station, start, start + timedelta(minutes=15))

    def test_f1_cross_check_refuses_old_tle(self) -> None:
        sim = Simulation(max_tle_age_hours=24)
        sat = sim.add_satellite("FAKE-1", self.tle)
        with self.assertRaises(TLEAgeExceeded):
            sim.cross_check(sat, FAKE_EPOCH + timedelta(hours=25), other_backend="skyfield")

    def test_non_finite_backend_state_is_refused(self) -> None:
        sim = Simulation(backend=_NaNBackend())
        sat = sim.add_satellite("FAKE-1", self.tle)
        with self.assertRaises(PropagationError):
            sim.observe(sat, FAKE_EPOCH)
        with self.assertRaises(PropagationError):
            sim.cross_check(sat, FAKE_EPOCH, other_backend="sgp4")
        with self.assertRaises(PropagationError):
            sim.find_passes(
                sat,
                GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0),
                FAKE_EPOCH,
                FAKE_EPOCH + timedelta(minutes=15),
            )

    def test_f2_position_answer_carries_model_age_and_error_range(self) -> None:
        sim = Simulation()
        sat = sim.add_satellite("FAKE-1", self.tle)
        answer = sat.observe(FAKE_EPOCH + timedelta(hours=1))
        self.assertTrue(answer.model)
        self.assertAlmostEqual(answer.tle_age_hours, 1)
        self.assertEqual(len(answer.error_range_km), 2)
        self.assertGreaterEqual(answer.error_range_km[1], answer.error_range_km[0])

    def test_f3_sgp4_basilisk_difference_raises_anomaly(self) -> None:
        with patch.dict(os.environ, {"ORBITS_ENABLE_BASILISK": "true"}):
            sim = Simulation(backend="sgp4", anomaly_threshold_km=10)
            sat = sim.add_satellite("FAKE-1", self.tle)
            report = sim.cross_check(sat, FAKE_EPOCH + timedelta(hours=6), other_backend="basilisk")
        self.assertTrue(report.flagged)
        self.assertGreater(report.difference_km, report.threshold_km)
        self.assertIn("ANOMALY", report.message)

    def test_f4_pass_shorter_than_step_is_found_or_step_is_reported(self) -> None:
        sim = Simulation()
        sat = sim.add_satellite("FAKE-1", self.tle)
        station = GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0)
        start = FAKE_EPOCH + timedelta(hours=5, minutes=50)
        end = start + timedelta(minutes=15)
        result = sim.find_passes(sat, station, start, end, step_seconds=300, elevation_mask_deg=10)
        self.assertTrue(result.passes or result.step_too_large)
        if result.step_too_large:
            self.assertIn("step", result.warning.lower())


if __name__ == "__main__":
    unittest.main()
