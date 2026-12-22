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
from dataclasses import asdict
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
    setup.add_argument("--aws-profile", metavar="PROFILE", help="AWS CLI profile the live features use")
    setup.add_argument("--region", metavar="REGION", help="AWS Region (default: us-east-2)")
    setup.add_argument("--mission-profile-arn", metavar="ARN", help="Ground Station mission profile")
    setup.add_argument("--receiver-instance-id", metavar="ID", help="receiver instance (with --scheduler-role-arn)")
    setup.add_argument("--scheduler-role-arn", metavar="ARN", help="EventBridge Scheduler role for the receiver")
    setup.add_argument("--scheduler-group", metavar="NAME", help="scheduler group")
    setup.add_argument("--pipeline-rule", metavar="NAME", help="EventBridge rule for the processing pipeline")
    setup.add_argument("--pipeline-state-machine-arn", metavar="ARN", help="Step Functions state machine")
    setup.add_argument("--geonemo-url", metavar="URL", help="loopback GeoNeMo URL")
    setup.add_argument("--gateway-url", metavar="URL", help="Greenlight AgentCore Gateway URL")
    setup.add_argument("--grants-table", metavar="NAME", help="Greenlight grants table")
    setup.add_argument("--approver-profile", metavar="PROFILE", help="profile that writes Greenlight grants")
    guard = sub.add_parser("greenlight", help="the optional Greenlight guard (builds a file; deploys nothing)")
    guard_sub = guard.add_subparsers(dest="greenlight_command", required=True)
    package = guard_sub.add_parser("package", help="write the Lambda zip for the Gateway tools")
    package.add_argument("--out", default="orbits-gateway-tools.zip", metavar="FILE")
    bucket = guard_sub.add_parser("create-bucket", help="create and secure the S3 bucket for the Lambda zip")
    bucket.add_argument("--bucket", required=True, metavar="NAME", help="new S3 bucket name")
    bucket.add_argument("--profile", metavar="PROFILE", help="AWS profile (default: saved approver/profile)")
    bucket.add_argument("--region", metavar="REGION", help="AWS Region (default: saved region or us-east-2)")
    target = guard_sub.add_parser("target-config", help="print the Gateway target JSON for the Lambda")
    target.add_argument("--lambda-arn", required=True, metavar="ARN")
    mcp = sub.add_parser("mcp", help="run one of the three MCP servers (tasking, geoprocessing, orchestration)")
    mcp.add_argument("server", choices=("tasking", "geoprocessing", "orchestration"))
    mcp.add_argument("--http", type=int, metavar="PORT", help="serve on 127.0.0.1:PORT instead of stdio")
    watch = sub.add_parser("monitor", help="watch a downlink: cron entries timed to the contact window")
    watch_sub = watch.add_subparsers(dest="monitor_command", required=True)
    w_install = watch_sub.add_parser("install", help="add cron entries for one contact")
    w_install.add_argument("--contact", required=True, metavar="CONTACT_ID")
    w_install.add_argument(
        "--auto-process", action="store_true", help="let it start processing for this contact (asks you)"
    )
    w_install.add_argument("--no-agent", action="store_true", help="run the plain check only; no agent")
    w_install.add_argument("--margin", type=int, default=5, metavar="MINUTES")
    w_run = watch_sub.add_parser("run", help="what each cron entry runs")
    w_run.add_argument("--contact", required=True, metavar="CONTACT_ID")
    w_run.add_argument("--phase", required=True, choices=("preflight", "capture", "settle"))
    w_run.add_argument("--no-agent", action="store_true")
    w_run.add_argument("--force", action="store_true", help="run even if it is not the time for this check")
    watch_sub.add_parser("list", help="monitors and their cron entries")
    w_cancel = watch_sub.add_parser("cancel", help="remove a monitor")
    w_cancel.add_argument("--contact", required=True, metavar="CONTACT_ID")
    skill = sub.add_parser("skill", help="list, show or install the bundled agent skills")
    skill_sub = skill.add_subparsers(dest="skill_command", required=True)
    skill_sub.add_parser("list")
    skill_show = skill_sub.add_parser("show")
    skill_show.add_argument("name")
    skill_put = skill_sub.add_parser("install", help="copy a skill to a skills folder, for example ~/.kiro/skills")
    skill_put.add_argument("name")
    skill_put.add_argument("--to", required=True, metavar="FOLDER")
    listing = sub.add_parser("features", help="show optional features, their cost and what is missing")
    listing.add_argument("--json", action="store_true")
    return parser


