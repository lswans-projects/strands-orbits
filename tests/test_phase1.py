import os
import unittest
from datetime import timedelta
from unittest.mock import patch

from strands_orbits import (
    TLE,
    Action,
    BasiliskBackend,
    GroundStation,
    Observation,
    OrbitBackend,
    Policy,
    Satellite,
    Simulation,
    StateVector,
    TLEAgeExceeded,
)
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


def fake_tle() -> TLE:
    return TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2)


class Phase1Test(unittest.TestCase):
    def test_tle_reads_epoch_and_mean_motion(self) -> None:
        tle = fake_tle()
        self.assertEqual(tle.epoch, FAKE_EPOCH)
        self.assertAlmostEqual(tle.mean_motion_rev_per_day, 15.5)
        self.assertAlmostEqual(tle.period_seconds, 86400 / 15.5)

    def test_bad_tle_checksum_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "checksum"):
            TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2[:-1] + "7")

    def test_sgp4_position_has_model_age_and_error_range(self) -> None:
        sim = Simulation(backend="sgp4")
        sat = sim.add_satellite("FAKE-1", fake_tle())
        answer = sat.observe(FAKE_EPOCH + timedelta(hours=2))

        self.assertEqual(answer.model, "SGP4")
        self.assertEqual(answer.frame, "TEME")
        self.assertAlmostEqual(answer.tle_age_hours, 2.0)
        self.assertEqual(len(answer.position_km), 3)
        self.assertEqual(len(answer.velocity_km_s), 3)
        self.assertLess(answer.error_range_km[0], answer.error_range_km[1])
        self.assertIn("SGP4", answer.describe())
        self.assertIn("TLE age", answer.describe())
        self.assertIn("error", answer.describe().lower())

    def test_skyfield_uses_ground_math_and_gcrs(self) -> None:
        sim = Simulation(backend="skyfield")
        sat = sim.add_satellite("FAKE-1", fake_tle())
        answer = sat.observe(FAKE_EPOCH + timedelta(hours=2))

        self.assertIn("Skyfield", answer.model)
        self.assertEqual(answer.frame, "GCRS")
        self.assertAlmostEqual(answer.tle_age_hours, 2.0)

    def test_stale_tle_refuses_position_and_plan(self) -> None:
        sim = Simulation(backend="sgp4", max_tle_age_hours=24)
        sat = sim.add_satellite("FAKE-1", fake_tle())
        stale = FAKE_EPOCH + timedelta(hours=25)

        with self.assertRaisesRegex(TLEAgeExceeded, "TLE age"):
            sat.observe(stale)
        with self.assertRaisesRegex(TLEAgeExceeded, "limit"):
            sim.plan(sat, stale)

    def test_config_flags_set_age_and_anomaly_limits(self) -> None:
        with patch.dict(os.environ, {"ORBITS_MAX_TLE_AGE_HOURS": "3", "ORBITS_ANOMALY_THRESHOLD_KM": "2.5"}):
            sim = Simulation()
            sat = sim.add_satellite("FAKE-1", fake_tle())
            self.assertEqual(sim.max_tle_age_hours, 3)
            self.assertEqual(sim.anomaly_threshold_km, 2.5)
            with self.assertRaises(TLEAgeExceeded):
                sat.observe(FAKE_EPOCH + timedelta(hours=4))

    def test_only_requested_satellites_are_propagated(self) -> None:
        class CountingBackend(OrbitBackend):
            name = "counting"
            model = "Counting"
            frame = "TEME"

            def __init__(self) -> None:
                self.calls: list[str] = []

            def propagate(self, tle: TLE, when) -> StateVector:
                self.calls.append(tle.name)
                return StateVector(position_km=(1, 2, 3), velocity_km_s=(0, 0, 0), frame=self.frame)

        backend = CountingBackend()
        sim = Simulation(backend=backend)
        sim.add_satellite("FAKE-1", fake_tle())
        sim.add_satellite("FAKE-2", TLE(name="FAKE-2", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))
        sim.observe("FAKE-1", FAKE_EPOCH)
        self.assertEqual(backend.calls, ["FAKE-SAT"])

    def test_policy_run_returns_simulated_actions_only(self) -> None:
        class HoldPolicy(Policy):
            def act(self, observation: Observation, *, instruction: str | None = None) -> Action:
                self.seen = observation
                return Action("hold", {"satellite": observation.satellite})

        sim = Simulation(start_time=FAKE_EPOCH)
        sat = sim.add_satellite("FAKE-1", fake_tle())
        policy = HoldPolicy()
        results = sim.run({sat: policy}, seconds=2, step_seconds=1)
        result = results["FAKE-1"]

        self.assertEqual(len(result.observations), 2)
        self.assertEqual(len(result.actions), 2)
        self.assertTrue(all(action.simulated for action in result.actions))
        self.assertTrue(all(not action.sent for action in result.actions))
        self.assertEqual(policy.seen.satellite, "FAKE-1")

    def test_satellite_attaches_to_explicit_simulation(self) -> None:
        sim = Simulation()
        sat = Satellite("FAKE-1", fake_tle(), sim=sim)
        self.assertIs(sat.sim, sim)
        self.assertIs(sim.satellites["FAKE-1"], sat)

    def test_basilisk_is_optional_and_uses_same_interface(self) -> None:
        with patch.dict(os.environ, {"ORBITS_ENABLE_BASILISK": "true"}):
            backend = BasiliskBackend()
            sim = Simulation(backend=backend)
            sat = sim.add_satellite("FAKE-1", fake_tle())
            answer = sat.observe(FAKE_EPOCH + timedelta(minutes=10))
            self.assertIn("Basilisk", answer.model)
            self.assertEqual(answer.frame, "GCRS")
            self.assertAlmostEqual(answer.tle_age_hours, 10 / 60)

            backward = sat.observe(FAKE_EPOCH - timedelta(minutes=10))
            self.assertAlmostEqual(backward.tle_age_hours, -10 / 60)
            self.assertEqual(len(backward.position_km), 3)


