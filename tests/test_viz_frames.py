from __future__ import annotations

import importlib.util
import json
import math
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from skyfield.api import EarthSatellite, wgs84

from strands_orbits import GroundStation, Simulation, TLEAgeExceeded
from strands_orbits.demo import DEMO_TLE_LINE1, DEMO_TLE_LINE2
from strands_orbits.geometry import timescale
from strands_orbits.viz import MAX_FRAMES, build_frames, ecef_to_geodetic
from strands_orbits.viz.geodetic import WGS84_A_KM

EPOCH = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
STATION = GroundStation("FAKE-GS", 0.0, 0.0)
PASS_START = EPOCH + timedelta(hours=5, minutes=50)
PASS_END = PASS_START + timedelta(minutes=15)


def _sim(backend: str = "sgp4") -> tuple[Simulation, str]:
    sim = Simulation(backend=backend, start_time=EPOCH)
    sim.add_satellite("FAKE-SAT", DEMO_TLE_LINE1, DEMO_TLE_LINE2)
    return sim, "FAKE-SAT"


class GeodeticTests(unittest.TestCase):
    def test_equator_and_pole(self) -> None:
        point = ecef_to_geodetic((WGS84_A_KM + 500.0, 0.0, 0.0))
        self.assertAlmostEqual(point.latitude_deg, 0.0, places=9)
        self.assertAlmostEqual(point.longitude_deg, 0.0, places=9)
        self.assertAlmostEqual(point.altitude_km, 500.0, places=6)
        pole = ecef_to_geodetic((0.0, 0.0, 7000.0))
        self.assertAlmostEqual(pole.latitude_deg, 90.0, places=9)
        self.assertAlmostEqual(pole.altitude_km, 7000.0 - 6356.752314245, places=6)

    def test_antimeridian_longitude(self) -> None:
        point = ecef_to_geodetic((-7000.0, 1e-9, 0.0))
        self.assertAlmostEqual(abs(point.longitude_deg), 180.0, places=9)

    def test_rejects_non_finite_and_center(self) -> None:
        with self.assertRaises(ValueError):
            ecef_to_geodetic((math.nan, 0.0, 0.0))
        with self.assertRaises(ValueError):
            ecef_to_geodetic((0.0, 0.0, 0.0))


