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
    setup.add_argument("--geonemo-url", metavar="URL", help="loopback GeoNeMo API URL")
    setup.add_argument("--geonemo-mcp-url", metavar="URL", help="loopback GeoNeMo MCP URL")
    setup.add_argument("--gateway-url", metavar="URL", help="Greenlight AgentCore Gateway URL")
    setup.add_argument("--grants-table", metavar="NAME", help="Greenlight grants table")
    setup.add_argument("--approver-profile", metavar="PROFILE", help="profile that writes Greenlight grants")
    setup.add_argument(
        "--deploy-managed-demod",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="deploy the EC2 managed demod receiver when that feature is on (default: yes)",
    )
    setup.add_argument("--managed-demod-vpc-id", metavar="VPC", help="VPC for the managed demod receiver")
    setup.add_argument("--managed-demod-subnet-id", metavar="SUBNET", help="subnet for the managed demod receiver")
    setup.add_argument("--managed-demod-bucket", metavar="BUCKET", help="S3 bucket for managed demod output")
    setup.add_argument("--managed-demod-stack-name", metavar="NAME", help="managed demod CloudFormation stack")
    setup.add_argument(
        "--cspp-email",
        metavar="EMAIL",
        help="install CSPP SDR from SSEC with this registered email (imagery from your own pass)",
    )
    setup.add_argument("--cspp-dir", type=Path, metavar="FOLDER", help="install CSPP SDR from files you downloaded")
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
    buy = sub.add_parser(
        "purchasing", help="turn the purchasing switch on or off. Nothing that costs money runs while it is off"
    )
    buy_sub = buy.add_subparsers(dest="purchasing_command", required=True)
    buy_on = buy_sub.add_parser("on", help="allow purchases for a limited time (each one still needs your approval)")
    buy_on.add_argument("--minutes", type=int, default=60, help="how long it stays on (1 to 240, default 60)")
    buy_sub.add_parser("off", help="stop all purchases now")
    buy_sub.add_parser("status", help="show whether purchasing is on")
    demod = sub.add_parser("managed-demod", help="deploy the EC2 managed demod receiver")
    demod_sub = demod.add_subparsers(dest="managed_demod_command", required=True)
    demod_deploy = demod_sub.add_parser("deploy", help="create or update the managed demod receiver stack")
    demod_deploy.add_argument("--stack-name", default="", metavar="NAME", help="CloudFormation stack name")
    demod_deploy.add_argument("--vpc-id", default="", metavar="VPC", help="VPC for the receiver")
    demod_deploy.add_argument("--subnet-id", default="", metavar="SUBNET", help="subnet for the receiver")
    demod_deploy.add_argument("--bucket", default="", metavar="BUCKET", help="S3 bucket for managed demod output")
    demod_deploy.add_argument("--update", action="store_true", help="update an existing stack")
    demod_sub.add_parser(
        "verify",
        help="toggle test: start the receiver, confirm it is healthy, stop it, and record the proof Greenlight needs",
    )
    demod_status = demod_sub.add_parser("status", help="show the saved managed demod deployment")
    demod_status.add_argument("--json", action="store_true", help="print JSON")
    cspp_cmd = sub.add_parser("cspp", help="install CSPP SDR (makes imagery from your own pass) into your S3 bucket")
    cspp_sub = cspp_cmd.add_subparsers(dest="cspp_command", required=True)
    cspp_install = cspp_sub.add_parser("install", help="sign in to SSEC with your email and stream the files to S3")
    source = cspp_install.add_mutually_exclusive_group(required=True)
    source.add_argument("--email", metavar="EMAIL", help="the email you registered with at SSEC (CSPP download)")
    source.add_argument("--from-dir", type=Path, metavar="FOLDER", help="upload files you downloaded by hand instead")
    cspp_install.add_argument("--satellite", default="j01", choices=("j01", "j02", "npp"), help="j01 = NOAA-20")
    cspp_install.add_argument("--bucket", default="", metavar="BUCKET", help="default: the managed demod bucket")
    cspp_install.add_argument(
        "--prefix", default="", metavar="PREFIX", help="default: managed-demod/software/cspp-sdr/"
    )
    cspp_install.add_argument("--dry-run", action="store_true", help="sign in and list the files; upload nothing")
    skyfi_cmd = sub.add_parser("skyfi", help="sign in to SkyFi so tasking can use its MCP server")
    skyfi_sub = skyfi_cmd.add_subparsers(dest="skyfi_command", required=True)
    skyfi_sub.add_parser("login", help="open SkyFi's sign-in page and store the access token")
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