class PassSearchTest(unittest.TestCase):
    def test_coarse_step_reports_risk_but_finds_short_pass(self) -> None:
        sim = Simulation(backend="sgp4")
        sat = sim.add_satellite("FAKE-1", fake_tle())
        station = GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0)
        start = FAKE_EPOCH + timedelta(hours=5, minutes=50)
        end = start + timedelta(minutes=15)

        result = sim.find_passes(sat, station, start, end, step_seconds=300, elevation_mask_deg=10)

        self.assertTrue(result.step_too_large)
        self.assertIn("step", result.warning.lower())
        self.assertGreaterEqual(len(result.passes), 1)
        self.assertGreater(result.passes[0].max_elevation_deg, 10)

    def test_pass_search_refuses_excessive_sample_counts(self) -> None:
        sim = Simulation(backend="sgp4")
        sat = sim.add_satellite("FAKE-1", fake_tle())
        station = GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0)
        start = FAKE_EPOCH + timedelta(hours=5, minutes=50)

        with self.assertRaises(ValueError):
            sim.find_passes(
                sat,
                station,
                start,
                start + timedelta(hours=1),
                step_seconds=1.0,
                max_samples=10,
            )

    def test_elevation_mask_is_applied(self) -> None:
        sim = Simulation(backend="sgp4")
        sat = sim.add_satellite("FAKE-1", fake_tle())
        station = GroundStation("FAKE-GROUND", latitude_deg=0.0, longitude_deg=0.0)
        start = FAKE_EPOCH + timedelta(hours=5, minutes=50)
        end = start + timedelta(minutes=15)

        result = sim.find_passes(sat, station, start, end, step_seconds=30, elevation_mask_deg=89.9)

        self.assertEqual(result.passes, ())


if __name__ == "__main__":
    unittest.main()
