"""Attitude frames for the visual. Demo attitude model, not a flight model."""

from __future__ import annotations

import importlib.util
import math
import sys
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

from strands_orbits import TLE, OrbitsConfig, StateVector
from strands_orbits.backends.sgp4 import SGP4Backend
from strands_orbits.viz import attitude
from tests.helpers import FAKE_TLE_LINE1, FAKE_TLE_LINE2

HAS_BASILISK = importlib.util.find_spec("Basilisk") is not None
SETTLE_SECONDS = 600.0


def _samples(span_seconds: int = 5400, step: int = 60) -> list[tuple[float, StateVector]]:
    tle = TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2)
    backend = SGP4Backend()
    return [
        (float(t), backend.propagate(tle, tle.epoch + timedelta(seconds=t))) for t in range(0, span_seconds + 1, step)
    ]


def _quaternion_to_dcm(q: tuple[float, float, float, float]) -> tuple[tuple[float, float, float], ...]:
    q0, q1, q2, q3 = q
    return (
        (q0 * q0 + q1 * q1 - q2 * q2 - q3 * q3, 2 * (q1 * q2 + q0 * q3), 2 * (q1 * q3 - q0 * q2)),
        (2 * (q1 * q2 - q0 * q3), q0 * q0 - q1 * q1 + q2 * q2 - q3 * q3, 2 * (q2 * q3 + q0 * q1)),
        (2 * (q1 * q3 + q0 * q2), 2 * (q2 * q3 - q0 * q1), q0 * q0 - q1 * q1 - q2 * q2 + q3 * q3),
    )


def _norm(q: tuple[float, ...]) -> float:
    return math.sqrt(sum(c * c for c in q))


class KinematicAttitudeTest(unittest.TestCase):
    def test_quaternions_are_unit_within_1e_9(self) -> None:
        for frame in attitude.kinematic_nadir_frames(_samples()):
            self.assertAlmostEqual(_norm(frame.quaternion_bn), 1.0, delta=1e-9)
        for sigma in ((0.0, 0.0, 0.0), (0.1, 0.2, -0.3), (1.0, 0.0, 0.0), (0.4, -0.5, 0.6)):
            self.assertAlmostEqual(_norm(attitude._mrp_to_quaternion(sigma)), 1.0, delta=1e-9)

    def test_boresight_points_nadir_and_z_is_orbit_normal(self) -> None:
        for (_, state), frame in zip(_samples(), attitude.kinematic_nadir_frames(_samples()), strict=True):
            self.assertLess(attitude._pointing_error_deg(frame.quaternion_bn, state.position_km), 1e-6)
            r, v = state.position_km, state.velocity_km_s
            h = (r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0])
            z_axis = _quaternion_to_dcm(frame.quaternion_bn)[2]
            self.assertAlmostEqual(sum(a * b for a, b in zip(z_axis, h, strict=True)) / _norm(h), 1.0, delta=1e-9)

    def test_dcm_round_trip_covers_every_shepperd_branch(self) -> None:
        half = math.sqrt(0.5)
        for q in ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0),
                  (half, 0.0, half, 0.0), (0.1, -0.7, 0.5, 0.5)):  # fmt: skip
            expected = attitude._canonical(q)
            got = attitude._dcm_to_quaternion(_quaternion_to_dcm(expected))
            self.assertAlmostEqual(abs(sum(a * b for a, b in zip(got, expected, strict=True))), 1.0, delta=1e-12)
            self.assertGreaterEqual(got[0], 0.0)

    def test_fallback_is_labelled(self) -> None:
        frames = attitude.nadir_attitude_frames(_samples(600), config=OrbitsConfig(enable_basilisk=False))
        self.assertTrue(all(f.model == "kinematic (not Basilisk)" for f in frames))
        self.assertTrue(all(f.note == "demo attitude model, not a flight model" for f in frames))
        self.assertTrue(all(f.pointing_error_deg is None for f in frames))
        self.assertIn("demo attitude model, not a flight model", attitude.__doc__ or "")
        self.assertIn("not a flight model", attitude.AttitudeFrame.__doc__ or "")

    def test_enabled_but_missing_basilisk_falls_back(self) -> None:
        with patch.dict(sys.modules, {"Basilisk.architecture": None}):
            with self.assertRaises(attitude.BackendUnavailable):
                attitude.basilisk_nadir_frames(_samples(600))
            frames = attitude.nadir_attitude_frames(_samples(600), config=OrbitsConfig(enable_basilisk=True))
        self.assertEqual({f.model for f in frames}, {attitude.KINEMATIC_MODEL})

    def test_rejects_bad_samples(self) -> None:
        state = _samples(0)[0][1]
        other = StateVector(state.position_km, state.velocity_km_s, "GCRS")
        rotating = StateVector(state.position_km, state.velocity_km_s, "ITRS")
        bad_inputs = [
            [],
            [(1.0, state)],
            [(0.0, state), (0.0, state)],
            [(0.0, state), (math.nan, state)],
            [(0.0, state), (attitude.MAX_SPAN_SECONDS + 1, state)],
            [(0.0, state), (1.0, other)],
            [(0.0, rotating)],
        ]
        for bad in bad_inputs:
            with self.assertRaises(ValueError):
                attitude.kinematic_nadir_frames(bad)

    def test_rejects_span_beyond_basilisk_cap(self) -> None:
        with self.assertRaises(ValueError):
            attitude.basilisk_nadir_frames(_samples(int(attitude.BASILISK_MAX_SPAN_SECONDS) + 600, 600))


@unittest.skipUnless(HAS_BASILISK, "bsk (Basilisk) is not installed")
class BasiliskAttitudeTest(unittest.TestCase):
    def test_nadir_pointing_settles_below_one_degree(self) -> None:
        samples = _samples()
        started = time.monotonic()
        frames = attitude.nadir_attitude_frames(samples, config=OrbitsConfig(enable_basilisk=True))
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertEqual({f.model for f in frames}, {attitude.BASILISK_MODEL})
        self.assertGreater(frames[0].pointing_error_deg or 0.0, 1.0)  # starts off-nadir, so control did the work
        settled = [f for f in frames if f.t_seconds >= SETTLE_SECONDS]
        self.assertTrue(settled)
        for frame in frames:
            self.assertAlmostEqual(_norm(frame.quaternion_bn), 1.0, delta=1e-9)
            self.assertEqual(frame.note, attitude.DEMO_NOTE)
        positions = dict((t, state.position_km) for t, state in samples)
        for frame in settled:
            self.assertIsNotNone(frame.pointing_error_deg)
            self.assertLess(frame.pointing_error_deg or 0.0, 1.0)
            self.assertLess(attitude._pointing_error_deg(frame.quaternion_bn, positions[frame.t_seconds]), 1.0)


if __name__ == "__main__":
    unittest.main()
