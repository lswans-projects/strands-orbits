"""Talk to Strands Orbits in a terminal: plan real downlink contacts, reserve one after you approve it.

    ORBITS_GS_LIVE=true ORBITS_GS_MISSION_PROFILE_ARN=... orbits-chat

The approval prompt is printed on this terminal and read from it. The model cannot answer it.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from strands import Agent

from .gateway_client import select_tool
from .geonemo_client import GeoNemoClient
from .geonemo_mcp import attachments
from .groundstation import ContactTasker
from .output_rules import with_output_rules

SYSTEM_PROMPT = with_output_rules(
    """You are Strands Orbits, a careful assistant for tasking a real AWS Ground Station downlink of
NOAA-20 (JPSS-1) VIIRS data and following it to a GeoNeMo catalog record and GeoTIFF layer.

How to work:
- Use the tools; the terminal shows each call and a one-line result.
- Plan first with orbits_ground_station action "plan". Then suggest one candidate with `next: reserve <id>`.
- Never reserve unless the user asked you to and named or accepted a specific candidate.
  A reservation costs money and needs terminal approval.
- Only say a contact is booked when the result status is "reserved". If it is "denied", nothing was booked.
- You can only receive data (downlink). There is no way to command a satellite.
- After a reservation, use `done: contact <id> <window>` and `next: status <id>`.
- When GeoNeMo MCP is connected, use its tools. Do not invent records, layers, or pictures.
- Use geonemo_skill action "list", then "read", for a GeoNeMo skill.
- Use geonemo_media to inspect a record or save a preview. Open the path it returns.
- To list GeoNeMo pictures, call geonemo_visuals. The terminal prints them. Do not repeat the list.
- Call geonemo_open only after the user picks one visual, with that collection and record id.
- To task a commercial satellite, call skyfi_quote. Call skyfi_order only after the user accepts the price.
  The image lands in the pipeline bucket. The order waits for a code typed on the terminal.
"""
)


def build_agent(
    tasker: ContactTasker,
    *,
    model: Any = None,
    geonemo_mcp_url: str = "",
    geonemo_token: str = "local",  # noqa: S107 - the development stack accepts any token
    geonemo_client: GeoNemoClient | None = None,
) -> Agent:
    """The chat agent: the Ground Station tool, plus every GeoNeMo MCP tool when a URL is given."""

    tools: list[Any] = [select_tool(tasker)[0]]
    client, extra = attachments(mcp_url=geonemo_mcp_url, token=geonemo_token, api=geonemo_client)
    if client is not None:
        tools.append(client)
    tools.extend(extra)
    return Agent(model=model, tools=tools, system_prompt=SYSTEM_PROMPT)


def _model() -> Any:
    model_id = os.environ.get("ORBITS_MODEL_ID", "").strip()
    if not model_id:
        return None
    from strands.models import BedrockModel

    return BedrockModel(model_id=model_id)


def main(argv: Sequence[str] | None = None) -> int:
    """Kept for the ``orbits-chat`` command: the same as ``strands-orbits chat``."""

    from .cli import main as cli_main

    return cli_main(["chat", *(argv or [])])


if __name__ == "__main__":
    raise SystemExit(main())
