"""Pass search with an elevation mask and short-pass protection."""

from __future__ import annotations

import math
from datetime import datetime

from .backend import OrbitBackend
from .errors import PropagationError
from .geometry import as_utc, elevation_deg
from .models import GroundStation, PassSearchResult, PassWindow, StateVector
from .tle import TLE


def _propagate(backend: OrbitBackend, tle: TLE, when: datetime) -> StateVector:
    state = backend.propagate(tle, when)
    if not all(math.isfinite(value) for value in (*state.position_km, *state.velocity_km_s)):
        raise PropagationError("backend returned a non-finite state")
    return state


def _bisect_crossing(
    backend: OrbitBackend,
    tle: TLE,
    station: GroundStation,
    below: datetime,
    above: datetime,
    mask_deg: float,
) -> datetime:
    """Find a mask crossing between one below-mask and one above-mask time."""

    low = below
    high = above
    for _ in range(32):
        midpoint = low + (high - low) / 2
        state = _propagate(backend, tle, midpoint)
        if elevation_deg(state, station, midpoint) >= mask_deg:
            high = midpoint
        else:
            low = midpoint
    return low + (high - low) / 2


def find_passes(
    backend: OrbitBackend,
    tle: TLE,
    *,
    satellite: str,
    station: GroundStation,
    start: datetime,
    end: datetime,
    step_seconds: float = 60.0,
    elevation_mask_deg: float = 10.0,
    max_samples: int = 100_000,
) -> PassSearchResult:
    """Find passes without trusting a coarse caller-supplied step.

    The caller's step is checked against the orbital period. If it is too
    coarse, the search reports that fact and uses a finer step plus midpoint
    checks. A short pass is therefore not silently dropped.
    """

    start_utc = as_utc(start)
    end_utc = as_utc(end)
    if end_utc <= start_utc:
        raise ValueError("pass-search end must be after start")
    if not math.isfinite(step_seconds) or step_seconds <= 0:
        raise ValueError("pass-search step must be finite and greater than zero")
    if not -90.0 <= elevation_mask_deg <= 90.0:
        raise ValueError("elevation mask must be between -90 and 90 degrees")
    if isinstance(max_samples, bool) or not isinstance(max_samples, int) or max_samples < 1:
        raise ValueError("max_samples must be a positive integer")

    safe_step = max(1.0, tle.period_seconds / 720.0)
    step_too_large = step_seconds > safe_step
    effective_step = min(step_seconds, safe_step) / 2.0
    sample_count = max(1, math.ceil((end_utc - start_utc).total_seconds() / effective_step))
    if sample_count > max_samples:
        raise ValueError(
            f"pass-search needs {sample_count} samples, over the {max_samples}-sample limit; "
            "use a shorter window or a larger step"
        )
    times = [start_utc + (end_utc - start_utc) * index / sample_count for index in range(sample_count + 1)]
    elevations = [elevation_deg(_propagate(backend, tle, when), station, when) for when in times]

    passes: list[PassWindow] = []
    open_start: datetime | None = times[0] if elevations[0] >= elevation_mask_deg else None
    open_peak = elevations[0] if open_start is not None else -90.0

    for index in range(len(times) - 1):
        left_time, right_time = times[index], times[index + 1]
        left_elevation, right_elevation = elevations[index], elevations[index + 1]
        midpoint = left_time + (right_time - left_time) / 2
        midpoint_elevation = elevation_deg(_propagate(backend, tle, midpoint), station, midpoint)
        open_peak = max(open_peak, left_elevation, midpoint_elevation, right_elevation)

        left_above = left_elevation >= elevation_mask_deg
        right_above = right_elevation >= elevation_mask_deg
        middle_above = midpoint_elevation >= elevation_mask_deg

        if not left_above and not right_above and not middle_above:
            continue
        if left_above and not right_above:
            close_time = _bisect_crossing(backend, tle, station, right_time, left_time, elevation_mask_deg)
            if open_start is not None:
                passes.append(
                    PassWindow(
                        satellite=satellite,
                        ground_station=station.name,
                        start=open_start,
                        end=close_time,
                        max_elevation_deg=open_peak,
                        model=backend.model,
                        step_seconds=effective_step,
                    )
                )
            open_start = None
            open_peak = -90.0
            continue
        if not left_above and (right_above or middle_above):
            open_start = _bisect_crossing(
                backend,
                tle,
                station,
                left_time,
                midpoint if middle_above else right_time,
                elevation_mask_deg,
            )
            open_peak = max(midpoint_elevation, right_elevation)
            if middle_above and not right_above:
                close_time = _bisect_crossing(
                    backend,
                    tle,
                    station,
                    right_time,
                    midpoint,
                    elevation_mask_deg,
                )
                passes.append(
                    PassWindow(
                        satellite=satellite,
                        ground_station=station.name,
                        start=open_start,
                        end=close_time,
                        max_elevation_deg=open_peak,
                        model=backend.model,
                        step_seconds=effective_step,
                    )
                )
                open_start = None
                open_peak = -90.0
        if open_start is not None and right_above and index == len(times) - 2:
            passes.append(
                PassWindow(
                    satellite=satellite,
                    ground_station=station.name,
                    start=open_start,
                    end=right_time,
                    max_elevation_deg=open_peak,
                    model=backend.model,
                    step_seconds=effective_step,
                )
            )

    return PassSearchResult(
        satellite=satellite,
        ground_station=station.name,
        passes=tuple(passes),
        requested_step_seconds=step_seconds,
        effective_step_seconds=effective_step,
        step_too_large=step_too_large,
        model=backend.model,
    )
