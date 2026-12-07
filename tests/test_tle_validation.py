"""Strict orbital-element checks for TLE feed data."""

from __future__ import annotations

import unittest

from strands_orbits import TLE, FeedRejected, TLEError, parse_tle_feed
from strands_orbits.tle import add_checksum
from tests.helpers import FAKE_TLE_LINE1, FAKE_TLE_LINE2


def _line2_with(start: int, end: int, value: str) -> str:
    if len(value) != end - start:
        raise AssertionError(f"replacement must be {end - start} characters")
    body = FAKE_TLE_LINE2[:-1]
    body = body[:start] + value + body[end:]
    if len(body) != 68:
        raise AssertionError("TLE body must be 68 characters")
    return add_checksum(body)


class TLEValidationTest(unittest.TestCase):
    def test_out_of_range_orbital_elements_are_rejected(self) -> None:
        cases = {
            "inclination": _line2_with(8, 16, "999.9999"),
            "raan": _line2_with(17, 25, "999.9999"),
            "arg_perigee": _line2_with(34, 42, "999.9999"),
            "mean_anomaly": _line2_with(43, 51, "999.9999"),
            "mean_motion": _line2_with(52, 63, "100.5000000"),
        }
        for label, line2 in cases.items():
            with self.subTest(label=label), self.assertRaises(TLEError):
                TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=line2)

    def test_non_numeric_orbital_elements_are_rejected(self) -> None:
        cases = {
            "inclination": _line2_with(8, 16, "ABCDEFGH"),
            "eccentricity": _line2_with(26, 33, "0001A00"),
            "mean_motion": _line2_with(52, 63, "ABCDEFGHIJK"),
        }
        for label, line2 in cases.items():
            with self.subTest(label=label), self.assertRaises(TLEError):
                TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=line2)

    def test_non_ascii_tle_lines_are_rejected(self) -> None:
        line1_body = FAKE_TLE_LINE1[:-1]
        line2_body = FAKE_TLE_LINE2[:-1]
        line1 = add_checksum(line1_body[:2] + "٩" + line1_body[3:])
        line2 = add_checksum(line2_body[:2] + "٩" + line2_body[3:])
        with self.assertRaises(TLEError):
            TLE(name="FAKE-SAT", line1=line1, line2=line2)

    def test_non_text_tle_lines_are_rejected(self) -> None:
        with self.assertRaises(TLEError):
            TLE(name="FAKE-SAT", line1=123, line2=FAKE_TLE_LINE2)  # type: ignore[arg-type]
        with self.assertRaises(TLEError):
            TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=None)  # type: ignore[arg-type]

    def test_control_characters_in_tle_lines_are_rejected(self) -> None:
        body = FAKE_TLE_LINE1[:-1]
        line1 = add_checksum(body[:7] + "\t" + body[8:])
        with self.assertRaises(TLEError):
            TLE(name="FAKE-SAT", line1=line1, line2=FAKE_TLE_LINE2)

    def test_non_numeric_satellite_numbers_are_rejected(self) -> None:
        line1_body = FAKE_TLE_LINE1[:-1]
        line2_body = FAKE_TLE_LINE2[:-1]
        line1 = add_checksum(line1_body[:2] + "ABCDE" + line1_body[7:])
        line2 = add_checksum(line2_body[:2] + "ABCDE" + line2_body[7:])
        with self.assertRaises(TLEError):
            TLE(name="FAKE-SAT", line1=line1, line2=line2)

    def test_invalid_classification_is_rejected(self) -> None:
        body = FAKE_TLE_LINE1[:-1]
        line1 = add_checksum(body[:7] + "X" + body[8:])
        with self.assertRaises(TLEError):
            TLE(name="FAKE-SAT", line1=line1, line2=FAKE_TLE_LINE2)

    def test_feed_rejection_is_fail_closed_without_sink_calls(self) -> None:
        sink: list[TLE] = []
        line2 = _line2_with(8, 16, "999.9999")
        with self.assertRaises(FeedRejected):
            parse_tle_feed(f"FAKE-SAT\n{FAKE_TLE_LINE1}\n{line2}\n", sink=sink.append)
        self.assertEqual(sink, [])


if __name__ == "__main__":
    unittest.main()
