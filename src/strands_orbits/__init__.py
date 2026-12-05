"""Strands Orbits: simulated satellite tasking for Strands agents.

This package is a demo and reference pattern. It has no real-satellite command path.
"""

from typing import Final

from .backend import OrbitBackend, load_backend
from .backends import BasiliskBackend, SGP4Backend, SkyfieldBackend
from .config import OrbitsConfig
from .errors import (
    AnomalyDetected,
    BackendUnavailable,
    ConfigError,
    OrbitsError,
    PropagationError,
    StepTooLargeError,
    TLEAgeExceeded,
    TLEError,
)
from .models import (
    Action,
    AnomalyFlag,
    GroundStation,
    Observation,
    PassSearchResult,
    PassWindow,
    PositionEstimate,
    RunResult,
    StateVector,
)
from .policy import CallablePolicy, Policy
from .simulation import Constellation, Satellite, Simulation
from .tle import TLE

__version__ = "0.1.0"

SIMULATION_ONLY: Final = True
REAL_COMMAND_PATHS: Final[tuple[str, ...]] = ()

__all__ = [
    "REAL_COMMAND_PATHS",
    "SIMULATION_ONLY",
    "Action",
    "AnomalyDetected",
    "AnomalyFlag",
    "BackendUnavailable",
    "BasiliskBackend",
    "CallablePolicy",
    "ConfigError",
    "Constellation",
    "GroundStation",
    "Observation",
    "OrbitBackend",
    "OrbitsConfig",
    "OrbitsError",
    "PassSearchResult",
    "PassWindow",
    "Policy",
    "PositionEstimate",
    "PropagationError",
    "RunResult",
    "SGP4Backend",
    "Satellite",
    "Simulation",
    "SkyfieldBackend",
    "StateVector",
    "StepTooLargeError",
    "TLE",
    "TLEAgeExceeded",
    "TLEError",
    "__version__",
    "load_backend",
]
