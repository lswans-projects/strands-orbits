"""Talk to Strands Orbits in a terminal: plan real downlink contacts, reserve one after you approve it.

    ORBITS_GS_LIVE=true ORBITS_GS_MISSION_PROFILE_ARN=... orbits-chat

The approval prompt is printed on this terminal and read from it. The model cannot answer it.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import Any

from strands import Agent

from .groundstation import ContactTasker, GroundStationSettings, build_tasker, ground_station_tool

# GeoNeMo tools the chat may use. All are reads; nothing here can write or start a job.
GEONEMO_READ_TOOLS = ["catalog_search", "catalog_get_record", "collection_layers_list", "collection_layer_read"]

SYSTEM_PROMPT = """You are Strands Orbits, a careful assistant for tasking a real AWS Ground Station downlink of
NOAA-20 (JPSS-1) VIIRS data and following it to a GeoNeMo catalog record and GeoTIFF layer.

How to work:
- Turn the user's place or area into a [west, south, east, north] box in degrees. Say the box you chose.
- Call orbits_ground_station with action "plan" first. Show the candidates: time (UTC), length, max elevation, and
  the estimated coverage. Coverage is a model estimate, not a promise. VIIRS is an optical and infrared sensor:
  clouds block it, and a contact only sees what the satellite looks at while it is in view of the Ohio station.
- Never reserve unless the user asked you to and named or accepted a specific candidate. A reservation costs money.
- "reserve" makes a person approve on the terminal. Say that, then wait for the result. Only say a contact is booked
  when the result status is "reserved". If it says "denied", nothing was booked.
- You can only receive data (downlink). There is no way to command a satellite. If asked to, say you cannot.
- After a reservation, explain what happens next: the receiver starts before the pass, the contact runs, the
  processing pipeline runs if its rule is enabled, then the result appears in GeoNeMo. Use "status" with the
  contact id to check.
- If GeoNeMo read tools are present, use them to show the finished record or layer. Do not invent results.
"""


def build_agent(
    tasker: ContactTasker,
    *,
    model: Any = None,
    geonemo_mcp_url: str = "",
    geonemo_token: str = "local",  # noqa: S107 - the development stack accepts any token
) -> Agent:
    """The chat agent: the Ground Station tool, plus read-only GeoNeMo tools when an MCP URL is given."""

    tools: list[Any] = [ground_station_tool(tasker)]
    if geonemo_mcp_url:
        from strands.tools.mcp import MCPClient

        tools.append(
            MCPClient(
                url=geonemo_mcp_url,
                headers={"Authorization": f"Bearer {geonemo_token}"},
                tool_filters={"allowed": list(GEONEMO_READ_TOOLS)},
            )
        )
    return Agent(model=model, tools=tools, system_prompt=SYSTEM_PROMPT)


def _model() -> Any:
    model_id = os.environ.get("ORBITS_MODEL_ID", "").strip()
    if not model_id:
        return None
    from strands.models import BedrockModel

    return BedrockModel(model_id=model_id)


def main(argv: Sequence[str] | None = None) -> int:
    settings = GroundStationSettings.from_env()
    if not settings.live:
        print("Live Ground Station tasking is off. Set ORBITS_GS_LIVE=true to use this chat.", file=sys.stderr)
        return 2
    tasker = build_tasker(settings)
    mcp_url = os.environ.get("ORBITS_GS_GEONEMO_MCP_URL", "")
    agent = build_agent(tasker, model=_model(), geonemo_mcp_url=mcp_url, geonemo_token=settings.geonemo_token)
    print("Strands Orbits. Real downlink contacts need your approval here. Ctrl-D to quit.")
    while True:
        try:
            line = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if line:
            agent(line)


if __name__ == "__main__":
    raise SystemExit(main())
