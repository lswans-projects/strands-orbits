"""Two-line element records. Feed security hooks belong to the feed layer."""

from __future__ import annotations

import math
from calendar import isleap
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .errors import TLEError
from .text_security import validate_public_name


def add_checksum(line_without_checksum: str) -> str:
    if len(line_without_checksum) != 68:
        raise TLEError("a TLE line body must be 68 characters")
    total = 0
    for char in line_without_checksum:
        if char.isdigit():
            total += int(char)
        elif char == "-":
            total += 1
    return f"{line_without_checksum}{total % 10}"


def _checksum_ok(line: str) -> bool:
    total = 0
    for char in line[:68]:
        if char.isdigit():
            total += int(char)
        elif char == "-":
            total += 1
    return line[68].isdigit() and total % 10 == int(line[68])


def _number(value: str, field: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise TLEError(f"TLE {field} is not a number") from exc
    if not math.isfinite(number):
        raise TLEError(f"TLE {field} must be finite")
    return number


def _require_range(value: float, field: str, low: float, high: float, *, include_high: bool = False) -> None:
    inside = low <= value <= high if include_high else low <= value < high
    if not inside:
        bracket = "inclusive" if include_high else "exclusive"
        raise TLEError(f"TLE {field} is outside {low} to {high} ({bracket})")


@dataclass(frozen=True)
class TLE:
    """A checked TLE record with an optional public display name."""

    line1: str
    line2: str
    name: str = ""

    def __post_init__(self) -> None:
        if self.name:
            try:
                validate_public_name(self.name, field="TLE name")
            except ValueError as exc:
                raise TLEError(str(exc)) from exc
        for label, line, prefix in (("line1", self.line1, "1 "), ("line2", self.line2, "2 ")):
            if not isinstance(line, str):
                raise TLEError(f"TLE {label} must be text")
            if len(line) != 69:
                raise TLEError(f"TLE {label} must be 69 characters, got {len(line)}")
            if any(ord(char) > 127 for char in line):
                raise TLEError(f"TLE {label} must be ASCII")
            if any(ord(char) < 32 or ord(char) == 127 for char in line):
                raise TLEError(f"TLE {label} must not contain control characters")
            if not line.startswith(prefix):
                raise TLEError(f"TLE {label} must start with {prefix!r}")
            if not _checksum_ok(line):
                raise TLEError(f"TLE {label} checksum is invalid")
        if not self.line1[2:7].isdigit() or not self.line2[2:7].isdigit():
            raise TLEError("TLE satellite number must be numeric")
        if self.line1[7] not in {"U", "C", "S"}:
            raise TLEError("TLE classification must be U, C, or S")
        if self.line1[2:7] != self.line2[2:7]:
            raise TLEError("TLE satellite numbers do not match")
        if not math.isfinite(self.mean_motion_rev_per_day) or self.mean_motion_rev_per_day <= 0:
            raise TLEError("TLE mean motion must be finite and greater than zero")
        _ = self.epoch
        _require_range(self.inclination_deg, "inclination", 0.0, 180.0, include_high=True)
        _require_range(self.eccentricity, "eccentricity", 0.0, 1.0)
        _require_range(self.raan_deg, "RAAN", 0.0, 360.0)
        _require_range(self.arg_perigee_deg, "argument of perigee", 0.0, 360.0)
        _require_range(self.mean_anomaly_deg, "mean anomaly", 0.0, 360.0)
        _require_range(self.mean_motion_rev_per_day, "mean motion", 0.0, 100.0)

    @property
    def epoch(self) -> datetime:
        try:
            year_2digit = int(self.line1[18:20])
            day_of_year = float(self.line1[20:32])
        except ValueError as exc:
            raise TLEError("TLE epoch is not numeric") from exc
        year = 1900 + year_2digit if year_2digit >= 57 else 2000 + year_2digit
        days_in_year = 366 if isleap(year) else 365
        if not math.isfinite(day_of_year) or not 1.0 <= day_of_year < days_in_year + 1:
            raise TLEError(f"TLE epoch day is invalid: {self.line1[20:32]!r}")
        return datetime(year, 1, 1, tzinfo=UTC) + timedelta(days=day_of_year - 1.0)

    @property
    def mean_motion_rev_per_day(self) -> float:
        return _number(self.line2[52:63], "mean motion")

    @property
    def period_seconds(self) -> float:
        return 86400.0 / self.mean_motion_rev_per_day

    @property
    def inclination_deg(self) -> float:
        return _number(self.line2[8:16], "inclination")

    @property
    def raan_deg(self) -> float:
        return _number(self.line2[17:25], "RAAN")

    @property
    def eccentricity(self) -> float:
        return _number(f"0.{self.line2[26:33].strip()}", "eccentricity")

    @property
    def arg_perigee_deg(self) -> float:
        return _number(self.line2[34:42], "argument of perigee")

    @property
    def mean_anomaly_deg(self) -> float:
        return _number(self.line2[43:51], "mean anomaly")

    @classmethod
    def from_lines(cls, line1: str, line2: str, name: str = "") -> TLE:
        return cls(line1=line1, line2=line2, name=name)
