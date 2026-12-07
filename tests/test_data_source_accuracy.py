"""Cross-format and calendar checks for public orbit data."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import timedelta

from strands_orbits import TLE, FeedRejected, OMMRecord, Simulation, TLEError, parse_omm_feed
from strands_orbits.tle import add_checksum
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


def _line1_with_epoch(epoch_field: str) -> str:
    if len(epoch_field) != 14:
        raise AssertionError("epoch field must be 14 characters")
    body = FAKE_TLE_LINE1[:-1]
    body = body[:18] + epoch_field + body[32:]
    return add_checksum(body)


class TLECalendarTest(unittest.TestCase):
    def test_common_year_day_366_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            TLE(name="FAKE-SAT", line1=_line1_with_epoch("23366.00000000"), line2=FAKE_TLE_LINE2)

    def test_omm_epoch_outside_tle_year_range_is_rejected(self) -> None:
        record = {
            "OBJECT_NAME": "FAKE-SAT",
            "OBJECT_ID": "2024-001A",
            "EPOCH": "2024-01-01T12:00:00.000000",
            "MEAN_MOTION": 15.5,
            "ECCENTRICITY": 0.0001,
            "INCLINATION": 51.6,
            "RA_OF_ASC_NODE": 10.0,
            "ARG_OF_PERICENTER": 20.0,
            "MEAN_ANOMALY": 30.0,
            "NORAD_CAT_ID": 99999,
        }
        for year in (1950, 2060):
            with self.subTest(year=year), self.assertRaises(FeedRejected):
                parse_omm_feed(json.dumps([{**record, "EPOCH": f"{year}-01-01T00:00:00"}]))

    def test_leap_year_day_366_is_accepted(self) -> None:
        tle = TLE(name="FAKE-SAT", line1=_line1_with_epoch("24366.50000000"), line2=FAKE_TLE_LINE2)
        self.assertEqual((tle.epoch.year, tle.epoch.month, tle.epoch.day, tle.epoch.hour), (2024, 12, 31, 12))


class DataSourceConsistencyTest(unittest.TestCase):
    def test_equivalent_tle_and_omm_propagate_identically(self) -> None:
        record = {
            "OBJECT_NAME": "FAKE-SAT",
            "OBJECT_ID": "2024-001A",
            "EPOCH": "2024-01-01T12:00:00.000000",
            "MEAN_MOTION": 15.5,
            "ECCENTRICITY": 0.0001,
            "INCLINATION": 51.6,
            "RA_OF_ASC_NODE": 10.0,
            "ARG_OF_PERICENTER": 20.0,
            "MEAN_ANOMALY": 30.0,
            "NORAD_CAT_ID": 99999,
        }
        from_omm = parse_omm_feed(json.dumps([record]))[0]
        from_tle = TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2)

        self.assertEqual(from_omm.epoch, from_tle.epoch)
        self.assertAlmostEqual(from_omm.mean_motion_rev_per_day, from_tle.mean_motion_rev_per_day)
        self.assertAlmostEqual(from_omm.inclination_deg, from_tle.inclination_deg)
        self.assertAlmostEqual(from_omm.eccentricity, from_tle.eccentricity)
        self.assertAlmostEqual(from_omm.raan_deg, from_tle.raan_deg)
        self.assertAlmostEqual(from_omm.arg_perigee_deg, from_tle.arg_perigee_deg)
        self.assertAlmostEqual(from_omm.mean_anomaly_deg, from_tle.mean_anomaly_deg)

        when = FAKE_EPOCH + timedelta(hours=2)
        tle_sim = Simulation()
        tle_sim.add_satellite("FAKE-1", from_tle)
        omm_sim = Simulation()
        omm_sim.add_satellite("FAKE-1", from_omm)
        tle_state = tle_sim.observe("FAKE-1", when)
        omm_state = omm_sim.observe("FAKE-1", when)
        for first, second in zip(tle_state.position_km, omm_state.position_km, strict=True):
            self.assertAlmostEqual(first, second, places=9)
        for first, second in zip(tle_state.velocity_km_s, omm_state.velocity_km_s, strict=True):
            self.assertAlmostEqual(first, second, places=9)


class OMMRecordValidationTest(unittest.TestCase):
    def test_direct_construction_rejects_invalid_fields(self) -> None:
        record = OMMRecord.from_mapping(
            {
                "OBJECT_NAME": "FAKE-SAT",
                "OBJECT_ID": "2024-001A",
                "EPOCH": "2024-01-01T12:00:00.000000",
                "MEAN_MOTION": 15.5,
                "ECCENTRICITY": 0.0001,
                "INCLINATION": 51.6,
                "RA_OF_ASC_NODE": 10.0,
                "ARG_OF_PERICENTER": 20.0,
                "MEAN_ANOMALY": 30.0,
                "NORAD_CAT_ID": 99999,
            }
        )
        cases = (
            {"eccentricity": 1.5},
            {"classification": "X"},
            {"mean_motion": 0.0},
            {"norad_cat_id": 100000},
            {"object_name": "bad;name"},
            {"object_id": "bad"},
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(TLEError):
                replace(record, **changes)

    def test_oversized_numbers_are_rejected(self) -> None:
        record = OMMRecord.from_mapping(
            {
                "OBJECT_NAME": "FAKE-SAT",
                "OBJECT_ID": "2024-001A",
                "EPOCH": "2024-01-01T12:00:00.000000",
                "MEAN_MOTION": 15.5,
                "ECCENTRICITY": 0.0001,
                "INCLINATION": 51.6,
                "RA_OF_ASC_NODE": 10.0,
                "ARG_OF_PERICENTER": 20.0,
                "MEAN_ANOMALY": 30.0,
                "NORAD_CAT_ID": 99999,
            }
        )
        huge = 10**1000
        for changes in (
            {"mean_motion": huge},
            {"eccentricity": huge},
            {"bstar": huge},
        ):
            with self.subTest(changes=changes), self.assertRaises(TLEError):
                replace(record, **changes)

    def test_omm_feed_rejects_oversized_numbers(self) -> None:
        record = {
            "OBJECT_NAME": "FAKE-SAT",
            "OBJECT_ID": "2024-001A",
            "EPOCH": "2024-01-01T12:00:00.000000",
            "MEAN_MOTION": 10**1000,
            "ECCENTRICITY": 0.0001,
            "INCLINATION": 51.6,
            "RA_OF_ASC_NODE": 10.0,
            "ARG_OF_PERICENTER": 20.0,
            "MEAN_ANOMALY": 30.0,
            "NORAD_CAT_ID": 99999,
        }
        with self.assertRaises(FeedRejected):
            parse_omm_feed(json.dumps([record]))


if __name__ == "__main__":
    unittest.main()