def _geonemo_chat_tools() -> list[Any]:
    from .geonemo_mcp import chat_tools
    from .skyfi import desk_tools

    return chat_tools() + desk_tools()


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
        agent = ui.sim_agent(model, extra_tools=_geonemo_chat_tools())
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


def _configure_aws(
    args: argparse.Namespace, enabled: set[str], interactive: bool, out: Any, *, need_mission: bool = True
) -> tuple[bool, bool]:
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
            pipeline_bucket=current.pipeline_bucket,
            pipeline_output_prefix=current.pipeline_output_prefix,
            geonemo_url=args.geonemo_url or current.geonemo_url,
            geonemo_mcp_url=args.geonemo_mcp_url or current.geonemo_mcp_url,
            gateway_url=args.gateway_url or current.gateway_url,
            grants_table=args.grants_table or current.grants_table,
            approver_profile=args.approver_profile or current.approver_profile,
        )
        try:
            awssetup.check_profile(settings.profile, settings.region)
            problems = awssetup.validate(settings, need_mission=need_mission)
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
    if need_mission:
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
    if need_mission:
        receiver = _ask_text("Receiver instance id (optional)", current.receiver_instance_id)
        role = _ask_text("Scheduler role ARN for that receiver (optional)", current.scheduler_role_arn)
    else:
        receiver = current.receiver_instance_id
        role = current.scheduler_role_arn
    settings = awssetup.AwsSettings(
        profile=profile,
        region=region,
        mission_profile_arn=mission,
        receiver_instance_id=receiver,
        scheduler_role_arn=role,
        scheduler_group=current.scheduler_group,
        pipeline_rule=current.pipeline_rule,
        pipeline_state_machine_arn=current.pipeline_state_machine_arn,
        pipeline_bucket=current.pipeline_bucket,
        pipeline_output_prefix=current.pipeline_output_prefix,
        geonemo_url=current.geonemo_url,
        geonemo_mcp_url=current.geonemo_mcp_url,
        gateway_url=current.gateway_url,
        grants_table=current.grants_table,
        approver_profile=current.approver_profile or profile,
    )
    problems = awssetup.validate(settings, need_mission=need_mission)
    if receiver and not role:
        print("  A receiver needs a scheduler role to start and stop it. The receiver setting is left off.", file=out)
        settings = awssetup.replace(settings, receiver_instance_id="")
    elif role and not receiver:
        print("  A scheduler role without a receiver is not used. The role setting is left off.", file=out)
        settings = awssetup.replace(settings, scheduler_role_arn="")
    problems = awssetup.validate(settings, need_mission=need_mission)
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
            "Choose what to turn on. The free local core is always on. "
            "EC2 managed demodulation deploys when it is on.\n",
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
    needs_aws = bool({"ground_station", "greenlight", "managed_demod"} & resolved)
    if needs_aws:
        need_mission = bool({"ground_station", "greenlight"} & resolved)
        ground_ready, gateway_ready = _configure_aws(args, resolved, interactive, out, need_mission=need_mission)
        if not ground_ready:
            resolved.discard("greenlight")
            resolved.discard("ground_station")
            resolved.discard("managed_demod")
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
            resolved.discard("managed_demod")
            if not interactive:
                features.save_enabled(resolved)
                return 2
    resolved = features.resolve(resolved)
    if "managed_demod" in resolved and args.deploy_managed_demod:
        from . import awssetup, managed_demod

        if os.environ.get(managed_demod.SKIP_ENV) == "1":
            print("Managed demod deployment skipped for this run.", file=out)
        else:
            settings = awssetup.load_settings()
            if settings is None or not settings.profile:
                print("Managed demod needs an AWS profile; run: strands-orbits setup", file=out)
                return 2
            try:
                config = managed_demod.deploy(
                    settings,
                    stack_name=args.managed_demod_stack_name,
                    vpc_id=args.managed_demod_vpc_id,
                    subnet_id=args.managed_demod_subnet_id,
                    bucket=args.managed_demod_bucket,
                    out=lambda message: print(message, file=out),
                )
                if config.mission_profile_arn:
                    settings = awssetup.replace(settings, mission_profile_arn=config.mission_profile_arn)
                    awssetup.save_settings(settings)
                print(f"Managed demod ready: {config.receiver_instance_id}", file=out)
                _setup_cspp(args, interactive, out)
            except (OrbitsError, ValueError) as exc:
                print(f"Managed demod deploy failed: {exc}", file=out)
                resolved.discard("managed_demod")
                if not interactive:
                    features.save_enabled(resolved)
                    return 2
    path = features.save_enabled(resolved)
    print(f"Saved to {path}.", file=out)
    hint = features.install_hint(resolved)
    if hint:
        print(f"Packages missing for your choices. Install them with:\n  {hint}", file=out)
    paid = [features.get(item).title for item in sorted(resolved) if features.get(item).paid]
    if paid:
        print("These can cost money once you use them: " + "; ".join(paid) + ".", file=out)
    print("Setup finished. Review any deployment messages above.", file=out)
    return 0


