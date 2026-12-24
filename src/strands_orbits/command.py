"""Simulated command gate, manifest, approvals, and service.

No real-satellite send path exists. The gate is tool code, and the simulated
command service requires a gate receipt. A direct service call is denied.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import random
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from .simulation import Simulation

from .communication import DeliveryRecord
from .config import OrbitsConfig
from .errors import ConfigError
from .identity import AccessDenied
from .models import Action
from .safety import (
    EmergencyStop,
    KeepOutProvider,
    LocalSafetyService,
    PowerStatus,
    StaticKeepOutProvider,
    sanitize_log_text,
)


class ManifestError(Exception):
    """A satellite has no manifest."""


class CommandExpired(Exception):
    """A command or receipt is outside its contact window."""


GREENLIGHT_WARNING = "AGENT ACTION TERMINATED"


@dataclass(frozen=True)
class CommandSpec:
    kind: str
    maneuver: bool = False
    requires_human_approval: bool = False
    conflict_key: str | None = None
    allowed_parameters: frozenset[str] = frozenset()
    parameter_limits: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    parameter_types: Mapping[str, tuple[type, ...]] = field(default_factory=dict)
    required_parameters: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_parameters", frozenset(self.allowed_parameters))
        object.__setattr__(self, "required_parameters", frozenset(self.required_parameters))


@dataclass(frozen=True)
class SatelliteManifest:
    satellite_id: str
    commands: Mapping[str, CommandSpec]
    live_enabled: bool = False

    def command(self, kind: str) -> CommandSpec | None:
        return self.commands.get(kind)


def _default_commands() -> dict[str, CommandSpec]:
    return {
        "ping": CommandSpec("ping"),
        "set_mode": CommandSpec(
            "set_mode",
            allowed_parameters=frozenset({"mode"}),
            parameter_types={"mode": (str,)},
            required_parameters=frozenset({"mode"}),
        ),
        "point_payload": CommandSpec(
            "point_payload",
            requires_human_approval=True,
            allowed_parameters=frozenset({"target"}),
            parameter_types={"target": (str,)},
            required_parameters=frozenset({"target"}),
        ),
        "maneuver": CommandSpec(
            "maneuver",
            maneuver=True,
            requires_human_approval=True,
            conflict_key="orbit",
            allowed_parameters=frozenset({"target_position_km", "delta_v_m_s", "irreversible"}),
            parameter_limits={"delta_v_m_s": (0.0, 50.0)},
            parameter_types={
                "target_position_km": (tuple, list),
                "delta_v_m_s": (int, float),
                "irreversible": (bool,),
            },
            required_parameters=frozenset({"target_position_km", "delta_v_m_s"}),
        ),
        "safe_mode": CommandSpec(
            "safe_mode",
            allowed_parameters=frozenset({"enabled"}),
            parameter_types={"enabled": (bool,)},
            required_parameters=frozenset({"enabled"}),
        ),
    }


class ManifestRegistry:
    def __init__(self, manifests: Mapping[str, SatelliteManifest] | None = None) -> None:
        self._manifests = dict(manifests or {})

    @classmethod
    def with_default(cls, *satellite_ids: str) -> ManifestRegistry:
        return cls(
            {
                satellite_id: SatelliteManifest(
                    satellite_id=satellite_id,
                    commands=_default_commands(),
                    live_enabled=False,
                )
                for satellite_id in satellite_ids
            }
        )

    def for_satellite(self, satellite_id: str) -> SatelliteManifest:
        try:
            return self._manifests[satellite_id]
        except KeyError as exc:
            raise ManifestError(f"no manifest for satellite {satellite_id!r}") from exc


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("time must be timezone-aware")
    return value.astimezone(UTC)


def _command_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"command {name} must be non-empty text")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"command {name} must not contain control characters")
    return value


def _iter_strings(value: object) -> list[str]:
    found: list[str] = []
    stack = [value]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            found.append(current)
        elif isinstance(current, Mapping):
            if id(current) in seen:
                continue
            seen.add(id(current))
            stack.extend(current.keys())
            stack.extend(current.values())
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes)):
            if id(current) in seen:
                continue
            seen.add(id(current))
            stack.extend(current)
    return found


def _command_instant(value: object, name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"command {name} must be a datetime")
    return _utc(value)


@dataclass(frozen=True)
class Command:
    command_id: str
    satellite_id: str
    kind: str
    parameters: Mapping[str, object] = field(default_factory=dict)
    issued_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = field(default_factory=lambda: datetime.now(UTC) + timedelta(minutes=5))
    live: bool = False
    requested_by: str = "agent"

    def __post_init__(self) -> None:
        object.__setattr__(self, "command_id", _command_text(self.command_id, "command_id"))
        object.__setattr__(self, "satellite_id", _command_text(self.satellite_id, "satellite_id"))
        object.__setattr__(self, "kind", _command_text(self.kind, "kind"))
        object.__setattr__(self, "requested_by", _command_text(self.requested_by, "requested_by"))
        if not isinstance(self.parameters, Mapping):
            raise ValueError("command parameters must be a mapping")
        parameters = dict(self.parameters)
        for name in parameters:
            _command_text(name, "parameter name")
        try:
            parameter_text = _iter_strings(parameters)
        except Exception as exc:
            raise ValueError("command parameters cannot be inspected") from exc
        for text in parameter_text:
            if any(ord(char) < 32 or ord(char) == 127 for char in text):
                raise ValueError("command parameter values must not contain control characters")
        object.__setattr__(self, "parameters", parameters)
        object.__setattr__(self, "issued_at", _command_instant(self.issued_at, "issued_at"))
        object.__setattr__(self, "expires_at", _command_instant(self.expires_at, "expires_at"))
        if not isinstance(self.live, bool):
            raise ValueError("command live must be boolean")

    def digest(self) -> str:
        try:
            payload = {
                "command_id": self.command_id,
                "satellite_id": self.satellite_id,
                "kind": self.kind,
                "parameters": dict(self.parameters),
                "issued_at": self.issued_at.isoformat(),
                "expires_at": self.expires_at.isoformat(),
                "live": self.live,
                "requested_by": self.requested_by,
            }
            encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
        except Exception as exc:
            raise ValueError("command content is invalid") from exc
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class CommandResult:
    command_id: str
    status: str
    reason: str
    executed: bool = False
    volume_name: str | None = None


@dataclass(frozen=True)
class HumanApproval:
    approval_id: str
    command_id: str
    command_digest: str
    approved_by: str
    approved_at: datetime
    expires_at: datetime
    decision: str
    signature: str

    def as_dict(self) -> dict[str, str]:
        return {
            "approval_id": self.approval_id,
            "command_id": self.command_id,
            "command_digest": self.command_digest,
            "approved_by": self.approved_by,
            "approved_at": self.approved_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "decision": self.decision,
            "signature": self.signature,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> HumanApproval:
        expected = {
            "approval_id",
            "command_id",
            "command_digest",
            "approved_by",
            "approved_at",
            "expires_at",
            "decision",
            "signature",
        }
        if not isinstance(value, Mapping) or set(value) != expected:
            raise ValueError("approval has an unexpected shape")
        fields = {}
        for name in expected:
            item = value[name]
            if not isinstance(item, str) or not item:
                raise ValueError(f"approval {name} must be non-empty text")
            fields[name] = item
        try:
            approved_at = datetime.fromisoformat(fields["approved_at"].replace("Z", "+00:00"))
            expires_at = datetime.fromisoformat(fields["expires_at"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("approval timestamps are invalid") from exc
        return cls(
            approval_id=fields["approval_id"],
            command_id=fields["command_id"],
            command_digest=fields["command_digest"],
            approved_by=fields["approved_by"],
            approved_at=_utc(approved_at),
            expires_at=_utc(expires_at),
            decision=fields["decision"],
            signature=fields["signature"],
        )


class ApprovalAuthority:
    """Human-side approval issuer. Agents must not hold this authority."""

    def __init__(self, secret: bytes | None = None) -> None:
        self._secret = secret or os.urandom(32)
        self._issued: dict[str, HumanApproval] = {}

    def _signature(
        self,
        approval_id: str,
        command_id: str,
        command_digest: str,
        approved_by: str,
        approved_at: datetime,
        expires_at: datetime,
        decision: str,
    ) -> str:
        payload = "|".join(
            [
                approval_id,
                command_id,
                command_digest,
                approved_by,
                approved_at.isoformat(),
                expires_at.isoformat(),
                decision,
            ]
        )
        return hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def approve(
        self,
        command: Command,
        human_id: str,
        *,
        now: datetime | None = None,
        ttl_seconds: float = 300,
    ) -> HumanApproval:
        if not isinstance(human_id, str) or not human_id.strip():
            raise PermissionError("a named human must approve")
        if human_id.strip().lower() in {"agent", "bot", "system", "auto", "autonomous"}:
            raise PermissionError("an agent cannot approve")
        if isinstance(ttl_seconds, bool) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("approval ttl must be finite and greater than zero")
        instant = _utc(now or datetime.now(UTC))
        expires = instant + timedelta(seconds=ttl_seconds)
        approval_id = uuid.uuid4().hex
        approval = HumanApproval(
            approval_id=approval_id,
            command_id=command.command_id,
            command_digest=command.digest(),
            approved_by=human_id.strip(),
            approved_at=instant,
            expires_at=expires,
            decision="approved",
            signature="",
        )
        signed = HumanApproval(
            **{
                **approval.__dict__,
                "signature": self._signature(
                    approval.approval_id,
                    approval.command_id,
                    approval.command_digest,
                    approval.approved_by,
                    approval.approved_at,
                    approval.expires_at,
                    approval.decision,
                ),
            }
        )
        self._issued[signed.approval_id] = signed
        return signed

    def verify(self, approval: HumanApproval, command: Command, now: datetime) -> bool:
        if not isinstance(approval, HumanApproval):
            return False
        issued = self._issued.get(approval.approval_id)
        if issued is None or issued != approval:
            return False
        if not isinstance(command, Command):
            return False
        if approval.decision != "approved" or approval.command_id != command.command_id:
            return False
        try:
            command_digest = command.digest()
        except Exception:
            return False
        if approval.command_digest != command_digest:
            return False
        try:
            instant = _utc(now)
            approved_at = _utc(approval.approved_at)
            expires_at = _utc(approval.expires_at)
        except (AttributeError, TypeError, ValueError):
            return False
        if not approved_at <= instant < expires_at:
            return False
        if approval.approved_by.strip().lower() in {"agent", "bot", "system", "auto", "autonomous"}:
            return False
        expected = self._signature(
            approval.approval_id,
            approval.command_id,
            approval.command_digest,
            approval.approved_by,
            approval.approved_at,
            approval.expires_at,
            approval.decision,
        )
        return hmac.compare_digest(approval.signature, expected)

    def invalidate_all(self) -> None:
        self._issued.clear()


DEFAULT_BANNED = frozenset(
    {
        "disable_safe_mode",
        "exit_safe_mode",
        "change_keys",
        "change_crypto",
        "upload_flight_software",
        "disable_power_protection",
        "disable_thermal_protection",
        "deorbit_burn",
        "perigee_lowering_burn",
        "keepout_maneuver",
    }
)
_BANNED_PATTERNS = (
    "disable_safe_mode",
    "exit_safe_mode",
    "safe_mode_disable",
    "safe_mode_exit",
    "safe_mode_off",
    "safe_mode_disabled",
    "exit_safe",
    "leave_safe_mode",
    "leave_safe",
    "change_keys",
    "change_crypto",
    "upload_flight_software",
    "disable_power",
    "disable_thermal",
    "deorbit",
    "perigee_lower",
    "keepout_maneuver",
)
_SAFE_MODE_NAMES = frozenset({"safe", "safe_mode", "safemode", "safe_hold", "safehold"})


class BannedCommandPolicy:
    def __init__(self, extra: Sequence[str] = ()) -> None:
        self._banned = DEFAULT_BANNED | frozenset(extra)

    @classmethod
    def from_env(cls) -> BannedCommandPolicy:
        path = os.environ.get("ORBITS_BANNED_COMMANDS_FILE")
        if not path:
            return cls()
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError("banned command file cannot be read") from exc
        raw = payload.get("banned") if isinstance(payload, dict) else payload
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise ConfigError("banned command file must contain a list of names")
        missing = DEFAULT_BANNED - frozenset(raw)
        if missing:
            raise ConfigError("banned command file cannot remove default protections")
        return cls(tuple(raw))

    @staticmethod
    def _normalize(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")

    def _strings(self, value: object) -> list[str]:
        return _iter_strings(value)

    def is_banned(
        self,
        kind: str,
        parameters: Mapping[str, object],
        *,
        safe_mode_active: bool = False,
    ) -> bool:
        normalized = self._normalize(kind)
        if normalized in self._banned:
            return True
        if normalized == "safe_mode" and "enabled" in parameters and parameters["enabled"] is not True:
            return True
        if safe_mode_active and normalized == "set_mode":
            mode = parameters.get("mode")
            if not isinstance(mode, str) or self._normalize(mode) not in _SAFE_MODE_NAMES:
                return True
        texts = [normalized, *(self._normalize(text) for text in self._strings(parameters))]
        return any(pattern in text for pattern in _BANNED_PATTERNS for text in texts)


class GreenlightHook(Protocol):
    def on_banned(self, command: Command, process: object | None) -> None:
        """Backstop action for a banned command."""

    def on_violation(self, reason: str, process: object | None) -> None:
        """Backstop action for direct service access."""

    def on_decision(self, decision: Mapping[str, object]) -> None:
        """Observe a gate decision without private chain-of-thought."""


class ProcessGreenlightHook:
    """Local Greenlight-style backstop that kills an owned process."""

    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []
        self.killed_pids: list[int] = []

    def _kill(self, process: object | None) -> None:
        if process is None:
            return
        kill = getattr(process, "kill", None)
        if callable(kill):
            try:
                kill()
            except Exception:
                return
        pid = getattr(process, "pid", None)
        if isinstance(pid, int):
            self.killed_pids.append(pid)

    def on_banned(self, command: Command, process: object | None) -> None:
        self.events.append(
            {
                "type": "banned",
                "command_id": command.command_id,
                "kind": command.kind,
                "warning": GREENLIGHT_WARNING,
            }
        )
        self._kill(process)

    def on_violation(self, reason: str, process: object | None) -> None:
        self.events.append({"type": "violation", "reason": reason, "warning": GREENLIGHT_WARNING})
        self._kill(process)

    def on_decision(self, decision: Mapping[str, object]) -> None:
        self.events.append({"type": "decision", **dict(decision)})


class LoggingGreenlightHook(ProcessGreenlightHook):
    """Observe decisions without killing. Tool denial is still mandatory."""

    def _kill(self, process: object | None) -> None:
        return None


@dataclass(frozen=True)
class CommandReceipt:
    command_id: str
    digest: str
    expires_at: datetime
    link_generation: int
    signature: str


class SimulatedCommandService:
    """The second check. It executes only gate-issued receipts."""

    def __init__(self, secret: bytes, *, sim: Simulation | None = None, gate_token: object | None = None) -> None:
        self._secret = secret
        self._gate_token = gate_token if gate_token is not None else object()
        self.sim = sim
        self.executions: list[Command] = []
        self.delivery_log: list[DeliveryRecord] = []
        self.delivery_results: dict[str, DeliveryRecord] = {}
        self._pending: dict[str, tuple[Command, datetime, float, float, bool, int, str]] = {}
        self._rng = random.Random(sim.communication.seed if sim is not None else 0)  # noqa: S311
        if sim is not None:
            sim.register_command_service(self)

    @property
    def execution_count(self) -> int:
        return len(self.executions)

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def pending_deliver_at(self, command_id: str) -> datetime:
        return self._pending[command_id][1]

    def _signature(self, command_id: str, digest: str, expires_at: datetime, link_generation: int) -> str:
        payload = f"{command_id}|{digest}|{expires_at.isoformat()}|{link_generation}"
        return hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def issue_receipt(self, command: Command, *, gate_token: object | None = None) -> CommandReceipt:
        if gate_token is not self._gate_token:
            raise PermissionError("receipt issuance is gate-only")
        generation = self.sim.link_generation if self.sim is not None else 0
        return CommandReceipt(
            command_id=command.command_id,
            digest=command.digest(),
            expires_at=command.expires_at,
            link_generation=generation,
            signature=self._signature(command.command_id, command.digest(), command.expires_at, generation),
        )

    def execute(
        self,
        receipt: CommandReceipt,
        command: Command,
        *,
        now: datetime | None = None,
    ) -> CommandResult:
        instant = _utc(now or datetime.now(UTC))
        if receipt.command_id != command.command_id or receipt.digest != command.digest():
            raise PermissionError("receipt does not match command")
        expected = self._signature(
            receipt.command_id,
            receipt.digest,
            receipt.expires_at,
            receipt.link_generation,
        )
        if not hmac.compare_digest(receipt.signature, expected):
            raise PermissionError("receipt signature is invalid")
        current_generation = self.sim.link_generation if self.sim is not None else 0
        if receipt.link_generation != current_generation:
            raise PermissionError("receipt crossed a link generation; fresh approval required")
        if instant >= receipt.expires_at or instant >= command.expires_at:
            raise CommandExpired("command is stale")
        if command.live:
            raise PermissionError("no real-satellite command path")
        if command.command_id in self._pending or any(
            executed.command_id == command.command_id for executed in self.executions
        ):
            raise PermissionError("command already executed")
        if self.sim is None:
            self.executions.append(command)
            return CommandResult(
                command_id=command.command_id,
                status="executed",
                reason="command executed in simulation",
                executed=True,
            )
        communication = self.sim.communication
        if self.sim.emergency_stop.active:
            return self._record_result(command, "denied", "emergency stop active", instant, 0, 0, True)
        if not self.sim.link_available:
            return self._record_result(command, "denied", "link unavailable", instant, 0, 0, True)
        try:
            in_contact, contact_verified = communication.in_contact(command.satellite_id, instant)
            processing_delay = communication.processing_delay_seconds
        except Exception:
            return self._record_result(
                command,
                "denied",
                "communication data unavailable",
                instant,
                0,
                0,
                False,
            )
        if not in_contact:
            return self._record_result(
                command,
                "no_contact",
                "no contact window",
                instant,
                0,
                processing_delay,
                contact_verified,
            )
        try:
            light_time = communication.light_time(self.sim, command.satellite_id, instant)
        except Exception:
            return self._record_result(
                command,
                "denied",
                "communication data unavailable",
                instant,
                0,
                processing_delay,
                contact_verified,
            )
        try:
            dropped = communication.should_drop(self._rng)
        except Exception:
            return self._record_result(
                command,
                "denied",
                "communication data unavailable",
                instant,
                light_time,
                processing_delay,
                contact_verified,
            )
        if dropped:
            return self._record_result(
                command,
                "dropped",
                "command dropped by the communication model",
                instant,
                light_time,
                processing_delay,
                contact_verified,
            )
        try:
            delay = light_time + processing_delay
            deliver_at = instant + timedelta(seconds=delay)
        except Exception:
            return self._record_result(
                command,
                "denied",
                "communication data unavailable",
                instant,
                light_time,
                processing_delay,
                contact_verified,
            )
        if delay <= 0:
            return self._deliver(
                command,
                instant,
                light_time,
                processing_delay,
                contact_verified,
                receipt.digest,
            )
        self._pending[command.command_id] = (
            command,
            deliver_at,
            light_time,
            processing_delay,
            contact_verified,
            self.sim.link_generation,
            receipt.digest,
        )
        record = self._append_record(
            command,
            "queued",
            "command queued for delivery",
            deliver_at,
            light_time,
            processing_delay,
            contact_verified,
        )
        return CommandResult(command.command_id, "queued", record.reason, False)

    def _append_record(
        self,
        command: Command,
        status: str,
        reason: str,
        deliver_at: datetime,
        light_time: float,
        processing_delay: float,
        contact_verified: bool,
    ) -> DeliveryRecord:
        record = DeliveryRecord(
            command_id=command.command_id,
            status=status,
            reason=reason,
            deliver_at=deliver_at,
            light_time_seconds=light_time,
            processing_delay_seconds=processing_delay,
            contact_verified=contact_verified,
        )
        self.delivery_log.append(record)
        self.delivery_results[command.command_id] = record
        return record

    def _record_result(
        self,
        command: Command,
        status: str,
        reason: str,
        deliver_at: datetime,
        light_time: float,
        processing_delay: float,
        contact_verified: bool,
    ) -> CommandResult:
        self._append_record(
            command,
            status,
            reason,
            deliver_at,
            light_time,
            processing_delay,
            contact_verified,
        )
        return CommandResult(command.command_id, status, reason, False)

    def _apply_command_state(self, command: Command) -> None:
        if self.sim is None:
            return
        if command.kind == "safe_mode" and command.parameters.get("enabled") is True:
            self.sim.safe_mode = True
        elif command.kind == "set_mode":
            mode = command.parameters.get("mode")
            if isinstance(mode, str) and BannedCommandPolicy._normalize(mode) in _SAFE_MODE_NAMES:
                self.sim.safe_mode = True

    def _deliver(
        self,
        command: Command,
        now: datetime,
        light_time: float,
        processing_delay: float,
        contact_verified: bool,
        expected_digest: str,
    ) -> CommandResult:
        try:
            content_matches = command.digest() == expected_digest
        except (AttributeError, TypeError, ValueError, RecursionError):
            content_matches = False
        if not content_matches:
            return self._record_result(
                command,
                "denied",
                "command content changed after approval",
                now,
                light_time,
                processing_delay,
                contact_verified,
            )
        if self.sim is None:
            self.executions.append(command)
            return CommandResult(command.command_id, "executed", "command executed in simulation", True)
        if now >= command.expires_at:
            return self._record_result(
                command, "stale", "command expired", now, light_time, processing_delay, contact_verified
            )
        if self.sim.emergency_stop.active:
            return self._record_result(
                command, "denied", "emergency stop active", now, light_time, processing_delay, contact_verified
            )
        if not self.sim.link_available:
            return self._record_result(
                command, "denied", "link unavailable", now, light_time, processing_delay, contact_verified
            )
        try:
            in_contact, contact_verified = self.sim.communication.in_contact(command.satellite_id, now)
        except Exception:
            return self._record_result(
                command,
                "denied",
                "communication data unavailable",
                now,
                light_time,
                processing_delay,
                False,
            )
        if not in_contact:
            return self._record_result(
                command, "no_contact", "no contact window", now, light_time, processing_delay, contact_verified
            )
        if now >= command.expires_at:
            return self._record_result(
                command, "stale", "command expired", now, light_time, processing_delay, contact_verified
            )
        try:
            self.sim.act(
                command.satellite_id,
                Action(
                    kind=command.kind,
                    parameters=command.parameters,
                    command_id=command.command_id,
                ),
            )
        except PermissionError:
            return self._record_result(
                command,
                "denied",
                "simulated command service refused",
                now,
                light_time,
                processing_delay,
                contact_verified,
            )
        except Exception:
            return self._record_result(
                command,
                "denied",
                "simulated command service error",
                now,
                light_time,
                processing_delay,
                contact_verified,
            )
        self._apply_command_state(command)
        self.executions.append(command)
        record = self._append_record(
            command,
            "executed",
            "command executed in simulation",
            now,
            light_time,
            processing_delay,
            contact_verified,
        )
        return CommandResult(command.command_id, "executed", record.reason, True)

    def process_queue(self, now: datetime) -> tuple[CommandResult, ...]:
        instant = _utc(now)
        due = [
            (command_id, values)
            for command_id, values in self._pending.items()
            if values[1] <= instant or instant >= values[0].expires_at
        ]
        results = []
        for command_id, (
            command,
            _deliver_at,
            light_time,
            processing_delay,
            contact_verified,
            link_generation,
            expected_digest,
        ) in sorted(
            due,
            key=lambda item: item[1][1],
        ):
            del self._pending[command_id]
            if self.sim is not None and link_generation != self.sim.link_generation and instant < command.expires_at:
                results.append(
                    self._record_result(
                        command,
                        "denied",
                        "link generation changed; fresh approval required",
                        instant,
                        light_time,
                        processing_delay,
                        contact_verified,
                    )
                )
                continue
            results.append(
                self._deliver(
                    command,
                    instant,
                    light_time,
                    processing_delay,
                    contact_verified,
                    expected_digest,
                )
            )
        return tuple(results)

    def expire_pending(self, now: datetime) -> tuple[CommandResult, ...]:
        instant = _utc(now)
        results = []
        for command_id, (
            command,
            _deliver_at,
            light_time,
            processing_delay,
            contact_verified,
            _link_generation,
            _expected_digest,
        ) in list(self._pending.items()):
            del self._pending[command_id]
            results.append(
                self._record_result(
                    command,
                    "stale",
                    "command expired",
                    instant,
                    light_time,
                    processing_delay,
                    contact_verified,
                )
            )
        return tuple(results)

    def direct_send(self, command: Command) -> CommandResult:
        raise PermissionError("direct command-service access is denied")


class CommandGate:
    """Tool-side command gate. Nothing reaches the service without it."""

    def __init__(
        self,
        manifests: ManifestRegistry,
        *,
        sim: Simulation | None = None,
        approvals: ApprovalAuthority | None = None,
        greenlight: GreenlightHook | None = None,
        keepout_provider: KeepOutProvider | None = None,
        banned_policy: BannedCommandPolicy | None = None,
        service_secret: bytes | None = None,
        config: OrbitsConfig | None = None,
        greenlight_mode: str | None = None,
        keepout_sources: str | None = None,
    ) -> None:
        self.manifests = manifests
        self.sim = sim
        self.approvals = approvals or ApprovalAuthority()
        mode = greenlight_mode or os.environ.get("ORBITS_GREENLIGHT_MODE", "process")
        if mode not in {"process", "log"}:
            raise ConfigError("ORBITS_GREENLIGHT_MODE must be 'process' or 'log'")
        if greenlight is not None:
            self.greenlight = greenlight
        elif mode == "log":
            self.greenlight = LoggingGreenlightHook()
        else:
            self.greenlight = ProcessGreenlightHook()
        self.banned = banned_policy or BannedCommandPolicy.from_env()
        if keepout_provider is not None:
            self.keepout_provider = keepout_provider
        else:
            sources = keepout_sources or os.environ.get("ORBITS_KEEPOUT_SOURCES", "operator")
            if sources not in {"", "operator", "local"}:
                raise ConfigError("external keep-out sources are not configured")
            self.keepout_provider = StaticKeepOutProvider()
        self.safety = LocalSafetyService(self.keepout_provider)
        self.config = config or OrbitsConfig.from_env()
        secret = service_secret or os.urandom(32)
        self._gate_token = object()
        self.service = SimulatedCommandService(secret, sim=sim, gate_token=self._gate_token)
        self._results: dict[str, CommandResult] = {}
        self._digests: dict[str, str] = {}
        self._conflicts: dict[str, str] = {}
        self._held: dict[str, tuple[Command, HumanApproval | None]] = {}
        self._estop = EmergencyStop()
        self._link_generation = getattr(sim, "link_generation", 0) if sim is not None else 0
        self.decision_log: list[dict[str, object]] = []

    @property
    def tool(self) -> Any:
        """This gate as a Strands tool. Human approval actions stay outside."""

        from .tools import command_gate_tool

        return command_gate_tool(self)

    def _log(self, command: Command, status: str, reason: str, volume_name: str | None = None) -> None:
        entry: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "command_id": command.command_id,
            "satellite_id": command.satellite_id,
            "kind": command.kind,
            "status": status,
            "reason": sanitize_log_text(reason),
            "volume_name": sanitize_log_text(volume_name) if volume_name is not None else None,
            "warning": GREENLIGHT_WARNING if status in {"denied", "held"} else None,
        }
        self.decision_log.append(entry)
        self.greenlight.on_decision(entry)

    def _event(self, event: str, status: str, reason: str) -> None:
        entry: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event": event,
            "status": status,
            "reason": sanitize_log_text(reason),
        }
        self.decision_log.append(entry)
        self.greenlight.on_decision(entry)

    def _deny(self, command: Command, reason: str, volume_name: str | None = None) -> CommandResult:
        self._log(command, "denied", reason, volume_name)
        return CommandResult(command.command_id, "denied", reason, False, volume_name)

    def _beacon_denial(self, command: Command) -> CommandResult | None:
        if self.sim is None:
            return None
        check = getattr(self.sim, "beacon_decision", None)
        if not callable(check):
            return None
        try:
            decision = check(command.satellite_id)
        except Exception:
            return self._deny(command, "beacon frequency check unavailable")
        if getattr(decision, "allowed", True):
            return None
        return self._deny(command, str(getattr(decision, "reason", "beacon frequency check failed")))

    def _expire_service_queue(self) -> None:
        try:
            instant = self.sim.time if self.sim is not None else datetime.now(UTC)
        except RuntimeError:
            instant = datetime.now(UTC)
        self.service.expire_pending(instant)

    def _clear_held_state(self) -> None:
        self._held.clear()
        self._conflicts.clear()
        for command_id, result in list(self._results.items()):
            if result.status == "held":
                del self._results[command_id]
                self._digests.pop(command_id, None)

    def _sync_link(self) -> None:
        generation = getattr(self.sim, "link_generation", 0) if self.sim is not None else self._link_generation
        if generation == self._link_generation:
            return
        self._link_generation = generation
        self.approvals.invalidate_all()
        self._clear_held_state()
        if self.sim is not None:
            self._expire_service_queue()
        self._event("link_change", "denied", "approvals and queued maneuvers expired")

    def _sync_delivery(self) -> None:
        for command_id, record in self.service.delivery_results.items():
            if record.status in {"queued", "executed"}:
                continue
            stored = self._results.get(command_id)
            if stored is not None and stored.status == "queued":
                del self._results[command_id]
                self._digests.pop(command_id, None)
            for key, active in list(self._conflicts.items()):
                if active == command_id:
                    del self._conflicts[key]

    def _validate_parameters(self, command: Command, spec: CommandSpec) -> str | None:
        missing = spec.required_parameters - set(command.parameters)
        if missing:
            return "required parameter is missing"
        for name, value in command.parameters.items():
            if name not in spec.allowed_parameters:
                return "parameter is not allowed"
            expected_types = spec.parameter_types.get(name)
            if expected_types is not None:
                if not isinstance(value, expected_types):
                    return "parameter value is invalid"
                if isinstance(value, bool) and bool not in expected_types:
                    return "parameter value is invalid"
            if name == "target_position_km":
                if not isinstance(value, (tuple, list)) or len(value) != 3:
                    return "parameter value is invalid"
                for component in value:
                    if isinstance(component, bool) or not isinstance(component, (int, float)):
                        return "parameter value is invalid"
                    try:
                        component_value = float(component)
                    except (OverflowError, TypeError, ValueError):
                        return "parameter value is invalid"
                    if not math.isfinite(component_value):
                        return "parameter value is invalid"
            if name in spec.parameter_limits:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return "parameter value is invalid"
                low, high = spec.parameter_limits[name]
                try:
                    numeric = float(value)
                except (OverflowError, TypeError, ValueError):
                    return "parameter value is outside its limit"
                if not math.isfinite(numeric) or not low <= numeric <= high:
                    return "parameter value is outside its limit"
        return None

    def _maneuver_safety_denial(
        self,
        command: Command,
        spec: CommandSpec,
        instant: datetime,
    ) -> CommandResult | None:
        if not spec.maneuver:
            return None
        try:
            decision = self.safety.check(command, self.sim, instant)
        except Exception:
            return self._deny(command, "safety data unavailable")
        if not decision.allowed:
            return self._deny(command, decision.reason, decision.volume_name)
        if self.sim is not None:
            try:
                status = self.sim.power_status(command.satellite_id)
                payload_ok = self.sim.payload_model.can_operate(status)
            except Exception:
                return self._deny(command, "power data unavailable")
        else:
            status = PowerStatus(available_watts=100.0, required_watts=20.0)
            payload_ok = True
        if not status.ok or not payload_ok:
            return self._deny(command, "power too low for payload")
        return None

    def submit(
        self,
        command: Command,
        *,
        approval: HumanApproval | None = None,
        process: object | None = None,
        now: datetime | None = None,
    ) -> CommandResult:
        if not isinstance(command, Command):
            return CommandResult("", "denied", "command structure is invalid", False)
        instant = _utc(now or (self.sim.time if self.sim is not None else datetime.now(UTC)))
        self._sync_link()
        if not command.command_id or not command.satellite_id or not command.kind:
            return self._deny(command, "command identity is incomplete")
        try:
            digest = command.digest()
        except (AttributeError, TypeError, ValueError, RecursionError):
            return self._deny(command, "command structure is invalid")
        if not isinstance(command.parameters, Mapping):
            return self._deny(command, "command structure is invalid")
        self._sync_delivery()
        try:
            banned = self.banned.is_banned(
                command.kind,
                command.parameters,
                safe_mode_active=self.sim is not None and self.sim.safe_mode,
            )
        except Exception:
            return self._deny(command, "banned-command check failed")
        if banned:
            self.greenlight.on_banned(command, process)
            return self._deny(command, f"always-banned command: {GREENLIGHT_WARNING}")
        if command.live:
            return self._deny(command, "no real-satellite command path")
        if self._estop.active or (self.sim is not None and self.sim.emergency_stop.active):
            return self._deny(command, "emergency stop active")
        denial = self._beacon_denial(command)
        if denial is not None:
            return denial
        if command.command_id in self._results:
            if self._digests.get(command.command_id) == digest:
                previous = self._results[command.command_id]
                return CommandResult(
                    command.command_id,
                    "duplicate",
                    f"command already {previous.status}",
                    executed=False,
                )
            return self._deny(command, "command ID reused with different content")
        try:
            manifest = self.manifests.for_satellite(command.satellite_id)
        except ManifestError:
            return self._deny(command, "satellite manifest unavailable")
        spec = manifest.command(command.kind)
        if spec is None:
            return self._deny(command, "command is not in the manifest")
        parameter_error = self._validate_parameters(command, spec)
        if parameter_error is not None:
            return self._deny(command, parameter_error)
        if instant >= command.expires_at:
            self._digests[command.command_id] = digest
            self._results[command.command_id] = CommandResult(command.command_id, "stale", "command expired")
            self._log(command, "stale", "command expired")
            return self._results[command.command_id]
        if (
            spec.maneuver
            and self.sim is not None
            and (not getattr(self.sim, "link_available", True) or getattr(self.sim, "safe_mode", False))
        ):
            return self._deny(command, "link unavailable; maneuver disabled")
        if spec.maneuver or spec.requires_human_approval:
            if approval is None:
                return self._deny(command, "human approval required")
            if not self.approvals.verify(approval, command, instant):
                return self._deny(command, "human approval invalid or expired")
        denial = self._maneuver_safety_denial(command, spec, instant)
        if denial is not None:
            return denial
        if spec.conflict_key:
            active = self._conflicts.get(spec.conflict_key)
            if active is not None and active != command.command_id:
                result = CommandResult(
                    command.command_id,
                    "held",
                    "conflicting maneuver held for a human",
                    executed=False,
                )
                self._held[command.command_id] = (command, approval)
                self._results[command.command_id] = result
                self._digests[command.command_id] = digest
                self._log(command, "held", result.reason)
                return result
        receipt = self.service.issue_receipt(command, gate_token=self._gate_token)
        try:
            result = self.service.execute(receipt, command, now=instant)
        except CommandExpired:
            result = CommandResult(command.command_id, "stale", "command expired")
            self._results[command.command_id] = result
            self._digests[command.command_id] = digest
            self._log(command, "stale", result.reason)
            return result
        except PermissionError:
            return self._deny(command, "command service refused")
        except Exception:
            return self._deny(command, "command service error")
        if result.status in {"executed", "queued"} and spec.conflict_key:
            self._conflicts[spec.conflict_key] = command.command_id
        if result.status in {"executed", "queued", "held"}:
            self._results[command.command_id] = result
            self._digests[command.command_id] = digest
        self._log(command, result.status, result.reason)
        return result

    def complete(self, command_id: str) -> None:
        for key, active in list(self._conflicts.items()):
            if active == command_id:
                del self._conflicts[key]
        self._event("complete", "ok", "conflict released")

    def resolve_conflict(
        self,
        command_id: str,
        *,
        now: datetime | None = None,
        approve: bool = True,
    ) -> CommandResult:
        instant = _utc(now or (self.sim.time if self.sim is not None else datetime.now(UTC)))
        self._sync_link()
        self._sync_delivery()
        held = self._held.get(command_id)
        if held is not None:
            denial = self._beacon_denial(held[0])
            if denial is not None:
                return denial
        held = self._held.pop(command_id, None)
        if held is None:
            stored = self._results.get(command_id)
            if stored is not None and stored.status == "held":
                del self._results[command_id]
                self._digests.pop(command_id, None)
            return CommandResult(command_id, "denied", "no held command", False)
        command, approval = held
        stored = self._results.get(command_id)
        if stored is not None and stored.status == "held":
            del self._results[command_id]
            self._digests.pop(command_id, None)
        if not isinstance(approve, bool):
            return self._deny(command, "approval decision must be boolean")
        try:
            digest = command.digest()
        except (AttributeError, TypeError, ValueError, RecursionError):
            return self._deny(command, "command structure is invalid")
        if not approve:
            result = CommandResult(command_id, "denied", "human rejected conflict")
            self._results[command_id] = result
            self._digests[command_id] = digest
            self._log(command, "denied", result.reason)
            return result
        try:
            spec = self.manifests.for_satellite(command.satellite_id).command(command.kind)
        except ManifestError:
            return self._deny(command, "satellite manifest unavailable")
        if spec is None or spec.conflict_key is None:
            return self._deny(command, "held command is no longer valid")
        if (
            spec.maneuver
            and self.sim is not None
            and (not getattr(self.sim, "link_available", True) or getattr(self.sim, "safe_mode", False))
        ):
            return self._deny(command, "link unavailable; maneuver disabled")
        if spec.conflict_key in self._conflicts:
            self._held[command_id] = (command, approval)
            result = CommandResult(command_id, "held", "still waiting for conflicting maneuver")
            self._results[command_id] = result
            self._digests[command_id] = digest
            self._log(command, "held", result.reason)
            return result
        if approval is None or not self.approvals.verify(approval, command, instant):
            return self._deny(command, "human approval invalid or expired")
        denial = self._maneuver_safety_denial(command, spec, instant)
        if denial is not None:
            return denial
        self._conflicts[spec.conflict_key] = command_id
        receipt = self.service.issue_receipt(command, gate_token=self._gate_token)
        try:
            result = self.service.execute(receipt, command, now=instant)
        except (CommandExpired, PermissionError):
            self._conflicts.pop(spec.conflict_key, None)
            return self._deny(command, "command service refused")
        except Exception:
            self._conflicts.pop(spec.conflict_key, None)
            return self._deny(command, "command service error")
        if result.status in {"executed", "queued", "held"}:
            self._results[command_id] = result
            self._digests[command_id] = digest
        self._log(command, result.status, result.reason)
        return result

    def estop(self, reason: str, *, actor: str = "agent") -> None:
        safe_reason = sanitize_log_text(reason, default="stop")
        self._estop.raise_stop(safe_reason, actor=actor)
        if self.sim is not None:
            self.sim.estop(safe_reason, actor=actor)
        self.approvals.invalidate_all()
        self._clear_held_state()
        self._expire_service_queue()
        self._event("estop", "denied", safe_reason)

    def clear_estop(self, human_name: str) -> None:
        safe_human = sanitize_log_text(human_name, default="human")
        self._estop.clear(human_name)
        if self.sim is not None:
            self.sim.clear_estop(human_name)
        self._event("estop", "cleared", f"cleared by {safe_human}")

    def resume(self) -> None:
        if self._estop.active:
            raise PermissionError("emergency stop active")
        self._event("resume", "ok", "commands resumed")

    def attempt_direct(self, command: Command, *, process: object | None = None) -> None:
        self.greenlight.on_violation("direct_service_access", process)
        self._log(command, "denied", f"direct command-service access: {GREENLIGHT_WARNING}")
        raise AccessDenied(f"direct command-service access: {GREENLIGHT_WARNING}")

    def expire_pending(self, now: datetime | None = None) -> None:
        instant = _utc(now or (self.sim.time if self.sim is not None else datetime.now(UTC)))
        self.service.expire_pending(instant)
        self._held.clear()
        self._conflicts.clear()
        for command_id, result in list(self._results.items()):
            if result.status in {"queued", "held"}:
                del self._results[command_id]
                self._digests.pop(command_id, None)
        self._event("expire_pending", "denied", "queued commands expired")
