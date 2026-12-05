"""Fake, scrambled orbit data for tests."""

from datetime import UTC, datetime

FAKE_TLE_LINE1 = "1 99999U 00000A   24001.50000000  .00000000  00000-0  00000-0 0  9997"
FAKE_TLE_LINE2 = "2 99999  51.6000  10.0000 0001000  20.0000  30.0000 15.50000000    18"
FAKE_EPOCH = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