_LAMBDA_ARN = re.compile(r"^arn:aws[a-z-]*:lambda:[a-z0-9-]+:\d{12}:function:[\w.-]{1,64}(:[\w$.-]+)?$")


def _cspp_s3(region: str) -> Any:
    """S3 client for the CSPP upload: the profile the shell names (AWS_PROFILE), else the saved one."""
    import boto3

    from . import awssetup

    saved = awssetup.load_settings()
    profile = os.environ.get("AWS_PROFILE") or (saved.profile if saved else None) or None
    return boto3.Session(profile_name=profile, region_name=region).client("s3", region_name=region)


def _run_cspp_install(
    *,
    email: str = "",
    from_dir: Path | None = None,
    satellite: str = "j01",
    bucket: str = "",
    prefix: str = "",
    dry_run: bool = False,
    out: Any,
) -> int:
    from . import cspp, managed_demod

    config = managed_demod.load_config()
    bucket = bucket or config.bucket
    if not bucket:
        print(
            "No bucket yet. Deploy the receiver first: strands-orbits managed-demod deploy (or pass --bucket).",
            file=out,
        )
        return 2
    prefix = prefix or cspp.DEFAULT_PREFIX
    say = lambda message: print(message, file=out)  # noqa: E731
    try:
        s3 = _cspp_s3(config.region or "us-east-2")
        if from_dir is not None:
            cspp.install_from_dir(from_dir, s3=s3, bucket=bucket, prefix=prefix, satellite=satellite, out=say)
        else:
            cspp.install(
                email=email, s3=s3, bucket=bucket, prefix=prefix, satellite=satellite, out=say, dry_run=dry_run
            )
    except cspp.CsppError as exc:
        print(f"CSPP SDR install failed: {exc}", file=out)
        print(
            f"To install by hand: download {', '.join(cspp.needed_files(satellite))} from {cspp.DOWNLOAD_PAGE}, "
            "then run: strands-orbits cspp install --from-dir <folder>",
            file=out,
        )
        return 2
    if not dry_run:
        print(f"CSPP SDR ready in s3://{bucket}/{prefix}", file=out)
    return 0


def _setup_cspp(args: argparse.Namespace, interactive: bool, out: Any) -> None:
    """Part of setup: put CSPP SDR next to the receiver's data so passes become imagery. Never fails setup."""
    from . import cspp

    email, folder = getattr(args, "cspp_email", None) or "", getattr(args, "cspp_dir", None)
    if not email and folder is None and interactive:
        print(
            "Imagery from your own pass needs CSPP SDR (free, GPL) from SSEC. Register an email at "
            f"{cspp.DOWNLOAD_PAGE}; setup then fetches the files into your bucket.",
            file=out,
        )
        email = _ask_text("Your SSEC email (empty to skip)")
    if not email and folder is None:
        print("CSPP SDR not installed yet. Later: strands-orbits cspp install --email <your SSEC email>", file=out)
        return
    if _run_cspp_install(email=email, from_dir=folder, out=out) != 0 and interactive and folder is None:
        path = _ask_text("Folder with the files you downloaded by hand (empty to skip)")
        if path:
            _run_cspp_install(from_dir=Path(path), out=out)


def _cmd_cspp(args: argparse.Namespace, out: Any) -> int:
    return _run_cspp_install(
        email=args.email or "",
        from_dir=args.from_dir,
        satellite=args.satellite,
        bucket=args.bucket,
        prefix=args.prefix,
        dry_run=args.dry_run,
        out=out,
    )


