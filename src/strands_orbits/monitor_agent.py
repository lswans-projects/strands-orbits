"""The agent that reads a monitor report. It follows the ``monitor_downlink`` skill and talks to the MCP servers.

The deterministic check (``monitor.run_check``) always runs first and always writes its result. The agent only adds
judgement: it looks deeper when the report is not clean and explains it. If the agent cannot start (no model access, no
network), the report still stands.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .errors import OrbitsError
from .monitor import MonitorPlan

SKILL = "monitor_downlink"
ORCHESTRATION_TOOLS = (
    "check_contact_complete",
    "check_processing",
    "list_products",
    "run_ledger",
    "monitor_check",
    "start_processing",
)
GEOPROCESSING_TOOLS = ("export_stac_item", "geonemo_status", "geonemo_search")


def skills_folder() -> Path:
    return Path(__file__).parent / "skills"


def skill_text(name: str = SKILL) -> str:
    path = skills_folder() / name / "SKILL.md"
    if not path.is_file():
        raise OrbitsError(f"no skill named {name!r}; available: {', '.join(skill_names()) or 'none'}")
    return path.read_text(encoding="utf-8")


def skill_names() -> list[str]:
    return (
        sorted(p.name for p in skills_folder().iterdir() if (p / "SKILL.md").is_file())
        if skills_folder().is_dir()
        else []
    )


def install_skill(name: str, destination: Path) -> Path:
    """Copy a skill folder to where an agent harness looks for skills (for example ``~/.kiro/skills``)."""
    source = skills_folder() / name
    if not (source / "SKILL.md").is_file():
        raise OrbitsError(f"no skill named {name!r}")
    target = destination.expanduser() / name
    if target.exists():
        raise OrbitsError(f"{target} already exists; remove it first")
    shutil.copytree(source, target)
    return target


def allowed_orchestration(plan: MonitorPlan) -> list[str]:
    """The agent may start processing only when a person allowed it for this contact."""
    return [t for t in ORCHESTRATION_TOOLS if t != "start_processing" or plan.auto_process]


def message_for(plan: MonitorPlan, phase: str, report: Mapping[str, Any]) -> str:
    return (
        f"The monitor woke for contact {plan.contact_id}, phase {phase}.\n"
        f"Plan: auto_process={str(plan.auto_process).lower()}"
        f"{' (approved by ' + plan.approved_by + ')' if plan.approved_by else ''}.\n"
        f"The deterministic check reported:\n{json.dumps(report, indent=2, default=str)}\n"
        "Follow the monitor_downlink skill for this phase and finish with a short summary."
    )


def _server_command(name: str) -> tuple[str, list[str], dict[str, str]]:
    keep = {k: v for k, v in os.environ.items() if k.startswith(("ORBITS_", "AWS_", "PATH", "HOME", "LANG"))}
    return sys.executable, ["-m", "strands_orbits.cli", "mcp", name], keep


def build_agent(plan: MonitorPlan, model: Any = None) -> tuple[Any, list[Any]]:
    """An agent wired to the orchestration and geoprocessing MCP servers. Returns it with the clients to close."""
    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client
    from strands import Agent
    from strands.tools.mcp import MCPClient

    clients = []
    for name, allowed in (
        ("orchestration", allowed_orchestration(plan)),
        ("geoprocessing", list(GEOPROCESSING_TOOLS)),
    ):
        command, args, env = _server_command(name)
        params = StdioServerParameters(command=command, args=args, env=env)

        def transport(p: Any = params) -> Any:
            return stdio_client(p)

        clients.append(MCPClient(transport, tool_filters={"allowed": allowed}))  # type: ignore[arg-type]
    prompt = skill_text()
    return Agent(model=model, tools=list(clients), system_prompt=prompt, callback_handler=None), clients


def run_agent(
    plan: MonitorPlan,
    phase: str,
    report: Mapping[str, Any],
    *,
    model: Any = None,
    factory: Callable[[MonitorPlan, Any], tuple[Any, list[Any]]] | None = None,
) -> str:
    """Give the report to the agent. Returns what it said. Raises if it cannot run; the caller keeps the report."""
    agent, clients = (factory or build_agent)(plan, model)
    opened: list[Any] = []
    try:
        for client in clients:
            client.__enter__()
            opened.append(client)
        answer = agent(message_for(plan, phase, report))
        return str(answer)
    finally:
        for client in reversed(opened):
            with contextlib.suppress(Exception):  # closing a server must not hide the answer
                client.__exit__(None, None, None)
