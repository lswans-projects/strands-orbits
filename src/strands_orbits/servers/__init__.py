"""The three Strands Orbits MCP servers. Each is a separate process, so you can allow one and not another.

tasking         ask for data from a satellite: AWS Ground Station passes, and third-party imagery vendors
geoprocessing   work with geospatial data and send it to a GeoNeMo you already run (GeoNeMo is not installed here)
orchestration   move the data between them, stage by stage, and watch the downlink
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

NAMES = ("tasking", "geoprocessing", "orchestration")


def build(name: str) -> Any:
    """Build one server by name. Imports only that server's code."""
    builders: dict[str, Callable[[], Any]] = {}
    if name == "tasking":
        from .tasking import build_tasking_server

        builders[name] = build_tasking_server
    elif name == "geoprocessing":
        from .geoprocessing import build_geoprocessing_server

        builders[name] = build_geoprocessing_server
    elif name == "orchestration":
        from .orchestration import build_orchestration_server

        builders[name] = build_orchestration_server
    if name not in builders:
        raise ValueError(f"unknown server {name!r}; choose from {', '.join(NAMES)}")
    return builders[name]()
