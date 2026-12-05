"""Fail-closed errors for Strands Orbits."""

from __future__ import annotations


class OrbitsError(Exception):
    """Base class for package errors."""


class ConfigError(OrbitsError, ValueError):
    """A config value is missing, invalid, or unsafe."""


class TLEError(OrbitsError, ValueError):
    """A TLE record is malformed."""


class TLEAgeExceeded(OrbitsError):
    """A TLE is too old for planning at the requested time."""

    def __init__(self, age_hours: float, limit_hours: float) -> None:
        self.age_hours = age_hours
        self.limit_hours = limit_hours
        super().__init__(
            f"TLE age {age_hours:.2f} hours exceeds the {limit_hours:.2f}-hour limit; "
            "refusing to plan with stale orbit data"
        )


class BackendUnavailable(OrbitsError, RuntimeError):
    """A requested backend is disabled or cannot be imported."""


class PropagationError(OrbitsError, RuntimeError):
    """A backend could not produce a state vector."""


class StepTooLargeError(OrbitsError, ValueError):
    """A caller's pass-search step is too coarse for the requested mask."""


class AnomalyDetected(OrbitsError, RuntimeError):
    """Two orbit models disagree beyond the configured limit."""