class FrameTests(unittest.TestCase):
    def test_sub_satellite_point_matches_skyfield(self) -> None:
        sim, name = _sim()
        when = EPOCH + timedelta(minutes=37)
        frame = build_frames(sim, name, when, when).frames[0]
        reference = wgs84.subpoint(EarthSatellite(DEMO_TLE_LINE1, DEMO_TLE_LINE2).at(timescale().from_datetime(when)))
        point = frame.sub_satellite_point
        self.assertLessEqual(abs(point.latitude_deg - reference.latitude.degrees), 0.01)
        self.assertLessEqual(abs(point.longitude_deg - reference.longitude.degrees), 0.01)
        self.assertLessEqual(abs(point.altitude_km - reference.elevation.km), 0.1)

    def test_frames_reuse_position_estimate_verbatim(self) -> None:
        sim, name = _sim()
        frames = build_frames(sim, name, EPOCH, EPOCH + timedelta(minutes=10), step_seconds=60.0).frames
        self.assertEqual(len(frames), 11)
        for frame in frames:
            estimate = sim.observe(name, frame.time)
            self.assertEqual(frame.model, estimate.model)
            self.assertEqual(frame.frame, estimate.frame)
            self.assertEqual(frame.position_km, estimate.position_km)
            self.assertEqual(frame.tle_age_hours, estimate.tle_age_hours)
            self.assertEqual(frame.error_range_km, estimate.error_range_km)
            self.assertEqual(frame.error_basis, estimate.error_basis)

    def test_json_round_trip_has_required_fields_and_no_nan(self) -> None:
        sim, name = _sim()
        frame_set = build_frames(sim, name, PASS_START, PASS_END, step_seconds=30.0, station=STATION)
        text = frame_set.to_json()
        data = json.loads(text, parse_constant=lambda token: self.fail(f"non-finite {token} in JSON"))
        self.assertEqual(data, json.loads(json.dumps(frame_set.as_dict())))
        self.assertEqual(data["model"], "SGP4")
        self.assertEqual(len(data["ground_track"]), len(data["frames"]))
        for frame in data["frames"]:
            self.assertIn("model", frame)
            self.assertIn("tle_age_hours", frame)
            self.assertIn("error_range_km", frame)
        self.assertGreater(len(data["passes"]), 0)

    def test_pass_markers_come_from_find_passes(self) -> None:
        sim, name = _sim()
        expected = sim.find_passes(name, STATION, PASS_START, PASS_END)
        markers = build_frames(sim, name, PASS_START, PASS_END, step_seconds=60.0, station=STATION).passes
        self.assertGreater(len(markers), 0)
        self.assertEqual(
            [(m.start, m.end, m.max_elevation_deg) for m in markers],
            [(p.start, p.end, p.max_elevation_deg) for p in expected],
        )

    def test_stale_tle_raises_same_error(self) -> None:
        sim, name = _sim()
        stale = EPOCH + timedelta(hours=sim.max_tle_age_hours + 1)
        with self.assertRaises(TLEAgeExceeded):
            build_frames(sim, name, stale, stale)
        with self.assertRaises(TLEAgeExceeded):
            build_frames(sim, name, EPOCH, stale, step_seconds=3600.0)

    def test_frame_count_is_capped(self) -> None:
        sim, name = _sim()
        frames = build_frames(sim, name, EPOCH, EPOCH + timedelta(seconds=MAX_FRAMES - 1), step_seconds=1.0)
        self.assertEqual(len(frames.frames), MAX_FRAMES)
        with self.assertRaises(ValueError):
            build_frames(sim, name, EPOCH, EPOCH + timedelta(seconds=MAX_FRAMES), step_seconds=1.0)

    def test_non_integer_step_keeps_end_frame(self) -> None:
        sim, name = _sim()
        frames = build_frames(sim, name, EPOCH, EPOCH + timedelta(seconds=0.7), step_seconds=0.1).frames
        self.assertEqual(len(frames), 8)
        self.assertEqual(len({frame.time for frame in frames}), 8)

    def test_last_frame_never_passes_end(self) -> None:
        sim, name = _sim()
        end = EPOCH + timedelta(hours=sim.max_tle_age_hours)
        frames = build_frames(sim, name, EPOCH, end, step_seconds=sim.max_tle_age_hours * 1800.0 * (1 + 4e-10)).frames
        self.assertEqual(len(frames), 3)
        self.assertEqual(frames[-1].time, end)

    def test_pass_search_uses_frame_step(self) -> None:
        sim, name = _sim()
        frame_set = build_frames(sim, name, PASS_START, PASS_END, step_seconds=1.0, station=STATION)
        self.assertEqual(frame_set.pass_warning, "")
        coarse = build_frames(sim, name, PASS_START, PASS_END, step_seconds=60.0, station=STATION)
        self.assertIn("requested step 60s", coarse.pass_warning)

    def test_single_instant_with_station_has_no_passes(self) -> None:
        sim, name = _sim()
        frame_set = build_frames(sim, name, PASS_START, PASS_START, station=STATION)
        self.assertEqual(len(frame_set.frames), 1)
        self.assertEqual(frame_set.passes, ())

    def test_rejects_bad_ranges(self) -> None:
        sim, name = _sim()
        with self.assertRaises(ValueError):
            build_frames(sim, name, EPOCH, EPOCH - timedelta(seconds=1))
        for step in (0.0, -1.0, 1e-7, 1e-320, math.nan, math.inf):
            with self.assertRaises(ValueError):
                build_frames(sim, name, EPOCH, EPOCH, step_seconds=step)

    def test_skyfield_backend(self) -> None:
        sim, name = _sim("skyfield")
        frame = build_frames(sim, name, EPOCH, EPOCH).frames[0]
        self.assertEqual(frame.model, "Skyfield/SGP4")
        self.assertEqual(frame.frame, "GCRS")

    @unittest.skipIf(importlib.util.find_spec("Basilisk") is None, "bsk (Basilisk) is not installed; optional extra")
    def test_basilisk_backend(self) -> None:
        with patch.dict(os.environ, {"ORBITS_ENABLE_BASILISK": "true"}):
            sim, name = _sim("basilisk")
        frame = build_frames(sim, name, EPOCH, EPOCH + timedelta(minutes=10), step_seconds=300.0).frames[-1]
        self.assertIn("Basilisk", frame.model)
        self.assertTrue(math.isfinite(frame.sub_satellite_point.latitude_deg))


if __name__ == "__main__":
    unittest.main()
