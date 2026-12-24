"""Connect the chat to a GeoNeMo MCP server you already run, and read its pictures over HTTP.

GeoNeMo is not installed here. The MCP URL must be loopback (an SSM port forward). No tool is filtered out:
the server decides what it offers. Skill text is an MCP resource on that same server, so it is a separate
read. Pictures are not an MCP tool; they come from the HTTP API.
"""

from __future__ import annotations

from typing import Any

from strands import tool

from .errors import ConfigError
from .geonemo_client import (
    GeoNemoClient,
    GeoNemoError,
    console_link,
    console_reachable,
    loopback,
    save_picture,
)

MAX_SKILLS = 200
MAX_SKILL_CHARS = 100_000


def mcp_client(url: str, token: str) -> Any:
    """A client for every tool the GeoNeMo MCP server offers. Nothing is connected until the agent starts."""
    if not loopback(url):
        raise ConfigError("the GeoNeMo MCP URL must be a loopback address (use an SSM port forward to the host)")
    from strands.tools.mcp import MCPClient

    return MCPClient(url=url, headers={"Authorization": "Bearer " + token})


def _pages(client: Any) -> list[Any]:
    found: list[Any] = []
    token = None
    while len(found) < MAX_SKILLS:
        page = client.list_resources_sync(token)
        found.extend(getattr(page, "resources", []) or [])
        token = getattr(page, "nextCursor", None)
        if not token:
            break
    return found[:MAX_SKILLS]


def _text(result: Any) -> str:
    parts: list[str] = []
    for item in getattr(result, "contents", []) or []:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            parts.append(text)
        else:
            parts.append(f"[binary {getattr(item, 'mimeType', '')}]")
    body = "\n".join(parts)
    if len(body) > MAX_SKILL_CHARS:
        raise GeoNemoError(f"that skill is longer than {MAX_SKILL_CHARS} characters")
    return body


def skill_tool(client: Any) -> Any:
    """List or read GeoNeMo skill resources. The MCP client must already be started by the agent."""

    @tool
    def geonemo_skill(action: str, uri: str = "") -> dict[str, Any]:
        """List GeoNeMo skills, or read one by the uri from the list. action is "list" or "read"."""
        try:
            if action == "list":
                resources = _pages(client)
                return {
                    "status": "ok",
                    "resources": [
                        {"name": str(getattr(item, "name", "")), "uri": str(getattr(item, "uri", ""))}
                        for item in resources
                    ],
                }
            if action == "read":
                if not uri or len(uri) > 4096:
                    raise GeoNemoError("read needs the skill uri from geonemo_skill action list")
                return {"status": "ok", "uri": uri, "text": _text(client.read_resource_sync(uri))}
            raise GeoNemoError('action must be "list" or "read"')
        except GeoNemoError as exc:
            return {"status": "denied", "reason": str(exc)}
        except Exception as exc:  # noqa: BLE001 - a stopped MCP session is a result, not a crash
            return {"status": "unavailable", "reason": f"GeoNeMo MCP is not connected ({type(exc).__name__})"}

    return geonemo_skill


def media_tool(client: GeoNemoClient) -> Any:
    """Save a GeoNeMo picture. The bytes stay in a file; the model only gets the path."""

    @tool
    def geonemo_media(
        action: str,
        collection: str,
        record_id: str,
        x: int = 0,
        y: int = 0,
        width: int = 512,
        height: int = 512,
        max_width: int = 768,
        max_height: int = 768,
    ) -> dict[str, Any]:
        """Look at a GeoNeMo record's picture. action is "inspect", "preview", or "window"."""
        try:
            if action == "inspect":
                return {"status": "ok", "inspection": client.inspect_media(collection, record_id)}
            if action == "preview":
                picture = client.preview(collection, record_id, max_width=max_width, max_height=max_height)
            elif action == "window":
                picture = client.georeferenced_window(collection, record_id, x=x, y=y, width=width, height=height)
            else:
                raise GeoNemoError('action must be "inspect", "preview", or "window"')
            path = save_picture(picture["content"], picture["media_type"], f"{collection}-{record_id}-{action}")
            return {
                "status": "ok",
                "path": str(path),
                "media_type": picture["media_type"],
                "bytes": len(picture["content"]),
            }
        except GeoNemoError as exc:
            return {"status": "denied", "reason": str(exc)}

    return geonemo_media


def visuals_tool(client: GeoNemoClient) -> Any:
    """The list the terminal prints. The model does not repeat it."""

    @tool
    def geonemo_visuals(days: int = 14) -> dict[str, Any]:
        """List GeoNeMo pictures acquired in the last days (14 is two weeks)."""
        try:
            rows = client.recent_visuals(days=days)
        except GeoNemoError as exc:
            return {"status": "denied", "reason": str(exc)}
        return {"status": "ok", "days": days, "visuals": [{"n": index, **row} for index, row in enumerate(rows, 1)]}

    return geonemo_visuals


def open_tool(client: GeoNemoClient, opener: Any = None) -> Any:
    """Open one record in the GeoNeMo console, in a browser tab. Only after the person picks it."""

    def launch(url: str) -> bool:
        if opener is not None:
            return bool(opener(url))
        import webbrowser

        return bool(webbrowser.open(url, new=2))

    @tool
    def geonemo_open(collection: str, record_id: str) -> dict[str, Any]:
        """Open one GeoNeMo record in a browser tab. Call it only after the person picks a visual."""
        try:
            client.record(collection, record_id)
            if not console_reachable():
                raise GeoNemoError(
                    "the GeoNeMo console is not reachable at "
                    + console_link(collection, record_id).split("/catalog", 1)[0]
                    + ". Forward port 3101, then pick the visual again."
                )
            url = console_link(collection, record_id)
            launch(url)
        except GeoNemoError as exc:
            return {"status": "denied", "reason": str(exc)}
        return {"status": "opened", "url": url, "collection": collection, "record_id": record_id}

    return geonemo_open


def chat_tools(env: Any = None) -> list[Any]:
    """GeoNeMo tools for the chat, live or simulated. Empty when no GeoNeMo URL is set."""
    import os

    source = os.environ if env is None else env
    api = GeoNemoClient.from_env(source)
    token = (source.get("ORBITS_GEONEMO_TOKEN") or source.get("ORBITS_GS_GEONEMO_TOKEN") or "local").strip()
    client, extra = attachments(mcp_url=(source.get("ORBITS_GS_GEONEMO_MCP_URL") or "").strip(), token=token, api=api)
    return ([client] if client is not None else []) + extra


def attachments(*, mcp_url: str = "", token: str = "local", api: GeoNemoClient | None = None) -> tuple[Any, list[Any]]:  # noqa: S107 - the development stack accepts any token
    """The MCP client (or None) and the extra tools: skills when MCP is set, pictures when the API is set."""
    client = mcp_client(mcp_url, token) if mcp_url else None
    extra: list[Any] = []
    if client is not None:
        extra.append(skill_tool(client))
    if api is not None:
        extra.append(media_tool(api))
        extra.append(visuals_tool(api))
        extra.append(open_tool(api))
    return client, extra
