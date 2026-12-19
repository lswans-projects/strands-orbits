"""Launch directors: the agent file a user writes and passes to ``strands-orbits chat --launch-director``.

A launch director file is trusted Python. It runs with your AWS credentials, like any script you run. The approval
prompt protects against what the *model* does, not against code you write. Read a director file before using it.

Contract (all optional):

    SYSTEM_PROMPT_EXTRA = "..."            # appended to the base prompt; the safety rules stay
    def tools(ctx) -> list: ...            # extra tools; or a module-level TOOLS = [...]
    def build(ctx) -> Agent: ...           # full control; you own the prompt and the tools
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from strands import Agent

from .chat import GEONEMO_READ_TOOLS, SYSTEM_PROMPT
from .errors import OrbitsError
from .gateway_client import select_tool
from .groundstation import ContactTasker, GroundStationSettings

MAX_DIRECTOR_BYTES = 256 * 1024
MAX_EXTRA_TOOLS = 20
GROUND_STATION_TOOL = "orbits_ground_station"

TEMPLATE = '''"""My launch director for Strands Orbits.

Run it:
    strands-orbits chat --launch-director agent.py --msg "reserve the best Ohio pass tomorrow and buffer the main highways of Ohio by 1 km"

This file is trusted code and runs with your AWS credentials. The base prompt and the human approval step stay
in force: you can add tools and instructions, you cannot make the model approve a reservation.
"""

from strands_orbits.highways import highway_buffer_tool  # needs: pip install "strands-orbits[geo]"

SYSTEM_PROMPT_EXTRA = """
You are my launch director for NOAA-20 / JPSS-1 VIIRS downlinks over Ohio and the Great Lakes.
- "Best pass" means the first candidate that plan returns: highest estimated coverage, then closest approach. Show me
  the candidate (time in UTC and in US Eastern, length, elevation, coverage) and then call reserve for it.
- Ask for the pipeline rule to be enabled only if I said I want the data processed automatically.
- When I ask for a highway buffer, call orbits_highway_buffer with the region you used for the pass. Default distance
  is 1000 m. Tell me the file it wrote and keep the OpenStreetMap attribution.
- If I mention a state, use a box that covers it. Ohio is about [-84.9, 38.4, -80.5, 42.0].
"""


def tools(ctx):
    return [
        highway_buffer_tool(
            geonemo_url=ctx.settings.geonemo_url,
            geonemo_token=ctx.settings.geonemo_token,
        )
    ]
'''  # noqa: E501 - the example command is one line on purpose


class DirectorError(OrbitsError):
    """A launch director file was refused or is malformed."""


@dataclass
class DirectorContext:
    """What a launch director file gets: the settings, the tools Orbits already built, and a model."""

    settings: GroundStationSettings
    tasker: ContactTasker
    ground_station_tool: Any
    geonemo_mcp: Any | None
    model: Any
    base_prompt: str = SYSTEM_PROMPT
    gateway: Any = None  # set when the Greenlight guard is on; the CLI starts a new policy session per task

    def default_tools(self) -> list[Any]:
        tools = [self.ground_station_tool]
        if self.geonemo_mcp is not None:
            tools.append(self.geonemo_mcp)
        return tools

    def agent(self, *, system_prompt: str | None = None, tools: list[Any] | None = None) -> Agent:
        """The standard agent. Pass extra tools or a prompt; the Ground Station tool is always included."""

        chosen = self.default_tools() + list(tools or [])
        return Agent(model=self.model, tools=chosen, system_prompt=system_prompt or self.base_prompt)


def load_director(path: str | Path) -> ModuleType:
    """Import a launch director file after basic checks. It still runs as you."""

    target = Path(path).expanduser()
    if target.suffix != ".py":
        raise DirectorError("a launch director must be a .py file")
    if target.is_symlink() or not target.is_file():
        raise DirectorError("a launch director must be a regular file (not a link or a folder)")
    if target.stat().st_size > MAX_DIRECTOR_BYTES:
        raise DirectorError(f"a launch director must be under {MAX_DIRECTOR_BYTES // 1024} KiB")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()[:12]
    name = f"orbits_director_{digest}"
    spec = importlib.util.spec_from_file_location(name, target)
    if spec is None or spec.loader is None:
        raise DirectorError("cannot load the launch director file")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(name, None)
        raise DirectorError(f"the launch director failed to load: {type(exc).__name__}: {exc}") from exc
    return module


def _extra_tools(module: ModuleType, ctx: DirectorContext) -> list[Any]:
    factory = getattr(module, "tools", None)
    extra = factory(ctx) if callable(factory) else getattr(module, "TOOLS", [])
    if not isinstance(extra, list | tuple):
        raise DirectorError("tools(ctx) / TOOLS must be a list")
    if len(extra) > MAX_EXTRA_TOOLS:
        raise DirectorError(f"a launch director may add at most {MAX_EXTRA_TOOLS} tools")
    for item in extra:
        name = getattr(item, "tool_name", None)
        if name == GROUND_STATION_TOOL:
            raise DirectorError("a launch director cannot replace the Ground Station tool")
    return list(extra)


def compose_agent(module: ModuleType | None, ctx: DirectorContext) -> Agent:
    """Build the agent: the default one, one extended by the file, or the file's own build(ctx)."""

    if module is None:
        return ctx.agent()
    builder = getattr(module, "build", None)
    if callable(builder):
        agent = builder(ctx)
        if not callable(agent):
            raise DirectorError("build(ctx) must return an agent")
        names = set(getattr(agent, "tool_names", []) or [])
        if GROUND_STATION_TOOL in names:
            return agent  # type: ignore[no-any-return]
        raise DirectorError("build(ctx) must include ctx.ground_station_tool; use ctx.agent() to get it")
    extra_prompt = getattr(module, "SYSTEM_PROMPT_EXTRA", "")
    if not isinstance(extra_prompt, str):
        raise DirectorError("SYSTEM_PROMPT_EXTRA must be text")
    prompt = ctx.base_prompt + (
        "\n\nDirector instructions:\n" + extra_prompt.strip() + "\n" if extra_prompt.strip() else ""
    )
    return ctx.agent(system_prompt=prompt, tools=_extra_tools(module, ctx))


def make_context(
    settings: GroundStationSettings, tasker: ContactTasker, *, model: Any = None, geonemo_mcp_url: str = ""
) -> DirectorContext:
    mcp = None
    if geonemo_mcp_url:
        from strands.tools.mcp import MCPClient

        mcp = MCPClient(
            url=geonemo_mcp_url,
            headers={"Authorization": f"Bearer {settings.geonemo_token}"},
            tool_filters={"allowed": list(GEONEMO_READ_TOOLS)},
        )
    tool_for_agent, gateway = select_tool(tasker)
    return DirectorContext(settings, tasker, tool_for_agent, mcp, model, gateway=gateway)
