"""Skyfield-backed time and frame conversions for ground math."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
from skyfield.api import load, wgs84
from skyfield.framelib import itrs
from skyfield.sgp4lib import TEME

from .models import GroundStation, StateVector, Vec3

_TIMESCALE = None


def timescale() -> Any:
    """A pinned, built-in leap-second table. This path never downloads data."""

    global _TIMESCALE
    if _TIMESCALE is None:
        _TIMESCALE = load.timescale(builtin=True)
    return _TIMESCALE


def as_utc(when: datetime) -> datetime:
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("time must be timezone-aware; naive datetimes are refused")
    return when.astimezone(UTC)


def _rotate(vector: Vec3, matrix: np.ndarray) -> Vec3:
    result = matrix @ np.asarray(vector, dtype=float)
    return (float(result[0]), float(result[1]), float(result[2]))


def state_in_frame(state: StateVector, target_frame: str, when: datetime) -> StateVector:
    """Convert a state between TEME, GCRS, and ITRS using Skyfield rotations."""

    target = target_frame.upper()
    source = state.frame.upper()
    if source == target:
        return state
    t = timescale().from_datetime(as_utc(when))
    if source == "TEME" and target == "GCRS":
        rotation = TEME.rotation_at(t).T
    elif source == "GCRS" and target == "TEME":
        rotation = TEME.rotation_at(t)
    elif source == "GCRS" and target == "ITRS":
        rotation = itrs.rotation_at(t)
    elif source == "ITRS" and target == "GCRS":
        rotation = itrs.rotation_at(t).T
    elif source == "TEME" and target == "ITRS":
        return state_in_frame(state_in_frame(state, "GCRS", when), "ITRS", when)
    elif source == "ITRS" and target == "TEME":
        return state_in_frame(state_in_frame(state, "GCRS", when), "TEME", when)
    else:
        raise ValueError(f"unsupported frame conversion {state.frame!r} -> {target_frame!r}")
    return StateVector(
        position_km=_rotate(state.position_km, rotation),
        velocity_km_s=_rotate(state.velocity_km_s, rotation),
        frame=target,
    )


def elevation_deg(state: StateVector, station: GroundStation, when: datetime) -> float:
    """Topocentric elevation in degrees, using Skyfield's Earth rotation math."""

    t = timescale().from_datetime(as_utc(when))
    gcrs = state_in_frame(state, "GCRS", when)
    observer = wgs84.latlon(
        station.latitude_deg,
        station.longitude_deg,
        elevation_m=station.elevation_m,
    ).at(t)
    relative_gcrs = np.asarray(gcrs.position_km, dtype=float) - observer.position.km
    relative_itrs = _rotate(
        (float(relative_gcrs[0]), float(relative_gcrs[1]), float(relative_gcrs[2])),
        itrs.rotation_at(t),
    )
    lat = math.radians(station.latitude_deg)
    lon = math.radians(station.longitude_deg)
    east = -math.sin(lon) * relative_itrs[0] + math.cos(lon) * relative_itrs[1]
    north = (
        -math.sin(lat) * math.cos(lon) * relative_itrs[0]
        - math.sin(lat) * math.sin(lon) * relative_itrs[1]
        + math.cos(lat) * relative_itrs[2]
    )
    up = (
        math.cos(lat) * math.cos(lon) * relative_itrs[0]
        + math.cos(lat) * math.sin(lon) * relative_itrs[1]
        + math.sin(lat) * relative_itrs[2]
    )
    return math.degrees(math.atan2(up, math.hypot(east, north)))
