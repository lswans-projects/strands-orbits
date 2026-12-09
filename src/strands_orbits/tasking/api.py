"""Adapt command-gate results into task results without sending anything."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..command import Command, CommandResult, SimulatedCommandService
from .task import TaskResult

# stale, dropped, no_contact and duplicate wait on OD-055 and are deliberately unmapped.
_MAPPED_GATE_STATUSES = frozenset({"executed", "queued", "held", "denied"})


class UnmappedGateResult(ValueError):
    pass


@runtime_checkable
class TaskingAPI(Protocol):
    def adapt(self, command: Command, gate_result: CommandResult) -> TaskResult: ...


class SimulatedTaskingAPI:
    def __init__(self, service: SimulatedCommandService) -> None:
        self._service = service

    def adapt(self, command: Command, gate_result: CommandResult) -> TaskResult:
        if gate_result.status not in _MAPPED_GATE_STATUSES:
            raise UnmappedGateResult(f"gate status {gate_result.status!r} has no task result mapping")
        return TaskResult(
            command_id=gate_result.command_id,
            task_kind=command.kind,
            satellite_id=command.satellite_id,
            status=gate_result.status,
        )
