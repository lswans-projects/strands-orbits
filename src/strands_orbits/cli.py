"""The ``strands-orbits`` command.

    strands-orbits chat --launch-director agent.py --msg "reserve the best Ohio pass tomorrow ..."
    strands-orbits chat                                    # interactive, default director
    strands-orbits plan --region -84.9,38.4,-80.5,42.0     # real windows, no model, no reservation
    strands-orbits init-director agent.py                  # write a director template
    strands-orbits setup                                   # choose which optional features to turn on
    strands-orbits features                                # show what is on, what each costs, what is missing

Reserving a contact always waits for you to type a one-time code on the terminal (/dev/tty).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__, features
from .chat import _model
from .director import TEMPLATE, DirectorError, compose_agent, load_director, make_context
from .errors import OrbitsError
from .groundstation import GroundStationSettings, Region, build_tasker


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="strands-orbits", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command")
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
    setup = sub.add_parser("setup", help="choose which optional features to turn on (creates nothing in the cloud)")
    setup.add_argument("--enable", action="append", default=[], metavar="FEATURE")
    setup.add_argument("--disable", action="append", default=[], metavar="FEATURE")
    setup.add_argument("--yes", action="store_true", help="do not ask; apply --enable and --disable only")
    guard = sub.add_parser("greenlight", help="the optional Greenlight guard (builds a file; deploys nothing)")
    guard_sub = guard.add_subparsers(dest="greenlight_command", required=True)
    package = guard_sub.add_parser("package", help="write the Lambda zip for the Gateway tools")
    package.add_argument("--out", default="orbits-gateway-tools.zip", metavar="FILE")
    target = guard_sub.add_parser("target-config", help="print the Gateway target JSON for the Lambda")
    target.add_argument("--lambda-arn", required=True, metavar="ARN")
    listing = sub.add_parser("features", help="show optional features, their cost and what is missing")
    listing.add_argument("--json", action="store_true")
    return parser


def _settings() -> GroundStationSettings:
    if os.environ.get("ORBITS_GS_LIVE", "").strip().lower() not in {"1", "true", "yes"}:
        raise OrbitsError(
            "live Ground Station tasking is off. Turn it on with: strands-orbits setup --enable ground_station"
        )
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


def _live_on() -> bool:
    return os.environ.get("ORBITS_GS_LIVE", "").strip().lower() in {"1", "true", "yes"}


def _cmd_chat(args: argparse.Namespace, out: Any) -> int:
    from .tui import session as ui
    from .tui.console import Console, SessionInfo

    console = Console(out)
    model = _model()
    if args.model_id:
        from strands.models import BedrockModel

        model = BedrockModel(model_id=args.model_id)
    model_name = args.model_id or os.environ.get("ORBITS_MODEL_ID", "").strip() or "Strands default"
    new_task = None
    if _live_on():
        settings = _settings()
        director = load_director(args.launch_director) if args.launch_director else None
        tasker = build_tasker(settings)
        ctx = make_context(
            settings, tasker, model=model, geonemo_mcp_url=os.environ.get("ORBITS_GS_GEONEMO_MCP_URL", "")
        )
        agent = compose_agent(director, ctx)
        if ctx.gateway is not None:
            new_task = ctx.gateway.new_session
        info = SessionInfo(
            __version__,
            "live Ground Station",
            settings.stations,
            settings.region,
            guard=ctx.gateway is not None,
            model=model_name,
        )
    else:
        if args.launch_director:
            raise OrbitsError(
                "a launch director needs live Ground Station tasking. Turn it on with: "
                "strands-orbits setup --enable ground_station"
            )
        agent = ui.sim_agent(model)
        info = SessionInfo(__version__, "simulation (no AWS, no reservations)", model=model_name)
    ui.attach(agent, console)
    if args.msg:
        return ui.run_once(agent, console, args.msg, new_task)
    return ui.run(agent, console, info, new_task=new_task)


def _cmd_features(args: argparse.Namespace, out: Any) -> int:
    enabled = features.load_enabled()
    if args.json:
        rows = [
            {
                "id": f.id,
                "status": features.status_label(f, enabled),
                "cost": f.cost,
                "missing_packages": features.missing_packages(f),
                "extra": f.extra,
            }
            for f in features.FEATURES
        ]
        print(json.dumps(rows, indent=2), file=out)
        return 0
    for f in features.FEATURES:
        note = f" (install: pip install 'strands-orbits[{f.extra}]')" if features.missing_packages(f) else ""
        print(f"{f.id:<15} {features.status_label(f, enabled):<10} cost: {f.cost}{note}", file=out)
    print(f"\nChoices are stored in {features.config_path()}. Change them with: strands-orbits setup", file=out)
    return 0


def _ask(question: str, default: bool) -> bool:
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not answer else answer in {"y", "yes"}


def _cmd_setup(args: argparse.Namespace, out: Any) -> int:
    enabled = features.load_enabled()
    interactive = not args.yes and not args.enable and not args.disable
    if interactive:
        print(
            "Choose what to turn on. The free local core is always on. Nothing here creates cloud resources.\n",
            file=out,
        )
        for f in features.FEATURES:
            if f.always_on:
                continue
            print(f"{f.title}: {f.summary}\n  Cost: {f.cost}", file=out)
            if not f.available:
                print("  Not shipped yet.\n", file=out)
                continue
            if _ask("  Turn it on?", f.id in enabled):
                enabled.add(f.id)
            else:
                enabled.discard(f.id)
            print(file=out)
    for item in args.enable:
        enabled.add(features.get(item).id)
    for item in args.disable:
        feature = features.get(item)
        if feature.always_on:
            raise features.FeatureError(f"{feature.id} is the core and cannot be turned off")
        needed_by = features.dependents(feature.id, enabled - {feature.id})
        if needed_by:
            raise features.FeatureError(f"{feature.id} is needed by {', '.join(needed_by)}; turn those off first")
        enabled.discard(feature.id)
    resolved = features.resolve(enabled)
    for added in sorted(resolved - enabled):
        print(f"Also turning on {added}, which a chosen feature needs.", file=out)
    path = features.save_enabled(resolved)
    print(f"Saved to {path}.", file=out)
    hint = features.install_hint(resolved)
    if hint:
        print(f"Packages missing for your choices. Install them with:\n  {hint}", file=out)
    paid = [features.get(item).title for item in sorted(resolved) if features.get(item).paid]
    if paid:
        print("These can cost money once you use them: " + "; ".join(paid) + ".", file=out)
    print("No cloud resource was created.", file=out)
    return 0


_LAMBDA_ARN = re.compile(r"^arn:aws[a-z-]*:lambda:[a-z0-9-]+:\d{12}:function:[\w.-]{1,64}(:[\w$.-]+)?$")


def _cmd_greenlight(args: argparse.Namespace, out: Any) -> int:
    import zipfile

    if args.greenlight_command == "target-config":
        from .gateway_lambda import TOOL_SCHEMA

        if not _LAMBDA_ARN.match(args.lambda_arn):
            raise DirectorError("--lambda-arn must be a Lambda function ARN")
        config = {"mcp": {"lambda": {"lambdaArn": args.lambda_arn, "toolSchema": {"inlinePayload": TOOL_SCHEMA}}}}
        print(json.dumps(config, indent=2), file=out)
        return 0

    target = Path(args.out)
    if target.exists():
        raise DirectorError(f"{target} already exists; choose another name")
    here = Path(__file__).parent
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in ("gateway_lambda.py", "grants.py"):
            bundle.write(here / name, name)
    print(f"Wrote {target} (handler: gateway_lambda.handler). Nothing was uploaded or deployed.", file=out)
    return 0


def _first_run(out: Any) -> bool:
    """Offer the feature wizard once, on a person's first command. Never in scripts, pipes or CI."""
    if features.has_saved_choice() or os.environ.get("ORBITS_NO_PROMPT"):
        return False
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    print("Welcome to Strands Orbits. Pick the features you want. Press Enter to keep the default.\n", file=out)
    try:
        _cmd_setup(argparse.Namespace(enable=[], disable=[], yes=False), out)
    except (EOFError, KeyboardInterrupt):
        print("\nSetup skipped. Run strands-orbits setup any time.", file=out)
        return False
    print(file=out)
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:  # a bare `strands-orbits`: the wizard once, then the interactive session
        _first_run(sys.stdout)
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            parser.print_help()
            return 0
        args = argparse.Namespace(command="chat", launch_director=None, msg=None, model_id=None)
    elif args.command != "setup" and not getattr(args, "json", False):
        _first_run(sys.stdout)
    handlers = {
        "chat": _cmd_chat,
        "plan": _cmd_plan,
        "init-director": _cmd_init,
        "setup": _cmd_setup,
        "features": _cmd_features,
        "greenlight": _cmd_greenlight,
    }
    try:
        if args.command in {"chat", "plan"}:
            features.apply_environment()
        return handlers[args.command](args, sys.stdout)
    except (OrbitsError, ValueError) as exc:
        print(f"strands-orbits: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
