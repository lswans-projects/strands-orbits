"""The interactive session: splash, prompt, slash commands, and one line per thing the agent does.

It works like kiro-cli or Claude Code: type a request, watch the tools the agent calls, answer an approval
prompt on this terminal. Slash commands are handled here and never reach the model.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from typing import Any

from strands import Agent

from .. import features
from ..output_rules import with_output_rules
from .activity import Activity
from .console import Console, SessionInfo

SIM_PROMPT = with_output_rules(
    """You are Strands Orbits in simulation mode. You can describe, observe and plan passes for simulated
satellites with the orbits_sim tool. Nothing here touches AWS or a real satellite, and you cannot command a satellite.
Report model, age, and error range as key=value pairs. Do not invent results.
"""
)

HELP = (
    ("/help", "show this list"),
    ("/features", "which optional features are on, and what each costs"),
    ("/tools", "the tools the agent can call"),
    ("/verbose", "show or hide the full result of every tool call"),
    ("/new", "forget this conversation and start a new policy session"),
    ("/clear", "clear the screen"),
    ("/quit", "leave (Ctrl-D works too)"),
)


def attach(agent: Any, console: Console) -> Activity:
    """Make the agent's work visible. Reads events only; it cannot change what the agent does."""
    activity = Activity(console)
    agent.hooks.add_hook(activity)
    agent.callback_handler = activity.callback
    return activity


def sim_agent(model: Any, norad_id: int = 43013, extra_tools: list[Any] | None = None) -> Agent:
    """A simulation-only agent: SGP4 on a fresh public orbit record. No AWS, no reservation path."""
    from ..fetcher import FeedFetcher
    from ..groundstation import replace_name
    from ..simulation import Simulation

    url = f"https://celestrak.org/NORAD/elements/gp.php?CATNR={norad_id}&FORMAT=2le"
    record = next(iter(FeedFetcher().fetch(url).records), None)
    if record is None:
        raise RuntimeError("no orbit record was returned for the satellite")
    name = f"NORAD-{norad_id}"
    sim = Simulation("sgp4", max_tle_age_hours=96.0)
    sim.add_satellite(name, replace_name(record, name))
    prompt = SIM_PROMPT
    names = {getattr(item, "tool_name", "") for item in extra_tools or []}
    if "geonemo_visuals" in names:
        prompt += (
            "\n- To list GeoNeMo pictures, call geonemo_visuals. Do not repeat the list."
            "\n- Call geonemo_open only after the user picks one, with its collection and record id."
        )
    if "skyfi_quote" in names:
        prompt += "\n- To task a commercial satellite, call skyfi_quote, then skyfi_order only if the user accepts."
    return Agent(model=model, tools=[sim.tool, *list(extra_tools or [])], system_prompt=prompt, callback_handler=None)


def friendly_error(exc: BaseException) -> str:
    """Say what went wrong and what to do, in one line."""
    name, text = type(exc).__name__, str(exc)
    if "botocore[crt]" in text:
        return "Your AWS sign-in needs one more package. Run: pip install 'botocore[crt]'"
    if name in {"NoCredentialsError", "NoRegionError", "PartialCredentialsError"}:
        return f"{name}: no usable AWS credentials or Region. Set AWS_PROFILE and AWS_REGION, then try again."
    if "AccessDenied" in text or "not authorized" in text.lower():
        return "AWS refused the call. Your profile may lack Bedrock model access or the permission this action needs."
    if "ResourceNotFound" in text or "model identifier is invalid" in text.lower():
        return "The model was not found in this Region. Set ORBITS_MODEL_ID to a model you can use."
    return f"{name}: {text}"[:300]


def feature_lines() -> list[str]:
    enabled = features.load_enabled()
    return [f"{f.id:<15} {features.status_label(f, enabled):<10} {f.cost}" for f in features.FEATURES]


def handle_command(line: str, agent: Any, console: Console, new_task: Callable[[], None] | None) -> bool:
    """Run a slash command. Returns True to leave the session."""
    command = line.split()[0].lower()
    if command in {"/quit", "/exit", "/q"}:
        return True
    if command == "/help":
        console.write()
        for name, text in HELP:
            console.write(f"  {console.theme.green(f'{name:<10}')} {console.theme.muted(text)}")
        console.write()
    elif command == "/features":
        for row in feature_lines():
            console.write("  " + row)
        console.write(console.theme.muted("\n  Change them with: strands-orbits setup"))
        console.write()
    elif command == "/tools":
        names = sorted(getattr(agent, "tool_names", []) or [])
        console.write("  " + (", ".join(names) if names else "none"))
        console.write()
    elif command == "/verbose":
        console.verbose = not console.verbose
        console.note(f"  Full tool results: {'on' if console.verbose else 'off'}")
    elif command == "/new":
        with contextlib.suppress(AttributeError):
            agent.messages.clear()
        if new_task:
            new_task()
        console.note("  Started a new conversation.")
    elif command == "/clear":
        console.out.write("\x1b[2J\x1b[H")
    else:
        console.error(f"Unknown command {command}. Type /help.")
    return False


def run_once(agent: Any, console: Console, message: str, new_task: Callable[[], None] | None = None) -> int:
    """Send one message and show the work. Returns 0 on success, 1 if the agent failed."""
    if new_task:
        new_task()
    try:
        agent(message)
    except KeyboardInterrupt:
        console.note("Interrupted.")
        return 130
    except Exception as exc:
        console.error(friendly_error(exc))
        return 1
    finally:
        console.end_turn()
    return 0


def run(
    agent: Any,
    console: Console,
    info: SessionInfo,
    *,
    new_task: Callable[[], None] | None = None,
    animate: bool | None = None,
) -> int:
    """The interactive loop."""
    console.splash(info, animate=animate)
    console.welcome()
    if os.environ.get("TERM", "") != "dumb":
        with contextlib.suppress(ImportError):
            import readline  # noqa: F401  (line editing and history for input())
    while True:
        try:
            line = input(console.prompt_text()).strip()
        except EOFError:
            console.write()
            return 0
        except KeyboardInterrupt:
            console.write()
            console.note("Press Ctrl-D or type /quit to leave.")
            continue
        if not line:
            continue
        if line.startswith("/"):
            if handle_command(line, agent, console, new_task):
                return 0
            continue
        console.user_turn()
        run_once(agent, console, line, new_task)