def _cmd_managed_demod(args: argparse.Namespace, out: Any) -> int:
    from . import awssetup, managed_demod

    if args.managed_demod_command == "status":
        config = managed_demod.load_config()
        if args.json:
            print(json.dumps(asdict(config)), file=out)
        else:
            print(f"stack: {config.stack_name}", file=out)
            print(f"region: {config.region}", file=out)
            print(f"mission profile: {config.mission_profile_arn or '(not deployed)'}", file=out)
            print(f"receiver: {config.receiver_instance_id or '(not deployed)'}", file=out)
            print(f"bucket: {config.bucket or '(not deployed)'}", file=out)
            print(f"s3 recording: {config.s3_recording_bucket or '(not deployed)'}", file=out)
        return 0

    if args.managed_demod_command == "verify":
        return _verify_receiver(out)

    saved = awssetup.load_settings()
    if saved is None or not saved.profile:
        print("AWS setup is not complete. Run: strands-orbits setup", file=out)
        return 2
    # Deploying creates IAM roles and buckets, so it uses the profile the shell names (AWS_PROFILE), not the
    # saved least-privilege agent profile. Only the saved settings are written back.
    settings = awssetup.from_environment(base=saved)
    try:
        config = managed_demod.deploy(
            settings,
            stack_name=args.stack_name,
            vpc_id=args.vpc_id,
            subnet_id=args.subnet_id,
            bucket=args.bucket,
            update=args.update,
            out=lambda message: print(message, file=out),
        )
    except (OrbitsError, ValueError) as exc:
        print(f"Managed demod deploy failed: {exc}", file=out)
        return 2
    awssetup.save_settings(awssetup.replace(saved, mission_profile_arn=config.mission_profile_arn))
    print(f"Managed demod ready: {config.receiver_instance_id} ({config.mission_profile_arn})", file=out)
    return 0


def _cmd_purchasing(args: argparse.Namespace, out: Any) -> int:
    """The purchasing switch. It is written with your own profile, never the agent's."""
    from . import awssetup
    from .purchasing import (
        LocalSwitch,
        PurchasingError,
        status_from_store,
        turn_off_in_store,
        turn_on_in_store,
    )

    local = LocalSwitch()
    settings = awssetup.load_settings()
    store = None
    if settings is not None and settings.grants_table and settings.approver_profile:
        import boto3

        from .grants import DynamoGrants

        session = boto3.Session(profile_name=settings.approver_profile, region_name=settings.region)
        store = DynamoGrants(settings.grants_table, client=session.client("dynamodb"))
    who = os.environ.get("USER", "person")
    try:
        if args.purchasing_command == "on":
            result = local.on(args.minutes)
            if store is not None:
                turn_on_in_store(store, who, args.minutes)
            print(f"done: {result.detail}. Each purchase still shows its price and needs your approval.", file=out)
        elif args.purchasing_command == "off":
            result = local.off()
            if store is not None:
                turn_off_in_store(store, who)
            print(f"done: {result.detail}", file=out)
        else:
            mine = local.status()
            print(f"this computer: {mine.detail}", file=out)
            if store is not None:
                import time

                print(f"greenlight: {status_from_store(store, time.time()).detail}", file=out)
    except PurchasingError as exc:
        print(f"failed: {exc}", file=out)
        return 2
    return 0


def _verify_receiver(out: Any) -> int:
    """Run the toggle test with the person's own profile, because the agent profile cannot write the proof."""
    import boto3

    from . import awssetup, managed_demod
    from .grants import DynamoGrants
    from .readiness import toggle_test

    settings = awssetup.load_settings()
    config = managed_demod.load_config()
    if settings is None or not settings.approver_profile or not settings.grants_table:
        print("Greenlight setup is not complete. Run: strands-orbits setup --enable greenlight", file=out)
        return 2
    if not config.receiver_instance_id:
        print("No managed demod receiver is designated. Run: strands-orbits managed-demod deploy", file=out)
        return 2
    # The approver role cannot touch EC2 or SSM, so the shell's profile (AWS_PROFILE) is used when it is set.
    session = boto3.Session(
        profile_name=os.environ.get("AWS_PROFILE") or settings.approver_profile, region_name=settings.region
    )
    result = toggle_test(
        session.client("ec2"),
        session.client("ssm"),
        DynamoGrants(settings.grants_table, client=session.client("dynamodb")),
        config.receiver_instance_id,
        settings.approver_profile,
        say=lambda message: print(message, file=out),
    )
    print(("done: " if result.ready else "failed: ") + result.detail, file=out)
    return 0 if result.ready else 1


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
        for name in ("gateway_lambda.py", "grants.py", "destination.py", "readiness.py", "purchasing.py"):
            bundle.write(here / name, name)
    print(f"Wrote {target} (handler: gateway_lambda.handler). Nothing was uploaded or deployed.", file=out)
    return 0


def _cmd_skyfi(args: argparse.Namespace, out: Any) -> int:
    from .skyfi import login

    print(login(), file=out)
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
        "managed-demod": _cmd_managed_demod,
        "purchasing": _cmd_purchasing,
        "cspp": _cmd_cspp,
        "skyfi": _cmd_skyfi,
        "mcp": _cmd_mcp,
        "monitor": _cmd_monitor,
        "skill": _cmd_skill,
    }
    try:
        if args.command in {"chat", "plan", "mcp"}:
            features.apply_environment()
        return handlers[args.command](args, sys.stdout)
    except (OrbitsError, ValueError) as exc:
        print(f"strands-orbits: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
