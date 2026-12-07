"""Safety primitives for simulated command handling."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


class StopClearDenied(PermissionError):
    """An agent or unnamed caller tried to clear an emergency stop."""


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def sanitize_log_text(value: object, *, default: str = "") -> str:
    if not isinstance(value, str):
        return default
    cleaned = "".join(char for char in value if ord(char) >= 32 and ord(char) != 127)
    return cleaned or default


@dataclass(frozen=True)
class StopEvent:
    action: str
    reason: str
    actor: str
    timestamp: datetime


class EmergencyStop:
    """A stop that only a named human can clear."""

    def __init__(self) -> None:
        self.active = False
        self.reason: str | None = None
        self.raised_by: str | None = None
        self.cleared_by: str | None = None
        self.history: list[StopEvent] = []

    def raise_stop(self, reason: str, *, actor: str = "agent") -> None:
        safe_reason = sanitize_log_text(reason, default="stop")
        safe_actor = sanitize_log_text(actor, default="agent")
        self.active = True
        self.reason = safe_reason
        self.raised_by = safe_actor
        self.cleared_by = None
        self.history.append(
            StopEvent(
                action="raised",
                reason=safe_reason,
                actor=safe_actor,
                timestamp=datetime.now(UTC),
            )
        )

    def clear(self, human_name: str) -> None:
        if not isinstance(human_name, str) or not human_name.strip():
            raise StopClearDenied("a named human must clear the stop")
        if human_name.strip().lower() in {"agent", "bot", "system", "auto", "autonomous"}:
            raise StopClearDenied("an agent cannot clear the stop")
        if not self.active:
            return
        self.active = False
        self.cleared_by = sanitize_log_text(human_name.strip(), default="human")
        self.history.append(
            StopEvent(
                action="cleared",
                reason=self.reason or "stop",
                actor=self.cleared_by,
                timestamp=datetime.now(UTC),
            )
        )


@dataclass(frozen=True)
class PowerStatus:
    available_watts: float
    required_watts: float

    @property
    def ok(self) -> bool:
        return self.available_watts >= self.required_watts


class PowerModel(Protocol):
    def status(self, satellite: object, sim: object) -> PowerStatus:
        """Return available and required power for one command."""


@dataclass(frozen=True)
class StaticPowerModel:
    available_watts: float
    required_watts: float = 20.0

    def status(self, satellite: object, sim: object) -> PowerStatus:
        return PowerStatus(available_watts=self.available_watts, required_watts=self.required_watts)


class PayloadModel(Protocol):
    def can_operate(self, status: PowerStatus) -> bool:
        """Return whether the payload can run at this power level."""


@dataclass(frozen=True)
class PayloadPowerModel:
    minimum_watts: float = 20.0

    def can_operate(self, status: PowerStatus) -> bool:
        return status.available_watts >= self.minimum_watts and status.ok


@dataclass(frozen=True)
class KeepOutVolume:
    name: str
    center_km: tuple[float, float, float]
    radius_km: float

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("keep-out volume needs a name")
        if len(self.center_km) != 3 or not all(_finite_number(value) for value in self.center_km):
            raise ValueError("keep-out center must be three finite numbers")
        if not _finite_number(self.radius_km) or float(self.radius_km) < 0:
            raise ValueError("keep-out radius must be finite and non-negative")

    def contains(self, position_km: Sequence[float]) -> bool:
        if len(position_km) != 3:
            return False
        return (
            math.sqrt(sum((float(a) - b) ** 2 for a, b in zip(position_km, self.center_km, strict=True)))
            <= self.radius_km
        )

    def intersects_segment(
        self,
        start_km: Sequence[float],
        end_km: Sequence[float],
    ) -> bool:
        if len(start_km) != 3 or len(end_km) != 3:
            return False
        start = tuple(float(value) for value in start_km)
        end = tuple(float(value) for value in end_km)
        direction = tuple(end[index] - start[index] for index in range(3))
        length_squared = sum(value * value for value in direction)
        if length_squared == 0:
            return self.contains(start)
        offset = tuple(self.center_km[index] - start[index] for index in range(3))
        fraction = sum(offset[index] * direction[index] for index in range(3)) / length_squared
        fraction = max(0.0, min(1.0, fraction))
        closest = tuple(start[index] + fraction * direction[index] for index in range(3))
        return self.contains(closest)


class KeepOutProvider(Protocol):
    def volumes_for(self, satellite_id: str, when: datetime) -> Sequence[KeepOutVolume]:
        """Return the current keep-out volumes for one satellite."""


@dataclass(frozen=True)
class StaticKeepOutProvider:
    volumes: tuple[KeepOutVolume, ...] = ()

    def volumes_for(self, satellite_id: str, when: datetime) -> Sequence[KeepOutVolume]:
        return self.volumes


class FailingKeepOutProvider:
    def volumes_for(self, satellite_id: str, when: datetime) -> Sequence[KeepOutVolume]:
        raise RuntimeError("keep-out source unavailable")


@dataclass(frozen=True)
class SafetyDecision:
    allowed: bool
    reason: str
    volume_name: str | None = None


class LocalSafetyService:
    """Check maneuver targets and paths against the configured volumes."""

    def __init__(self, provider: KeepOutProvider) -> None:
        self.provider = provider

    def check(self, command: object, sim: object | None, now: datetime) -> SafetyDecision:
        parameters = getattr(command, "parameters", {})
        satellite_id = getattr(command, "satellite_id", "")
        try:
            volumes = self.provider.volumes_for(satellite_id, now)
        except Exception:
            return SafetyDecision(False, "keep-out data unavailable")
        if volumes is None:
            return SafetyDecision(False, "keep-out data unavailable")
        if parameters.get("irreversible") is True:
            return SafetyDecision(False, "irreversible maneuver refused")
        target = parameters.get("target_position_km")
        if not isinstance(target, Sequence) or len(target) != 3:
            return SafetyDecision(False, "maneuver target position is missing")
        try:
            target_tuple = tuple(float(value) for value in target)
        except (OverflowError, TypeError, ValueError):
            return SafetyDecision(False, "maneuver target position is invalid")
        if not all(math.isfinite(value) for value in target_tuple):
            return SafetyDecision(False, "maneuver target position is invalid")
        current: tuple[float, float, float] | None = None
        if sim is not None:
            try:
                estimate = sim.observe(satellite_id, now)  # type: ignore[attr-defined]
                current = estimate.position_km
            except Exception:
                return SafetyDecision(False, "current position unavailable")
        for volume in volumes:
            if volume.contains(target_tuple) or (
                current is not None and volume.intersects_segment(current, target_tuple)
            ):
                return SafetyDecision(
                    False,
                    f"keep-out volume {volume.name} blocks the maneuver",
                    volume.name,
                )
        return SafetyDecision(True, "safety checks passed")
