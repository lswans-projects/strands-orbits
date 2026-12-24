"""Show what the agent does: one line when a tool starts, one line when it ends, and the text it writes.

``Activity`` plugs into a Strands agent as a hook provider and a callback handler. It only reads events, so it
cannot change what the agent does. Tool results are shortened to one line; ``/verbose`` shows the full result.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry

from .console import Console

MAX_LINE = 110
# Actions that stop and wait for a person at the terminal.
_WAITS = {"reserve", "authorize"}
_FLOAT = re.compile(r"-?\d+\.\d{3,}")
_SKIP_ARGS = ("", None, 0, False)


def clip(text: str, limit: int = MAX_LINE) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def format_args(args: Mapping[str, Any]) -> str:
    """``action=plan region_json=[-84.9,38.4,-80.5,42.0]``: only the arguments that were actually set."""
    parts = []
    for key, value in args.items():
        if value in _SKIP_ARGS or (isinstance(value, float) and value in {24.0, 0.5}):
            continue
        shown = value if isinstance(value, str) else json.dumps(value)
        shown = _FLOAT.sub(lambda m: f"{float(m.group()):.2f}".rstrip("0").rstrip("."), shown)
        parts.append(f"{key.removesuffix('_json')}={shown}")
    return clip(" ".join(parts))


def result_data(result: Mapping[str, Any]) -> Any:
    """The useful part of a Strands tool result: the JSON the tool returned, or its text."""
    for item in result.get("content", []) or []:
        if "json" in item:
            return item["json"]
        if "text" in item:
            text = item["text"]
            try:
                return json.loads(text)
            except ValueError:
                try:  # Strands renders a returned dict as text with Python quotes
                    import ast

                    return ast.literal_eval(text)
                except (ValueError, SyntaxError):
                    return text
    return None


def summarize(args: Mapping[str, Any], data: Any) -> str:
    """One short line a person can read at a glance."""
    if not isinstance(data, Mapping):
        return clip(str(data)) if data not in (None, "") else "done"
    action = args.get("action")
    if "visuals" in data:
        rows = data.get("visuals") or []
        if not rows:
            return f"no visuals in the last {data.get('days', '')} days".replace("  ", " ").strip()
        lines = [f"{len(rows)} visuals. Reply with a number."]
        for item in rows[:12]:
            when = str(item.get("acquired_at") or "undated")[:16].replace("T", " ")
            lines.append(f"{item.get('n')}. {when}  {item.get('collection')}  {item.get('id')}")
        return "\n  ".join(lines)
    if data.get("status") == "opened" and data.get("url"):
        return clip(f"opened {data['url']}", 180)
    if action == "plan" or "candidates" in data:
        found = data.get("candidates") or []
        if not found:
            return "no passes found"
        best = found[0]
        line = (
            f"{len(found)} {'pass' if len(found) == 1 else 'passes'}. Best: {best.get('ground_station', '?')} "
            f"{str(best.get('start', ''))[5:16].replace('T', ' ')}Z, "
            f"{best.get('max_elevation_deg', '?')}° up, {float(best.get('estimated_region_coverage', 0)):.0%} coverage"
        )
        skipped = data.get("stations_not_queried")
        return clip(line + (f" (skipped: {', '.join(skipped)})" if skipped else ""), 140)
    if "authorized" in data:
        return "authorized by a person" if data["authorized"] else "no approval for this window"
    status = data.get("status")
    if status == "reserved":
        return clip(
            f"reserved {data.get('contact_id', '')} ({data.get('start', '')[11:16]}Z to {data.get('end', '')[11:16]}Z)",
            140,
        )
    if status in {"denied", "denied_by_gateway"}:
        return clip(f"denied: {data.get('reason') or data.get('detail') or 'no reason given'}")
    if status == "authorized":
        return "approved on this terminal"
    if status == "cancelled":
        return f"cancelled {data.get('contact_id', '')}"
    if "contact_status" in data:
        return clip(f"contact {data['contact_status']}")
    if status:
        return clip(f"status {status}")
    return clip(", ".join(sorted(map(str, data))[:6]))


class Activity(HookProvider):
    """Prints tool activity and streamed text to a ``Console``."""

    def __init__(self, console: Console) -> None:
        self.console = console

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.before)
        registry.add_callback(AfterToolCallEvent, self.after)

    def before(self, event: BeforeToolCallEvent) -> None:
        args = event.tool_use.get("input") or {}
        self.console.tool_start(
            str(event.tool_use.get("name", "tool")), format_args(args) if isinstance(args, Mapping) else ""
        )
        if isinstance(args, Mapping) and args.get("action") in _WAITS:
            self.console.waiting_for_person()

    def after(self, event: AfterToolCallEvent) -> None:
        args = event.tool_use.get("input") or {}
        if event.exception is not None:
            self.console.tool_end(clip(f"{type(event.exception).__name__}: {event.exception}"), False, event.duration)
            return
        result = event.result or {}
        data = result_data(result)
        ok = result.get("status") != "error"
        self.console.tool_end(summarize(args if isinstance(args, Mapping) else {}, data), ok, event.duration)
        if self.console.verbose and data is not None:
            self.console.detail(json.dumps(data, indent=2, default=str) if not isinstance(data, str) else data)

    def callback(self, **kwargs: Any) -> None:
        """The Strands callback handler: stream the model's words as they arrive."""
        text = kwargs.get("data")
        if isinstance(text, str):
            self.console.assistant_chunk(text)
