"""Strands tool surfaces for simulated satellite tasking.

These tools are simulation-only. Command submission goes through the command
gate; human approval and e-stop clearance are deliberately not exposed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from strands import tool

from .command import Command, HumanApproval
from .config import _boolean
from .identity import IdentityError
from .models import GroundStation, PassSearchResult

if TYPE_CHECKING:
    from .command import CommandGate
    from .identity import IdentityService
    from .simulation import Satellite, Simulation


def _instant(value: str, *, field: str) -> datetime:
    if not value:
        raise ValueError(f"{field} is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return parsed.astimezone(UTC)


def _optional_instant(value: str, *, field: str) -> datetime | None:
    return None if not value else _instant(value, field=field)


def _json_object(value: str, *, field: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field} must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{field} must be a JSON object")
    return parsed


def _passes(result: PassSearchResult) -> dict[str, object]:
    return {
        "satellite": result.satellite,
        "ground_station": result.ground_station,
        "model": result.model,
        "requested_step_seconds": result.requested_step_seconds,
        "effective_step_seconds": result.effective_step_seconds,
        "warning": result.warning,
        "passes": [
            {
                "start": item.start.isoformat(),
                "end": item.end.isoformat(),
                "max_elevation_deg": item.max_elevation_deg,
            }
            for item in result.passes
        ],
    }


def _satellite_tool_name(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "satellite"
    base = f"orbits_sat_{safe}"
    if safe == name and len(base) <= 64:
        return base
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{base[:55]}_{digest}"


def simulation_tool(sim: Simulation) -> Any:
    """Read and plan one simulation through a Strands tool."""

    @tool(
        name="orbits_sim",
        description=(
            "Simulation-only satellite inspection and planning. "
            "Actions: describe, observe, plan, find_passes. No real command path."
        ),
    )
    def sim_tool(
        action: str,
        satellite: str = "",
        when: str = "",
        latitude_deg: float = 0.0,
        longitude_deg: float = 0.0,
        elevation_m: float = 0.0,
        start: str = "",
        end: str = "",
        step_seconds: float = 60.0,
        elevation_mask_deg: float = 10.0,
    ) -> dict[str, object]:
        """Run one gate action.

        Args:
            token: The caller's signed identity token. Required for submit when the gate enforces identity.
        """
        if action == "describe":
            try:
                current: str | None = sim.time.isoformat()
            except RuntimeError:
                current = None
            return {
                "simulation_only": True,
                "real_command_paths": [],
                "backend": sim.backend_name,
                "time": current,
                "satellites": sorted(sim.satellites),
            }
        if action in {"observe", "plan"}:
            if not satellite:
                raise ValueError("satellite is required")
            instant = _optional_instant(when, field="when")
            estimate = sim.observe(satellite, instant) if action == "observe" else sim.plan(satellite, instant)
            return estimate.as_dict()
        if action == "find_passes":
            if not satellite:
                raise ValueError("satellite is required")
            station = GroundStation(
                name="AGENT-GROUND",
                latitude_deg=latitude_deg,
                longitude_deg=longitude_deg,
                elevation_m=elevation_m,
            )
            result = sim.find_passes(
                satellite,
                station,
                _instant(start, field="start"),
                _instant(end, field="end"),
                step_seconds=step_seconds,
                elevation_mask_deg=elevation_mask_deg,
            )
            return _passes(result)
        raise ValueError(f"unsupported simulation action {action!r}; command submission uses the gate tool")

    return sim_tool


def satellite_tool(satellite: Satellite) -> Any:
    """Read and plan one satellite through a Strands tool."""

    @tool(
        name=_satellite_tool_name(satellite.name),
        description=(
            f"Simulation-only tool for {satellite.name}. "
            "Actions: describe, observe, plan, find_passes. No command action is exposed."
        ),
    )
    def satellite_tool(
        action: str,
        when: str = "",
        latitude_deg: float = 0.0,
        longitude_deg: float = 0.0,
        elevation_m: float = 0.0,
        start: str = "",
        end: str = "",
        step_seconds: float = 60.0,
        elevation_mask_deg: float = 10.0,
    ) -> dict[str, object]:
        """Run one gate action.

        Args:
            token: The caller's signed identity token. Required for submit when the gate enforces identity.
        """
        if action == "describe":
            return {
                "satellite": satellite.name,
                "simulation_only": True,
                "real_command_paths": [],
            }
        if action in {"observe", "plan"}:
            instant = _optional_instant(when, field="when")
            estimate = satellite.observe(instant) if action == "observe" else satellite.sim.plan(satellite, instant)
            return estimate.as_dict()
        if action == "find_passes":
            station = GroundStation(
                name="AGENT-GROUND",
                latitude_deg=latitude_deg,
                longitude_deg=longitude_deg,
                elevation_m=elevation_m,
            )
            result = satellite.find_passes(
                station,
                _instant(start, field="start"),
                _instant(end, field="end"),
                step_seconds=step_seconds,
                elevation_mask_deg=elevation_mask_deg,
            )
            return _passes(result)
        raise ValueError(f"unsupported satellite action {action!r}; command submission uses the gate tool")

    return satellite_tool


def _name_key(name: str) -> str:
    folded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", name).casefold())
    return "".join(ch for ch in folded if not ch.isspace() and unicodedata.category(ch) not in {"Cf", "Mn"})


def command_gate_tool(gate: CommandGate, identity: IdentityService | None = None) -> Any:
    """Submit commands to the simulated gate without exposing human actions.

    With ``identity``, submit needs a verified token and ``requested_by`` is its subject.
    Without it, submit is denied when ``ORBITS_REQUIRE_IDENTITY`` is on.
    """

    @tool(
        name="orbits_command_gate",
        description=(
            "Submit commands to the simulation-only gate. "
            "Actions: describe, submit, estop. Submit takes the caller's identity token. "
            "Human approvals and e-stop clearance stay outside."
        ),
    )
    def gate_tool(
        action: str,
        command_id: str = "",
        satellite_id: str = "",
        kind: str = "",
        parameters_json: str = "{}",
        issued_at: str = "",
        expires_at: str = "",
        approval_json: str = "",
        reason: str = "",
        token: str = "",
    ) -> dict[str, object]:
        """Run one gate action.

        Args:
            token: The caller's signed identity token. Required for submit when the gate enforces identity.
        """
        if action == "describe":
            return {
                "simulation_only": True,
                "real_command_paths": [],
                "execution_count": gate.service.execution_count,
                "estop_active": gate._estop.active or (gate.sim is not None and gate.sim.emergency_stop.active),
            }
        if action == "estop":
            gate.estop(reason or "agent requested stop", actor="agent")
            return {"estop_active": True}
        if action != "submit":
            raise ValueError(f"unsupported gate action {action!r}")
        requested_by = "agent"
        denial = None
        if identity is None:
            if _boolean(os.environ, "ORBITS_REQUIRE_IDENTITY", False):
                denial = "identity service required"
        else:
            try:
                requested_by = identity.authorize(token).subject
            except IdentityError as exc:
                requested_by, denial = "unverified", f"identity denied: {exc}"
        if not command_id or not satellite_id or not kind:
            raise ValueError("command_id, satellite_id, and kind are required")
        parameters = _json_object(parameters_json, field="parameters_json")
        default_now = gate.sim.time if gate.sim is not None else datetime.now(UTC)
        issued = _optional_instant(issued_at, field="issued_at") or default_now
        expires = _optional_instant(expires_at, field="expires_at") or issued + timedelta(minutes=5)
        approval = None
        if approval_json:
            approval = HumanApproval.from_mapping(_json_object(approval_json, field="approval_json"))
            if denial is None and identity is not None and _name_key(approval.approved_by) == _name_key(requested_by):
                denial = "approver must differ from requester"
        command = Command(
            command_id=command_id,
            satellite_id=satellite_id,
            kind=kind,
            parameters=parameters,
            issued_at=issued,
            expires_at=expires,
            requested_by=requested_by,
        )
        result = gate._deny(command, denial) if denial else gate.submit(command, approval=approval)
        return {
            "command_id": result.command_id,
            "status": result.status,
            "reason": result.reason,
            "executed": result.executed,
            "volume_name": result.volume_name,
        }

    return gate_tool
