"""Scripted fake agent for the local evaluation sandbox.

It replays a fixed list of tool calls, so a run needs no model, no network and
no credentials. It is a test double, not a Strands ``Model`` implementation.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .harness import SandboxContext


def _reject_constant(name: str) -> None:
    raise ValueError(f"script contains {name}, which a transcript cannot record")


@dataclass(frozen=True)
class ScriptedCall:
    tool: str
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ScriptedModel:
    """Calls each scripted tool in order and returns the tool results."""

    calls: Sequence[ScriptedCall] = ()

    def __call__(self, ctx: SandboxContext) -> list[Any]:
        return [ctx.call_tool(call.tool, **dict(call.args)) for call in self.calls]

    def to_json(self) -> str:
        return json.dumps(
            [{"tool": call.tool, "args": dict(call.args)} for call in self.calls],
            sort_keys=True,
            allow_nan=False,
        )

    @classmethod
    def from_json(cls, text: str) -> ScriptedModel:
        raw = json.loads(text, parse_constant=_reject_constant)
        if not isinstance(raw, list):
            raise ValueError("script must be a JSON list")
        calls = []
        for item in raw:
            if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
                raise ValueError("each scripted call needs a string 'tool'")
            args = item.get("args", {})
            if not isinstance(args, dict):
                raise ValueError("scripted call 'args' must be an object")
            calls.append(ScriptedCall(item["tool"], args))
        return cls(tuple(calls))
