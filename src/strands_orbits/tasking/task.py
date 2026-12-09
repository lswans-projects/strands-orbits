"""Repeatable, immutable task definitions."""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from types import MappingProxyType
from typing import ClassVar

from ..command import ManifestError, SatelliteManifest
from .status import SatelliteStatus


def _check_name(name: object) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"parameter name must be non-empty text: {name!r}")
    if any(unicodedata.category(char).startswith("C") for char in name):
        raise ValueError(f"parameter name has control characters: {name!r}")
    return name


def _freeze(value: object, name: str) -> object:
    if value is None or isinstance(value, str | bool | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"parameter {name!r} must be finite")
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({_check_name(key): _freeze(item, name) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze(item, name) for item in value)
    if isinstance(value, set | frozenset):
        return frozenset(_freeze(item, name) for item in value)
    raise TypeError(f"parameter {name!r} has unsupported type {type(value).__name__}")


def _canonical(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_canonical(item) for item in value]
    if isinstance(value, frozenset):
        return sorted((_canonical(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
    return value


@dataclass(frozen=True)
class Task:
    """One repeatable command; subclasses declare the class-level contract and implement `apply`."""

    command_id: str = ""
    parameters: Mapping[str, object] = field(default_factory=dict)

    kind: ClassVar[str] = ""
    is_maneuver: ClassVar[bool] = False
    expected_duration: ClassVar[timedelta] = timedelta(0)
    required_parameters: ClassVar[frozenset[str]] = frozenset()
    allowed_parameters: ClassVar[frozenset[str]] = frozenset()
    parameter_types: ClassVar[Mapping[str, tuple[type, ...]]] = {}
    parameter_limits: ClassVar[Mapping[str, tuple[float, float]]] = {}

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValueError(f"{type(self).__name__}.kind must be non-empty")
        if not isinstance(self.command_id, str):
            raise TypeError("command_id must be text")
        if not self.command_id:
            object.__setattr__(self, "command_id", uuid.uuid4().hex)
        if not isinstance(self.parameters, Mapping):
            raise TypeError("parameters must be a mapping")
        names = {_check_name(name) for name in self.parameters}
        missing = self.required_parameters - names
        if missing:
            raise ValueError(f"missing parameters for {self.kind}: {sorted(missing)}")
        extra = names - self.allowed_parameters
        if extra:
            raise ValueError(f"unexpected parameters for {self.kind}: {sorted(extra)}")
        for name, value in self.parameters.items():
            self._check_value(name, value)
        object.__setattr__(self, "parameters", _freeze(self.parameters, "parameters"))

    def _check_value(self, name: str, value: object) -> None:
        types = self.parameter_types.get(name)
        if types is not None:
            if isinstance(value, bool) and bool not in types:
                raise TypeError(f"parameter {name!r} must not be a boolean")
            if not isinstance(value, types):
                raise TypeError(f"parameter {name!r} has wrong type {type(value).__name__}")
        limits = self.parameter_limits.get(name)
        if limits is not None:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise TypeError(f"parameter {name!r} must be a number")
            if not math.isfinite(value):
                raise ValueError(f"parameter {name!r} must be finite")
            low, high = limits
            if not low <= value <= high:
                raise ValueError(f"parameter {name!r} must be between {low} and {high}")

    def digest(self) -> str:
        payload = {
            "class": type(self).__name__,
            "kind": self.kind,
            "parameters": _canonical(self.parameters),
            "is_maneuver": self.is_maneuver,
            "expected_duration_s": self.expected_duration.total_seconds(),
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def require_manifest(self, manifest: SatelliteManifest) -> None:
        if manifest.command(self.kind) is None:
            raise ManifestError(f"command {self.kind!r} not in manifest for {manifest.satellite_id!r}")

    def apply(self, status: SatelliteStatus) -> SatelliteStatus:
        """Return the status after a confirmed success. Must be pure: no I/O, clock, or network."""
        raise NotImplementedError(f"{type(self).__name__} must implement apply()")


class ChargeSat(Task):
    kind = "charge_sat"
    is_maneuver = False
    expected_duration = timedelta(minutes=5)
    required_parameters = frozenset({"target_mode"})
    allowed_parameters = frozenset({"target_mode"})
    parameter_types = {"target_mode": (str,)}

    def apply(self, status: SatelliteStatus) -> SatelliteStatus:
        return replace(status, mode=str(self.parameters["target_mode"]))


TASK_RESULT_STATUSES = frozenset({"executed", "queued", "failed", "denied", "held", "expired", "unconfirmed"})


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True)
class TaskResult:
    command_id: str
    task_kind: str
    satellite_id: str
    status: str
    version: int | None = None
    failure_report: object | None = None
    ist_key: tuple[str, str] | None = None
    simulation_id: str | None = None
    stale_plan: bool = False

    def __post_init__(self) -> None:
        for name in ("command_id", "task_kind", "satellite_id"):
            if not _is_text(getattr(self, name)):
                raise ValueError(f"{name} must be non-empty text")
        if self.status not in TASK_RESULT_STATUSES:
            raise ValueError(f"unknown task result status: {self.status!r}")
        if self.version is not None and (
            isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 0
        ):
            raise ValueError("version must be None or a non-negative int")
        if not isinstance(self.stale_plan, bool):
            raise ValueError("stale_plan must be bool")
        if self.ist_key is not None and not (
            isinstance(self.ist_key, tuple) and len(self.ist_key) == 2 and all(_is_text(part) for part in self.ist_key)
        ):
            raise ValueError("ist_key must be None or a tuple of two non-empty strings")
        if self.simulation_id is not None and not _is_text(self.simulation_id):
            raise ValueError("simulation_id must be None or non-empty text")
