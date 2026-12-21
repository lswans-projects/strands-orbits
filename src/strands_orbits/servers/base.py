"""Shared pieces of the three Strands Orbits MCP servers (tasking, geoprocessing, orchestration).

Each server is a separate process with its own tools, so an agent or a policy can allow one and not another.
Rules every server follows:

- It never fails to start because AWS or GeoNeMo is missing. A tool that needs them answers
  ``{"status": "unavailable", "reason": ...}`` and says what to set.
- A refusal is a result, not a crash: ``{"status": "denied" | "error", "reason": ...}``.
- Every tool carries MCP annotations: read-only, writes, or spends money. Clients and Greenlight can key on them.
- HTTP serving binds to 127.0.0.1 only.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from typing import Any

from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[attr-defined, no-redef, unused-ignore]

from ..errors import OrbitsError

LOOPBACK = "127.0.0.1"


def _hints(**flags: bool) -> ToolAnnotations:
    """Build the annotations by their wire names, which both mcp 1.x and 2.x accept."""
    return ToolAnnotations.model_validate(flags)


#: Looks something up. Changes nothing.
READ = _hints(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
#: Changes data in a store the person owns. Safe to repeat.
WRITE = _hints(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
#: Can spend money or book something real. Needs a person's approval first.
SPENDS = _hints(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
#: Looks something up on the public internet.
READ_WEB = _hints(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)


def make_server(name: str, instructions: str) -> Any:
    return MCPServer(name, instructions=instructions)


def unavailable(reason: str) -> dict[str, Any]:
    return {"status": "unavailable", "reason": reason}


def safe(function: Callable[..., Any]) -> Callable[..., Any]:
    """Turn the package's own refusals into results the agent can read, instead of a protocol error."""

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except OrbitsError as exc:
            return {"status": "denied", "reason": str(exc)}
        except ValueError as exc:
            return {"status": "error", "reason": str(exc)}

    return wrapper


def serve(server: Any, *, http_port: int | None = None) -> None:
    """Run over stdio (the default for an agent that starts the server), or over HTTP on loopback."""
    if http_port is None:
        server.run()
        return
    if not 1024 <= http_port <= 65535:
        raise ValueError("the HTTP port must be between 1024 and 65535")
    if hasattr(server, "run_streamable_http_async"):
        asyncio.run(server.run_streamable_http_async(host=LOOPBACK, port=http_port))
    else:  # mcp 1.x
        server.settings.host, server.settings.port = LOOPBACK, http_port
        server.run("streamable-http")


async def call(server: Any, name: str, arguments: dict[str, Any] | None = None) -> Any:
    """Call a tool in-process and return what it returned. For tests and for chaining servers in one process."""
    import json

    result = await server.call_tool(name, arguments or {})
    content = getattr(result, "content", None)
    if content is None and isinstance(result, tuple):  # mcp 1.x returns (content, structured)
        content = result[0]
    elif content is None:
        content = result
    text = next((c.text for c in content if getattr(c, "type", "") == "text"), "")
    try:
        return json.loads(text)
    except ValueError:
        return text