def _settings() -> GroundStationSettings:
    if os.environ.get("ORBITS_GS_LIVE", "").strip().lower() not in {"1", "true", "yes"}:
        raise OrbitsError(
            "live Ground Station tasking is off. Turn it on with: strands-orbits setup --enable ground_station"
        )
    from . import awssetup

    awssetup.require_ready(verify=False)
    settings = GroundStationSettings.from_env()
    if not settings.live:
        raise OrbitsError("live Ground Station tasking is off; set ORBITS_GS_LIVE=true")
    return settings


def _cmd_plan(args: argparse.Namespace, out: Any) -> int:
    settings = _settings()
    region = Region.from_json("[" + args.region + "]")
    tasker = build_tasker(settings, status=lambda message: print(message, file=sys.stderr, flush=True))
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
        tasker = build_tasker(settings, status=lambda message: print(message, file=sys.stderr, flush=True))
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


def _ask_text(question: str, default: str = "", *, required: bool = False) -> str:
    suffix = f" [{default}]" if default else ""
    answer = input(f"{question}{suffix}: ").strip()
    if not answer:
        answer = default
    if required and not answer:
        return ""
    return answer


def _configure_aws(args: argparse.Namespace, enabled: set[str], interactive: bool, out: Any) -> tuple[bool, bool]:
    """Set up the live AWS features. Returns (ground station ready, Greenlight ready).

    Nothing is enabled until the profile works and the settings are complete. The user's shell values are used
    as defaults and are saved so they never need to be exported again.
    """
    from . import awssetup

    current = awssetup.from_environment()
    want_gateway = "greenlight" in enabled

    if not interactive:
        settings = awssetup.AwsSettings(
            profile=args.aws_profile or current.profile,
            region=args.region or current.region,
            mission_profile_arn=args.mission_profile_arn or current.mission_profile_arn,
            receiver_instance_id=args.receiver_instance_id or current.receiver_instance_id,
            scheduler_role_arn=args.scheduler_role_arn or current.scheduler_role_arn,
            scheduler_group=args.scheduler_group or current.scheduler_group,
            pipeline_rule=args.pipeline_rule or current.pipeline_rule,
            pipeline_state_machine_arn=args.pipeline_state_machine_arn or current.pipeline_state_machine_arn,
            geonemo_url=args.geonemo_url or current.geonemo_url,
            gateway_url=args.gateway_url or current.gateway_url,
            grants_table=args.grants_table or current.grants_table,
            approver_profile=args.approver_profile or current.approver_profile,
        )
        try:
            awssetup.check_profile(settings.profile, settings.region)
            problems = awssetup.validate(settings)
            if problems:
                raise awssetup.AwsSetupError("; ".join(problems))
        except awssetup.AwsSetupError as exc:
            print(f"AWS setup is not complete: {exc}", file=out)
            return False, False
        gateway_ok = True
        if want_gateway:
            gateway_problems = awssetup.validate(settings, need_gateway=True)
            if gateway_problems:
                print("Greenlight is not ready: " + "; ".join(gateway_problems), file=out)
                gateway_ok = False
            else:
                try:
                    awssetup.verify_greenlight(settings)
                except awssetup.AwsSetupError as exc:
                    print(f"Greenlight is not ready: {exc}", file=out)
                    gateway_ok = False
        path = awssetup.save_settings(settings)
        print(f"AWS settings saved to {path}.", file=out)
        return True, gateway_ok

    print("\nLive Ground Station tasking needs an AWS profile that works.", file=out)
    known = awssetup.available_profiles()
    if known:
        print("  Profiles found: " + ", ".join(known[:12]), file=out)
    profile = _ask_text("AWS profile", current.profile or os.environ.get("AWS_PROFILE", "").strip(), required=True)
    if not profile:
        print("  No AWS profile. Run 'aws configure sso' or 'aws configure' first.", file=out)
        return False, False
    region = _ask_text("AWS Region", current.region or "us-east-2", required=True)
    try:
        awssetup.check_profile(profile, region)
    except awssetup.AwsSetupError as exc:
        print(f"  {exc}", file=out)
        print("  Live features stay off until the profile works.", file=out)
        return False, False
    print(f"  AWS profile '{profile}' works.", file=out)

    mission = current.mission_profile_arn
    if not mission:
        found = awssetup.mission_profiles(profile, region)
        if found:
            print("  Mission profiles:", file=out)
            for index, item in enumerate(found[:10], 1):
                print(f"    {index}. {item['name']} ({item['id']})", file=out)
            choice = _ask_text("  Choose a number, or paste a mission profile ARN", "1" if len(found) == 1 else "")
            if choice.isdigit() and 1 <= int(choice) <= min(len(found), 10):
                mission = found[int(choice) - 1]["arn"]
            else:
                mission = choice
    if not mission:
        mission = _ask_text("Mission profile ARN", "")
    receiver = _ask_text("Receiver instance id (optional)", current.receiver_instance_id)
    role = _ask_text("Scheduler role ARN for that receiver (optional)", current.scheduler_role_arn)
    settings = awssetup.AwsSettings(
        profile=profile,
        region=region,
        mission_profile_arn=mission,
        receiver_instance_id=receiver,
        scheduler_role_arn=role,
        scheduler_group=current.scheduler_group,
        pipeline_rule=current.pipeline_rule,
        pipeline_state_machine_arn=current.pipeline_state_machine_arn,
        geonemo_url=current.geonemo_url,
        gateway_url=current.gateway_url,
        grants_table=current.grants_table,
        approver_profile=current.approver_profile or profile,
    )
    problems = awssetup.validate(settings)
    if receiver and not role:
        print("  A receiver needs a scheduler role to start and stop it. The receiver setting is left off.", file=out)
        settings = awssetup.replace(settings, receiver_instance_id="")
    elif role and not receiver:
        print("  A scheduler role without a receiver is not used. The role setting is left off.", file=out)
        settings = awssetup.replace(settings, scheduler_role_arn="")
    problems = awssetup.validate(settings)
    if problems:
        print("  AWS setup is not complete: " + "; ".join(problems), file=out)
        return False, False
    gateway_ok = want_gateway
    if want_gateway:
        print(
            "\nGreenlight needs an AgentCore Gateway with a policy engine in ENFORCE mode. "
            "Deploy it with docs/greenlight-setup.md first.",
            file=out,
        )
        if _ask("  Is that Gateway already deployed and enforcing?", False):
            gateway = _ask_text("Greenlight Gateway URL", current.gateway_url)
            table = _ask_text("Greenlight grants table", current.grants_table)
            settings = awssetup.replace(settings, gateway_url=gateway, grants_table=table)
            try:
                awssetup.verify_greenlight(settings)
            except awssetup.AwsSetupError as exc:
                print(f"  {exc}", file=out)
                gateway_ok = False
        else:
            print("  Greenlight is not ready. Live tasking stays off too.", file=out)
            gateway_ok = False
    path = awssetup.save_settings(settings)
    print(f"  AWS settings saved to {path}.", file=out)
    return True, gateway_ok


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
    ground_ready = "ground_station" not in resolved
    gateway_ready = "greenlight" not in resolved
    requested_greenlight = "greenlight" in resolved
    if "ground_station" in resolved or "greenlight" in resolved:
        ground_ready, gateway_ready = _configure_aws(args, resolved, interactive, out)
        if not ground_ready:
            resolved.discard("greenlight")
            resolved.discard("ground_station")
            if not interactive:
                features.save_enabled(resolved)
                return 2
        elif requested_greenlight and not gateway_ready:
            print(
                "Greenlight is not ready, so live Ground Station tasking stays off too. "
                "Deploy and verify the Gateway, then run: strands-orbits setup",
                file=out,
            )
            resolved.discard("greenlight")
            resolved.discard("ground_station")
            if not interactive:
                features.save_enabled(resolved)
                return 2
    resolved = features.resolve(resolved)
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

    if args.greenlight_command == "create-bucket":
        from . import awssetup
        from .greenlight_bucket import create_code_bucket

        saved = awssetup.from_environment()
        profile = args.profile or saved.approver_profile or saved.profile
        region = args.region or saved.region or "us-east-2"
        result = create_code_bucket(args.bucket, profile=profile, region=region)
        state = "Created" if result["created"] else "Using existing"
        print(f"{state} private encrypted bucket s3://{result['bucket']} in {result['region']}.", file=out)
        print(
            f"Upload with: aws s3 cp orbits-gateway-tools.zip s3://{result['bucket']}/orbits-gateway-tools.zip "
            f"--profile {profile} --region {result['region']}",
            file=out,
        )
        return 0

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


