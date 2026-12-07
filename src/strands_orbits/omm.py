"""Strict OMM records and conversion to checked TLE records."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from .errors import TLEError
from .text_security import validate_object_id, validate_public_name
from .tle import TLE, add_checksum

_EPOCH_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})?$")
_ALLOWED_FIELDS = frozenset(
    {
        "OBJECT_NAME",
        "OBJECT_ID",
        "EPOCH",
        "MEAN_MOTION",
        "ECCENTRICITY",
        "INCLINATION",
        "RA_OF_ASC_NODE",
        "ARG_OF_PERICENTER",
        "MEAN_ANOMALY",
        "NORAD_CAT_ID",
        "CLASSIFICATION_TYPE",
        "EPHEMERIS_TYPE",
        "ELEMENT_SET_NO",
        "REV_AT_EPOCH",
        "BSTAR",
        "MEAN_MOTION_DOT",
        "MEAN_MOTION_DDOT",
    }
)
_REQUIRED_FIELDS = frozenset(
    {
        "OBJECT_NAME",
        "EPOCH",
        "MEAN_MOTION",
        "ECCENTRICITY",
        "INCLINATION",
        "RA_OF_ASC_NODE",
        "ARG_OF_PERICENTER",
        "MEAN_ANOMALY",
        "NORAD_CAT_ID",
    }
)


def _number(record: dict[str, object], key: str) -> float:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TLEError(f"OMM {key} must be a number")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise TLEError(f"OMM {key} must be a number") from exc
    if not math.isfinite(number):
        raise TLEError(f"OMM {key} must be finite")
    return number


def _integer(record: dict[str, object], key: str, default: int | None = None) -> int:
    value = record.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TLEError(f"OMM {key} must be an integer")
    return value


def _epoch(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 64 or not _EPOCH_PATTERN.fullmatch(value):
        raise TLEError("OMM EPOCH is not an ISO-8601 UTC timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _fixed_decimal(value: float) -> str:
    text = f"{value:.8f}"
    if text.startswith("0."):
        return f" {text[1:]}"
    if text.startswith("-0."):
        return f"-{text[2:]}"
    return text


def _exponent_field(value: float) -> str:
    if value == 0:
        return " 00000-0"
    sign = "-" if value < 0 else " "
    magnitude = abs(value)
    exponent = math.floor(math.log10(magnitude)) + 1
    if not -9 <= exponent <= 9:
        raise TLEError("OMM exponential field is outside the TLE range")
    mantissa = magnitude / (10.0**exponent)
    digits = f"{mantissa:.5f}"[2:]
    return f"{sign}{digits}{exponent:+d}"


@dataclass(frozen=True)
class OMMRecord:
    object_name: str
    object_id: str
    epoch: datetime
    mean_motion: float
    eccentricity: float
    inclination: float
    raan: float
    arg_perigee: float
    mean_anomaly: float
    norad_cat_id: int
    classification: str = "U"
    ephemeris_type: int = 0
    element_set_no: int = 0
    rev_at_epoch: int = 0
    bstar: float = 0.0
    mean_motion_dot: float = 0.0
    mean_motion_ddot: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.epoch, datetime) or self.epoch.tzinfo is None or self.epoch.utcoffset() is None:
            raise TLEError("OMM EPOCH must be timezone-aware")
        if not 1957 <= self.epoch.year <= 2056:
            raise TLEError("OMM EPOCH year is outside the TLE range")
        try:
            validate_public_name(self.object_name, field="OMM OBJECT_NAME")
            validate_object_id(self.object_id)
        except ValueError as exc:
            raise TLEError(str(exc)) from exc
        if self.classification not in {"U", "C", "S"}:
            raise TLEError("OMM CLASSIFICATION_TYPE is not allowed")
        for label, value in (
            ("MEAN_MOTION", self.mean_motion),
            ("ECCENTRICITY", self.eccentricity),
            ("INCLINATION", self.inclination),
            ("RA_OF_ASC_NODE", self.raan),
            ("ARG_OF_PERICENTER", self.arg_perigee),
            ("MEAN_ANOMALY", self.mean_anomaly),
            ("BSTAR", self.bstar),
            ("MEAN_MOTION_DOT", self.mean_motion_dot),
            ("MEAN_MOTION_DDOT", self.mean_motion_ddot),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TLEError(f"OMM {label} must be finite")
            try:
                finite = math.isfinite(float(value))
            except (OverflowError, TypeError, ValueError):
                finite = False
            if not finite:
                raise TLEError(f"OMM {label} must be finite")
        if isinstance(self.norad_cat_id, bool) or not isinstance(self.norad_cat_id, int):
            raise TLEError("OMM NORAD_CAT_ID must be an integer")
        if not 0 <= self.norad_cat_id <= 99999:
            raise TLEError("OMM NORAD_CAT_ID is outside the TLE range")
        if not 0.0 <= self.eccentricity < 1.0:
            raise TLEError("OMM ECCENTRICITY must be in [0, 1)")
        if not 0.0 < self.mean_motion < 100.0:
            raise TLEError("OMM MEAN_MOTION is outside the TLE range")
        if not 0.0 <= self.inclination <= 180.0:
            raise TLEError("OMM INCLINATION is outside 0-180 degrees")
        if not 0.0 <= self.raan < 360.0 or not 0.0 <= self.arg_perigee < 360.0 or not 0.0 <= self.mean_anomaly < 360.0:
            raise TLEError("OMM angles must be in [0, 360) degrees")
        for label, value, low, high in (
            ("EPHEMERIS_TYPE", self.ephemeris_type, 0, 9),
            ("ELEMENT_SET_NO", self.element_set_no, 0, 9999),
            ("REV_AT_EPOCH", self.rev_at_epoch, 0, 9999),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise TLEError(f"OMM {label} is outside the TLE range")

    @property
    def name(self) -> str:
        return self.object_name

    @classmethod
    def from_mapping(cls, record: object) -> OMMRecord:
        if not isinstance(record, dict):
            raise TLEError("OMM record must be a JSON object")
        unknown = set(record) - _ALLOWED_FIELDS
        if unknown:
            raise TLEError("OMM record contains unsupported fields")
        missing = _REQUIRED_FIELDS - set(record)
        if missing:
            raise TLEError("OMM record is missing required fields")
        name = validate_public_name(record.get("OBJECT_NAME"), field="OMM OBJECT_NAME")
        object_id = validate_object_id(record.get("OBJECT_ID", ""))
        epoch = _epoch(record.get("EPOCH"))
        mean_motion = _number(record, "MEAN_MOTION")
        eccentricity = _number(record, "ECCENTRICITY")
        inclination = _number(record, "INCLINATION")
        raan = _number(record, "RA_OF_ASC_NODE")
        arg_perigee = _number(record, "ARG_OF_PERICENTER")
        mean_anomaly = _number(record, "MEAN_ANOMALY")
        norad = _integer(record, "NORAD_CAT_ID")
        if not 0 <= norad <= 99999:
            raise TLEError("OMM NORAD_CAT_ID is outside the TLE range")
        if not 0.0 <= eccentricity < 1.0:
            raise TLEError("OMM ECCENTRICITY must be in [0, 1)")
        if not 0.0 < mean_motion < 100.0:
            raise TLEError("OMM MEAN_MOTION is outside the TLE range")
        if not 0.0 <= inclination <= 180.0:
            raise TLEError("OMM INCLINATION is outside 0-180 degrees")
        if not 0.0 <= raan < 360.0 or not 0.0 <= arg_perigee < 360.0 or not 0.0 <= mean_anomaly < 360.0:
            raise TLEError("OMM angles must be in [0, 360) degrees")
        classification = record.get("CLASSIFICATION_TYPE", "U")
        if classification not in {"U", "C", "S"}:
            raise TLEError("OMM CLASSIFICATION_TYPE is not allowed")
        ephemeris_type = _integer(record, "EPHEMERIS_TYPE", 0)
        element_set_no = _integer(record, "ELEMENT_SET_NO", 0)
        rev_at_epoch = _integer(record, "REV_AT_EPOCH", 0)
        if not 0 <= ephemeris_type <= 9 or not 0 <= element_set_no <= 9999 or not 0 <= rev_at_epoch <= 9999:
            raise TLEError("OMM integer field is outside the TLE range")
        return cls(
            object_name=name,
            object_id=object_id,
            epoch=epoch,
            mean_motion=mean_motion,
            eccentricity=eccentricity,
            inclination=inclination,
            raan=raan,
            arg_perigee=arg_perigee,
            mean_anomaly=mean_anomaly,
            norad_cat_id=norad,
            classification=classification,
            ephemeris_type=ephemeris_type,
            element_set_no=element_set_no,
            rev_at_epoch=rev_at_epoch,
            bstar=_number(record, "BSTAR") if "BSTAR" in record else 0.0,
            mean_motion_dot=_number(record, "MEAN_MOTION_DOT") if "MEAN_MOTION_DOT" in record else 0.0,
            mean_motion_ddot=_number(record, "MEAN_MOTION_DDOT") if "MEAN_MOTION_DDOT" in record else 0.0,
        )

    def _international_designator(self) -> str:
        if not self.object_id:
            return " " * 8
        match = re.fullmatch(r"(\d{4})-(\d{3})([A-Z]{0,3})", self.object_id)
        if match is None:
            raise TLEError("OMM OBJECT_ID is not an international designator")
        year, launch, piece = match.groups()
        return f"{int(year) % 100:02d}{int(launch):03d}{piece:<3}"

    def to_tle(self) -> TLE:
        epoch_year = self.epoch.year % 100
        day_of_year = (self.epoch - datetime(self.epoch.year, 1, 1, tzinfo=UTC)).total_seconds() / 86400.0 + 1.0
        epoch_field = f"{epoch_year:02d}{day_of_year:012.8f}"
        ndot = _fixed_decimal(self.mean_motion_dot)
        if len(ndot) > 10:
            raise TLEError("OMM MEAN_MOTION_DOT is outside the TLE range")
        nddot = _exponent_field(self.mean_motion_ddot)
        bstar = _exponent_field(self.bstar)
        eccentricity = f"{self.eccentricity:.7f}"[2:]
        line1_body = (
            f"1 {self.norad_cat_id:05d}{self.classification} {self._international_designator()} "
            f"{epoch_field} {ndot} {nddot} {bstar} {self.ephemeris_type:d} {self.element_set_no:4d}"
        )
        line2_body = (
            f"2 {self.norad_cat_id:05d} {self.inclination:8.4f} {self.raan:8.4f} "
            f"{eccentricity} {self.arg_perigee:8.4f} {self.mean_anomaly:8.4f} "
            f"{self.mean_motion:11.8f} {self.rev_at_epoch:4d}"
        )
        try:
            return TLE(
                name=self.object_name,
                line1=add_checksum(line1_body),
                line2=add_checksum(line2_body),
            )
        except TLEError as exc:
            raise TLEError(f"OMM cannot be represented as a valid TLE: {exc}") from exc
