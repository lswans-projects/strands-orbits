"""The ``strands-orbits`` command.

    strands-orbits chat --launch-director agent.py --msg "reserve the best Ohio pass tomorrow ..."
    strands-orbits chat                                    # interactive, default director
    strands-orbits plan --region -84.9,38.4,-80.5,42.0     # real windows, no model, no reservation
    strands-orbits init-director agent.py                  # write a director template

Reserving a contact always waits for you to type a one-time code on the terminal (/dev/tty).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .chat import _model
from .director import TEMPLATE, DirectorError, compose_agent, load_director, make_context
from .errors import OrbitsError
from .groundstation import GroundStationSettings, Region, build_tasker


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="strands-orbits", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    chat = sub.add_parser("chat", help="talk to Strands Orbits (one message with --msg, or interactive)")
    chat.add_argument("--launch-director", metavar="FILE", help="a launch director .py file (trusted code)")
    chat.add_argument("--msg", metavar="TEXT", help="send one message, print the answer, exit")
    chat.add_argument(
        "--model-id", metavar="ID", help="Bedrock model id (default: ORBITS_MODEL_ID or the Strands default)"
    )
    plan = sub.add_parser("plan", help="list real windows that should see a region (read-only, no model)")
    plan.add_argument("--region", required=True, metavar="W,S,E,N", help="degrees, west,south,east,north")
    plan.add_argument("--hours", type=float, default=24.0)
    plan.add_argument("--min-coverage", type=float, default=0.5)
    init = sub.add_parser("init-director", help="write a launch director template")
    init.add_argument("path", nargs="?", default="agent.py")
    return parser


def _settings() -> GroundStationSettings:
    settings = GroundStationSettings.from_env()
    if not settings.live:
        raise OrbitsError("live Ground Station tasking is off; set ORBITS_GS_LIVE=true")
    return settings


def _cmd_plan(args: argparse.Namespace, out: Any) -> int:
    settings = _settings()
    region = Region.from_json("[" + args.region + "]")
    tasker = build_tasker(settings)
    found = tasker.plan(region, hours=args.hours, min_coverage=args.min_coverage)
    print(json.dumps({"count": len(found), "candidates": [c.as_dict() for c in found]}, indent=2), file=out)
    return 0


def _cmd_init(args: argparse.Namespace, out: Any) -> int:
    target = Path(args.path)
    if target.exists():
        raise DirectorError(f"{target} already exists; choose another name")
    target.write_text(TEMPLATE, encoding="utf-8")
    print(f"Wrote {target}. It is trusted code: read it before you run it.", file=out)
    return 0


def _cmd_chat(args: argparse.Namespace, out: Any) -> int:
    settings = _settings()
    director = load_director(args.launch_director) if args.launch_director else None
    tasker = build_tasker(settings)
    model = _model()
    if args.model_id:
        from strands.models import BedrockModel

        model = BedrockModel(model_id=args.model_id)
    ctx = make_context(settings, tasker, model=model, geonemo_mcp_url=os.environ.get("ORBITS_GS_GEONEMO_MCP_URL", ""))
    agent = compose_agent(director, ctx)
    if args.msg:
        agent(args.msg)
        return 0
    print("Strands Orbits. Real downlink contacts need your approval here. Ctrl-D to quit.", file=out)
    while True:
        try:
            line = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print(file=out)
            return 0
        if line:
            agent(line)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handlers = {"chat": _cmd_chat, "plan": _cmd_plan, "init-director": _cmd_init}
    try:
        return handlers[args.command](args, sys.stdout)
    except (OrbitsError, ValueError) as exc:
        print(f"strands-orbits: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
