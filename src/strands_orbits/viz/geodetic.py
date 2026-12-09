"""WGS84 Earth-fixed to geodetic conversion with stdlib math only."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..models import Vec3

WGS84_A_KM = 6378.137
WGS84_F = 1.0 / 298.257223563
_E2 = WGS84_F * (2.0 - WGS84_F)


@dataclass(frozen=True)
class GeodeticPoint:
    latitude_deg: float
    longitude_deg: float
    altitude_km: float


def ecef_to_geodetic(position_km: Vec3) -> GeodeticPoint:
    """Geodetic latitude, longitude and height above the WGS84 ellipsoid for an ITRS position."""

    x, y, z = position_km
    if not all(math.isfinite(value) for value in position_km):
        raise ValueError("position must be finite")
    p = math.hypot(x, y)
    if p == 0.0 and z == 0.0:
        raise ValueError("position at Earth's center has no geodetic point")
    longitude = math.atan2(y, x)
    latitude = math.atan2(z, p * (1.0 - _E2))
    for _ in range(10):
        sin_lat = math.sin(latitude)
        n = WGS84_A_KM / math.sqrt(1.0 - _E2 * sin_lat * sin_lat)
        updated = math.atan2(z + _E2 * n * sin_lat, p)
        if abs(updated - latitude) < 1e-13:
            latitude = updated
            break
        latitude = updated
    sin_lat = math.sin(latitude)
    cos_lat = math.cos(latitude)
    n = WGS84_A_KM / math.sqrt(1.0 - _E2 * sin_lat * sin_lat)
    altitude = p / cos_lat - n if abs(cos_lat) > 1e-10 else abs(z) - n * (1.0 - _E2)
    return GeodeticPoint(math.degrees(latitude), math.degrees(longitude), altitude)