def _cmd_mcp(args: argparse.Namespace, out: Any) -> int:
    from .servers import build
    from .servers.base import serve

    serve(build(args.server), http_port=args.http)
    return 0


def _cmd_skill(args: argparse.Namespace, out: Any) -> int:
    from . import monitor_agent

    if args.skill_command == "list":
        for name in monitor_agent.skill_names():
            print(name, file=out)
    elif args.skill_command == "show":
        print(monitor_agent.skill_text(args.name), file=out)
    else:
        target = monitor_agent.install_skill(args.name, Path(args.to))
        print(f"Installed {args.name} to {target}", file=out)
    return 0


def _cmd_monitor(args: argparse.Namespace, out: Any) -> int:
    from datetime import UTC, datetime

    from . import monitor, monitor_agent
    from .groundstation import TerminalApprover
    from .pipeline import Pipeline, PipelineSettings, aws_pipeline_clients

    store, cron = monitor.PlanStore(), monitor.CronTab()
    command = args.monitor_command
    if command == "list":
        print(json.dumps({"monitors": [asdict(p) for p in store.all()], "cron": cron.entries()}, indent=2), file=out)
        return 0
    if command == "cancel":
        print(json.dumps(monitor.uninstall(args.contact, store, cron)), file=out)
        return 0
    settings = PipelineSettings.from_env()
    pipeline = Pipeline(settings, aws_pipeline_clients(settings.region))
    if command == "install":
        info = pipeline.contact(args.contact)
        approved = monitor.approve_unattended_processing(TerminalApprover(), args.contact) if args.auto_process else ""
        plan = monitor.MonitorPlan(
            args.contact, info["start"], info["end"], args.margin, args.auto_process, approved, not args.no_agent
        )
        print(json.dumps(monitor.install(plan, store, cron), indent=2), file=out)
        return 0
    plan = store.load(args.contact)  # run
    now = datetime.now(UTC)
    report = monitor.run_check(plan, args.phase, pipeline, force=args.force)
    print(json.dumps(report, indent=2, default=str), file=out)
    if report.get("status") == "skipped":
        return 0
    if plan.agent and not args.no_agent:
        try:
            print("\n" + monitor_agent.run_agent(plan, args.phase, report, model=_model()), file=out)
        except Exception as exc:  # noqa: BLE001 - the check above already ran and was recorded
            print(f"\n(agent skipped: {type(exc).__name__}: {str(exc)[:160]})", file=out)
    if monitor.finished(plan, args.phase, now):
        monitor.uninstall(args.contact, store, cron)
    return 0 if report["verdict"] == "ok" else 1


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
        "mcp": _cmd_mcp,
        "monitor": _cmd_monitor,
        "skill": _cmd_skill,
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
