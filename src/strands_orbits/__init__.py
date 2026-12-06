"""Strands Orbits: simulated satellite tasking for Strands agents.

This package is a demo and reference pattern. It has no real-satellite command path.
"""

from typing import Final

from .backend import OrbitBackend, load_backend
from .backends import BasiliskBackend, SGP4Backend, SkyfieldBackend
from .config import OrbitsConfig
from .egress import EgressDenied, EgressGuard, FlowLogEntry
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
from .fetcher import FeedFetcher, FetchResult
from .imds import METADATA_OPTIONS, IMDSv2Client, IMDSv2Request, IMDSv2Required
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
from .network import SourceRegistry, SourceSpec, TransportRequest, TransportResponse, address_is_public
from .omm import OMMRecord
from .output_filter import (
    AggregateResult,
    AuditEntry,
    BlockedColumnError,
    DataToolError,
    FilteredRows,
    GroupTooSmallError,
    QueryLimitExceeded,
    ScrubLogFilter,
    ToolOutputFilter,
)
from .parser import FeedAuditEntry, FeedRejected, parse_feed, parse_omm_feed, parse_tle_feed
from .policy import CallablePolicy, Policy
from .schema import (
    AuroraSchemaSkill,
    ColumnSpec,
    DataTag,
    NameLinter,
    NameLintError,
    SchemaPlan,
    TableSpec,
)
from .simulation import Constellation, Satellite, Simulation
from .store import StoredFeed, ValidatedFeedStore
from .tle import TLE

__version__ = "0.1.0"

SIMULATION_ONLY: Final = True
REAL_COMMAND_PATHS: Final[tuple[str, ...]] = ()

__all__ = [
    "REAL_COMMAND_PATHS",
    "SIMULATION_ONLY",
    "Action",
    "AggregateResult",
    "AnomalyDetected",
    "AnomalyFlag",
    "AuditEntry",
    "AuroraSchemaSkill",
    "BackendUnavailable",
    "BasiliskBackend",
    "BlockedColumnError",
    "CallablePolicy",
    "ColumnSpec",
    "ConfigError",
    "Constellation",
    "DataTag",
    "DataToolError",
    "EgressDenied",
    "EgressGuard",
    "FeedAuditEntry",
    "FeedFetcher",
    "FeedRejected",
    "FetchResult",
    "FilteredRows",
    "FlowLogEntry",
    "GroupTooSmallError",
    "GroundStation",
    "IMDSv2Client",
    "IMDSv2Request",
    "IMDSv2Required",
    "METADATA_OPTIONS",
    "NameLinter",
    "NameLintError",
    "OMMRecord",
    "Observation",
    "OrbitBackend",
    "OrbitsConfig",
    "OrbitsError",
    "PassSearchResult",
    "PassWindow",
    "Policy",
    "PositionEstimate",
    "PropagationError",
    "QueryLimitExceeded",
    "RunResult",
    "SGP4Backend",
    "Satellite",
    "SchemaPlan",
    "ScrubLogFilter",
    "Simulation",
    "SkyfieldBackend",
    "SourceRegistry",
    "SourceSpec",
    "StateVector",
    "StepTooLargeError",
    "StoredFeed",
    "TLE",
    "TLEAgeExceeded",
    "TLEError",
    "TableSpec",
    "ToolOutputFilter",
    "TransportRequest",
    "TransportResponse",
    "ValidatedFeedStore",
    "__version__",
    "address_is_public",
    "load_backend",
    "parse_feed",
    "parse_omm_feed",
    "parse_tle_feed",
]
