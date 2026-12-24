"""AWS setup for the live features, so a person never has to export a long list of variables.

``strands-orbits setup`` asks for an AWS profile, checks that it works, and saves the settings (never
credentials) in ``~/.config/strands-orbits/aws.toml`` with mode 0600. Every command loads them. A variable you
set yourself always wins over the file.

Live Ground Station tasking is off until the saved settings are complete: an AWS profile that can call AWS, a
Region, and a mission profile ARN. If any is missing, the command stops with a message telling you to run setup.
Simulation and the other free features keep working without any AWS setup.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Callable, Mapping, MutableMapping
from contextlib import suppress
from dataclasses import dataclass
from dataclasses import replace as dc_replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import OrbitsError

CONFIG_FILE = "aws.toml"
_PROFILE = re.compile(r"^[A-Za-z0-9_.@+=,-]{1,128}$")
_REGION = re.compile(r"^[a-z0-9-]{1,32}$")
_MISSION_ARN = re.compile(r"^arn:aws[a-z-]*:groundstation:[a-z0-9-]+:\d{12}:mission-profile/[0-9a-f-]{36}$")
_INSTANCE = re.compile(r"^i-[0-9a-f]{8,17}$")
_ROLE_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+$")
_GATEWAY_URL = re.compile(r"^https://[a-z0-9-]+\.gateway\.bedrock-agentcore\.[a-z0-9-]+\.amazonaws\.com/mcp$")


class AwsSetupError(OrbitsError):
    """AWS is not set up for the live feature that was asked for."""


@dataclass(frozen=True)
class AwsSettings:
    profile: str = ""
    region: str = "us-east-2"
    mission_profile_arn: str = ""
    receiver_instance_id: str = ""
    scheduler_role_arn: str = ""
    scheduler_group: str = "strands-orbits"
    pipeline_rule: str = ""
    pipeline_state_machine_arn: str = ""
    pipeline_bucket: str = ""
    pipeline_output_prefix: str = ""
    geonemo_url: str = ""
    geonemo_mcp_url: str = ""
    gateway_url: str = ""
    grants_table: str = ""
    approver_profile: str = ""

    def env_values(self) -> dict[str, str]:
        """Environment variables for these settings. Values already set by the user are never overridden."""
        values = {
            "AWS_PROFILE": self.profile,
            "AWS_REGION": self.region,
            "AWS_DEFAULT_REGION": self.region,
            "ORBITS_GS_REGION": self.region,
            "ORBITS_GS_MISSION_PROFILE_ARN": self.mission_profile_arn,
            "ORBITS_GS_RECEIVER_INSTANCE_ID": self.receiver_instance_id,
            "ORBITS_GS_SCHEDULER_ROLE_ARN": self.scheduler_role_arn,
            "ORBITS_GS_SCHEDULER_GROUP": self.scheduler_group,
            "ORBITS_GS_PIPELINE_RULE": self.pipeline_rule,
            "ORBITS_GS_PIPELINE_STATE_MACHINE_ARN": self.pipeline_state_machine_arn,
            "ORBITS_PIPELINE_BUCKET": self.pipeline_bucket,
            "ORBITS_PIPELINE_OUTPUT_PREFIX": self.pipeline_output_prefix,
            "ORBITS_GS_GEONEMO_URL": self.geonemo_url,
            "ORBITS_GEONEMO_URL": self.geonemo_url,
            "ORBITS_GS_GEONEMO_MCP_URL": self.geonemo_mcp_url,
            "ORBITS_GATEWAY_URL": self.gateway_url,
            "ORBITS_GRANTS_TABLE": self.grants_table,
            "ORBITS_APPROVER_PROFILE": self.approver_profile,
        }
        return {key: value for key, value in values.items() if value}


def settings_path(env: Mapping[str, str] | None = None) -> Path:
    from .features import config_path

    return config_path(env).with_name(CONFIG_FILE)


def _text(data: Mapping[str, Any], key: str, default: str = "") -> str:
    value = data.get(key, default)
    return value.strip() if isinstance(value, str) else default


def load_settings(path: Path | None = None, env: Mapping[str, str] | None = None) -> AwsSettings | None:
    """The saved settings, or None when setup has not run. A broken file is an error, not a reason to guess."""
    path = path or settings_path(env)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise AwsSetupError(f"could not read {path}: {type(exc).__name__}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise AwsSetupError(f"{path} is not valid TOML. Run: strands-orbits setup") from exc
    return AwsSettings(
        profile=_text(data, "aws_profile"),
        region=_text(data, "region", "us-east-2") or "us-east-2",
        mission_profile_arn=_text(data, "mission_profile_arn"),
        receiver_instance_id=_text(data, "receiver_instance_id"),
        scheduler_role_arn=_text(data, "scheduler_role_arn"),
        scheduler_group=_text(data, "scheduler_group", "strands-orbits") or "strands-orbits",
        pipeline_rule=_text(data, "pipeline_rule"),
        pipeline_state_machine_arn=_text(data, "pipeline_state_machine_arn"),
        pipeline_bucket=_text(data, "pipeline_bucket"),
        pipeline_output_prefix=_text(data, "pipeline_output_prefix"),
        geonemo_url=_text(data, "geonemo_url"),
        geonemo_mcp_url=_text(data, "geonemo_mcp_url"),
        gateway_url=_text(data, "gateway_url"),
        grants_table=_text(data, "grants_table"),
        approver_profile=_text(data, "approver_profile"),
    )


def save_settings(settings: AwsSettings, path: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Write the settings (never credentials). File mode 0600."""
    path = path or settings_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Written by `strands-orbits setup`. No credentials are stored here.",
        "# Values you set in the shell always take precedence.",
    ]
    for key, value in (
        ("aws_profile", settings.profile),
        ("region", settings.region),
        ("mission_profile_arn", settings.mission_profile_arn),
        ("receiver_instance_id", settings.receiver_instance_id),
        ("scheduler_role_arn", settings.scheduler_role_arn),
        ("scheduler_group", settings.scheduler_group),
        ("pipeline_rule", settings.pipeline_rule),
        ("pipeline_state_machine_arn", settings.pipeline_state_machine_arn),
        ("pipeline_bucket", settings.pipeline_bucket),
        ("pipeline_output_prefix", settings.pipeline_output_prefix),
        ("geonemo_url", settings.geonemo_url),
        ("geonemo_mcp_url", settings.geonemo_mcp_url),
        ("gateway_url", settings.gateway_url),
        ("grants_table", settings.grants_table),
        ("approver_profile", settings.approver_profile),
    ):
        lines.append(f"{key} = {json.dumps(value)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with suppress(OSError):
        path.chmod(0o600)
    return path


def from_environment(env: Mapping[str, str] | None = None, base: AwsSettings | None = None) -> AwsSettings:
    """Values from the shell on top of the saved settings (the shell wins)."""
    source = os.environ if env is None else env
    saved = base or load_settings(env=env) or AwsSettings()

    def value(name: str, current: str) -> str:
        return source.get(name, "").strip() or current

    return AwsSettings(
        profile=value("AWS_PROFILE", saved.profile),
        region=value("ORBITS_GS_REGION", value("AWS_REGION", saved.region)),
        mission_profile_arn=value("ORBITS_GS_MISSION_PROFILE_ARN", saved.mission_profile_arn),
        receiver_instance_id=value("ORBITS_GS_RECEIVER_INSTANCE_ID", saved.receiver_instance_id),
        scheduler_role_arn=value("ORBITS_GS_SCHEDULER_ROLE_ARN", saved.scheduler_role_arn),
        scheduler_group=value("ORBITS_GS_SCHEDULER_GROUP", saved.scheduler_group),
        pipeline_rule=value("ORBITS_GS_PIPELINE_RULE", saved.pipeline_rule),
        pipeline_state_machine_arn=value("ORBITS_GS_PIPELINE_STATE_MACHINE_ARN", saved.pipeline_state_machine_arn),
        pipeline_bucket=value("ORBITS_PIPELINE_BUCKET", saved.pipeline_bucket),
        pipeline_output_prefix=value("ORBITS_PIPELINE_OUTPUT_PREFIX", saved.pipeline_output_prefix),
        geonemo_url=value("ORBITS_GS_GEONEMO_URL", value("ORBITS_GEONEMO_URL", saved.geonemo_url)),
        geonemo_mcp_url=value("ORBITS_GS_GEONEMO_MCP_URL", saved.geonemo_mcp_url),
        gateway_url=value("ORBITS_GATEWAY_URL", saved.gateway_url),
        grants_table=value("ORBITS_GRANTS_TABLE", saved.grants_table),
        approver_profile=value("ORBITS_APPROVER_PROFILE", saved.approver_profile),
    )


def apply_environment(env: MutableMapping[str, str] | None = None, path: Path | None = None) -> AwsSettings | None:
    """Put the saved settings into the environment without overriding what the user set."""
    target = os.environ if env is None else env
    saved = load_settings(path=path, env=target)
    if saved is None:
        return None
    for key, value in saved.env_values().items():
        target.setdefault(key, value)
    return saved


def validate(settings: AwsSettings, *, need_mission: bool = True, need_gateway: bool = False) -> list[str]:
    """Everything that is wrong with the settings, in words a person can act on."""
    problems = []
    if not _PROFILE.match(settings.profile):
        problems.append("choose an AWS profile (letters, numbers and . _ @ + = , -)")
    if not _REGION.match(settings.region):
        problems.append("choose an AWS Region")
    if need_mission and not _MISSION_ARN.match(settings.mission_profile_arn):
        problems.append("choose a Ground Station mission profile ARN")
    if settings.receiver_instance_id and not _INSTANCE.match(settings.receiver_instance_id):
        problems.append("receiver instance id must look like i-0123456789abcdef0")
    if settings.scheduler_role_arn and not _ROLE_ARN.match(settings.scheduler_role_arn):
        problems.append("scheduler role ARN is not valid")
    if bool(settings.receiver_instance_id) != bool(settings.scheduler_role_arn):
        problems.append("receiver instance and scheduler role must be set together")
    if settings.geonemo_url and not re.match(
        r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/.*)?$", settings.geonemo_url
    ):
        problems.append("GeoNeMo URL must be loopback, for example http://127.0.0.1:8101")
    if settings.geonemo_mcp_url and not re.match(
        r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/.*)?$", settings.geonemo_mcp_url
    ):
        problems.append("GeoNeMo MCP URL must be loopback, for example http://127.0.0.1:8201/mcp")
    if settings.pipeline_bucket and not re.match(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", settings.pipeline_bucket):
        problems.append("pipeline bucket name is not a valid S3 bucket")
    if settings.pipeline_output_prefix and (
        settings.pipeline_output_prefix.startswith("/")
        or ".." in settings.pipeline_output_prefix
        or not settings.pipeline_output_prefix.endswith("/")
    ):
        problems.append("pipeline output prefix must be a folder ending in /")
    if need_gateway:
        if not _GATEWAY_URL.match(settings.gateway_url):
            problems.append(
                "Greenlight needs the Gateway URL (https://<id>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp)"
            )
        if not re.match(r"^[A-Za-z0-9_.-]{1,255}$", settings.grants_table):
            problems.append("Greenlight needs the grants table name")
    return problems


def available_profiles() -> list[str]:
    """Profile names in the AWS config files. No network call."""
    try:
        import boto3

        return sorted(str(name) for name in boto3.Session().available_profiles)
    except Exception:  # noqa: BLE001 - a convenience for the prompt only
        return []


def check_profile(profile: str, region: str, *, session_factory: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Ask STS who this profile is. Raise AwsSetupError with a useful message when it cannot."""
    if not profile:
        raise AwsSetupError("no AWS profile is chosen. Run 'aws configure sso' or 'aws configure'")
    try:
        import boto3
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError as exc:
        raise AwsSetupError("the AWS packages are missing. Install strands-orbits with the aws extra") from exc
    try:
        session = (session_factory or boto3.Session)(profile_name=profile)
        identity = session.client("sts", region_name=region).get_caller_identity()
    except Exception as exc:  # noqa: BLE001 - the caller gets one clear message, never raw credentials
        name = type(exc).__name__
        if name == "ProfileNotFound":
            raise AwsSetupError(
                f"AWS profile '{profile}' is not in your AWS config. Run 'aws configure sso' or 'aws configure', "
                "then 'strands-orbits setup'"
            ) from exc
        if name in {
            "NoCredentialsError",
            "PartialCredentialsError",
            "SSOTokenLoadError",
            "ExpiredToken",
            "InvalidClientTokenId",
            "TokenRefreshRequired",
        } or (name == "ClientError" and str(exc).find("ExpiredToken") >= 0):
            raise AwsSetupError(
                f"AWS profile '{profile}' has no working credentials. Sign in, then run 'strands-orbits setup' again"
            ) from exc
        if name in {"EndpointConnectionError", "ConnectTimeoutError", "ReadTimeoutError"}:
            raise AwsSetupError(f"could not reach AWS STS in {region}. Check your network and try again") from exc
        if isinstance(exc, (BotoCoreError, ClientError)):
            raise AwsSetupError(f"AWS profile '{profile}' did not pass the sign-in check ({name})") from exc
        raise AwsSetupError(f"AWS profile '{profile}' could not be checked ({name})") from exc
    if not identity.get("Arn"):
        raise AwsSetupError(f"AWS profile '{profile}' returned no identity")
    return dict(identity)


def mission_profiles(
    profile: str, region: str, *, session_factory: Callable[..., Any] | None = None
) -> list[dict[str, str]]:
    """Mission profiles visible to this profile, for the setup picker. Empty when it cannot list them."""
    try:
        import boto3

        session = (session_factory or boto3.Session)(profile_name=profile)
        response = session.client("groundstation", region_name=region).list_mission_profiles()
    except Exception:  # noqa: BLE001 - listing is a convenience; the person can paste an ARN
        return []
    found = []
    for item in response.get("missionProfileList", []):
        arn, ident = item.get("missionProfileArn", ""), item.get("missionProfileId", "")
        if _MISSION_ARN.match(str(arn)) and ident:
            found.append({"arn": str(arn), "id": str(ident), "name": str(item.get("name", ident))[:80]})
    return found


def require_profile(env: Mapping[str, str] | None = None, *, verify: bool = True) -> AwsSettings:
    """Stop with a clear message unless an AWS profile is configured (and, by default, works)."""
    source = os.environ if env is None else env
    settings = from_environment(source)
    if not settings.profile:
        raise AwsSetupError("no AWS profile is configured. Run: strands-orbits setup")
    problems = validate(settings, need_mission=False)
    if problems:
        raise AwsSetupError("; ".join(problems) + ". Run: strands-orbits setup")
    if verify:
        check_profile(settings.profile, settings.region)
    return settings


def require_ready(env: Mapping[str, str] | None = None, *, verify: bool = True) -> AwsSettings:
    """Stop unless the live Ground Station settings are complete and the profile works.

    When Greenlight is on, the Gateway must also be configured and have a policy engine. Live tasking never falls
    back to an unguarded reservation.
    """
    source = os.environ if env is None else env
    settings = from_environment(source)
    guard = source.get("ORBITS_GREENLIGHT", "").strip().lower() in {"1", "true", "yes"}
    if not settings.profile:
        problems = ["no AWS profile is configured"]
        if not _MISSION_ARN.match(settings.mission_profile_arn):
            problems.append("choose a Ground Station mission profile ARN")
    else:
        problems = validate(settings, need_mission=True, need_gateway=guard)
    if problems:
        raise AwsSetupError(
            "live Ground Station tasking is not set up: " + "; ".join(problems) + ". Run: strands-orbits setup"
        )
    if verify:
        check_profile(settings.profile, settings.region)
    return settings


def verify_greenlight(settings: AwsSettings, *, session_factory: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Check the Greenlight Gateway is there, is ready, and its policy engine enforces.

    A Gateway that is missing, still starting or in log-only mode does not protect anything, so it is refused.
    """
    problems = validate(settings, need_gateway=True)
    if problems:
        raise AwsSetupError("; ".join(problems))
    gateway_id = (urlsplit(settings.gateway_url).hostname or "").split(".")[0]
    try:
        import boto3

        session = (session_factory or boto3.Session)(profile_name=settings.profile)
        gateway = session.client("bedrock-agentcore-control", region_name=settings.region).get_gateway(
            gatewayIdentifier=gateway_id
        )
    except Exception as exc:  # noqa: BLE001 - the caller gets one clear message
        raise AwsSetupError(
            f"could not check the Greenlight Gateway '{gateway_id}' ({type(exc).__name__}). "
            "Check its id, Region and your AWS profile"
        ) from exc
    status = str(gateway.get("status", ""))
    if status != "READY":
        raise AwsSetupError(f"the Greenlight Gateway is {status or 'not ready'}. Wait for READY, then run setup again")
    engine = gateway.get("policyEngineConfiguration") or {}
    if not engine.get("arn"):
        raise AwsSetupError("the Greenlight Gateway has no policy engine. Attach one in the Greenlight setup")
    if str(engine.get("mode", "")) != "ENFORCE":
        raise AwsSetupError("the Greenlight policy engine is not enforcing (it is LOG_ONLY). Promote it in Greenlight")
    return dict(gateway)


def replace(settings: AwsSettings, **changes: Any) -> AwsSettings:
    """A copy with changes, used by the setup wizard."""
    return dc_replace(settings, **changes)
