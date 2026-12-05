"""Strands Orbits: simulated satellite tasking for Strands agents.

This package is a demo and reference pattern. It has no real-satellite command path.
"""

from typing import Final

__version__ = "0.1.0"

SIMULATION_ONLY: Final = True
REAL_COMMAND_PATHS: Final[tuple[str, ...]] = ()

__all__ = ["REAL_COMMAND_PATHS", "SIMULATION_ONLY", "__version__"]
