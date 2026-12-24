"""Deploy the EC2 managed demod receiver used by live Ground Station tasking.

The receiver is an AWS Ground Station managed-demodulation dataflow: Ground Station
demodulates and decodes the downlink, then streams VITA 49 frames to a Data Defender
receiver on EC2. The receiver starts at PREPASS and stops at POSTPASS.

This module creates the receiver stack and its dedicated S3 bucket. It is called by
``strands-orbits setup`` when the managed demod feature is on, and by
``strands-orbits managed-demod deploy``. It never runs on import.
"""

from __future__ import annotations

import contextlib
import json
import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigError, OrbitsError

DEFAULT_STACK_NAME = "strands-orbits-managed-demod"
TEMPLATE_KEY = "managed-demod/templates/managed-demod.yaml"
SKIP_ENV = "ORBITS_SKIP_MANAGED_DEMOD_DEPLOY"


class ManagedDemodError(OrbitsError):
    """The managed demod receiver could not be deployed."""


@dataclass(frozen=True)
class ManagedDemodConfig:
    stack_name: str = DEFAULT_STACK_NAME
    region: str = "us-east-2"
    bucket: str = ""
    vpc_id: str = ""
    subnet_id: str = ""
    mission_profile_arn: str = ""
    receiver_instance_id: str = ""
    dataflow_endpoint_group_id: str = ""
    receiver_address: str = ""
    s3_recording_bucket: str = ""
    s3_recording_config_arn: str = ""


def config_path(env: Mapping[str, str] | None = None) -> Path:
    from .features import config_path as features_path

    return features_path(env).with_name("managed-demod.toml")


def load_config(path: Path | None = None) -> ManagedDemodConfig:
    target = path or config_path()
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return ManagedDemodConfig()
    values = {key: str(data.get(key, "")) for key in ManagedDemodConfig.__dataclass_fields__}
    return ManagedDemodConfig(**values)


def save_config(config: ManagedDemodConfig, path: Path | None = None) -> Path:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Written by `strands-orbits managed-demod deploy`. No credentials."]
    for key in ManagedDemodConfig.__dataclass_fields__:
        lines.append(f"{key} = {json.dumps(getattr(config, key))}")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        target.chmod(0o600)
    return target


def template_path() -> Path:
    """The managed demod template, in the wheel or in a source checkout."""
    packaged = Path(__file__).resolve().parent / "templates" / "managed-demod.yaml"
    if packaged.is_file():
        return packaged
    source = Path(__file__).resolve().parents[2] / "templates" / "managed-demod.yaml"
    if source.is_file():
        return source
    raise ManagedDemodError("managed-demod.yaml is missing from this installation")


def default_bucket_name(account: str, region: str) -> str:
    return f"strands-orbits-managed-demod-{account}-{region}".lower()


def _client(session: Any, service: str, region: str) -> Any:
    return session.client(service, region_name=region)


def _find_network(ec2: Any, vpc_id: str, subnet_id: str) -> tuple[str, str]:
    if not vpc_id:
        vpcs = ec2.describe_vpcs(Filters=[{"Name": "is-default", "Values": ["true"]}]).get("Vpcs", [])
        if not vpcs:
            raise ManagedDemodError("no default VPC found; pass --vpc-id and --subnet-id")
        vpc_id = str(vpcs[0]["VpcId"])
    if not subnet_id:
        subnets = ec2.describe_subnets(Filters=[{"Name": "vpc-id", "Values": [vpc_id]}]).get("Subnets", [])
        if not subnets:
            raise ManagedDemodError(f"no subnet found in {vpc_id}; pass --subnet-id")
        subnets.sort(
            key=lambda item: (not item.get("MapPublicIpOnLaunch", False), str(item.get("AvailabilityZone", "")))
        )
        subnet_id = str(subnets[0]["SubnetId"])
    return vpc_id, subnet_id


def _route_table(ec2: Any, vpc_id: str, subnet_id: str) -> str:
    """The route table that serves the subnet: its own association, or the VPC's main table."""
    for name, value in (("association.subnet-id", subnet_id), ("association.main", "true")):
        filters = [{"Name": name, "Values": [value]}]
        if name == "association.main":
            filters.append({"Name": "vpc-id", "Values": [vpc_id]})
        tables = ec2.describe_route_tables(Filters=filters).get("RouteTables", [])
        if tables:
            return str(tables[0]["RouteTableId"])
    return ""


def _ensure_bucket(s3: Any, bucket: str, region: str, out: Callable[[str], None]) -> None:
    try:
        s3.head_bucket(Bucket=bucket)
    except Exception as exc:
        code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
        if code not in {"404", "NoSuchBucket", "NotFound"}:
            raise ManagedDemodError(f"cannot use S3 bucket {bucket}: {exc}") from exc
        out(f"Creating S3 bucket {bucket}")
        kwargs: dict[str, Any] = {"Bucket": bucket}
        if region != "us-east-1":
            kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
        s3.create_bucket(**kwargs)
    s3.put_public_access_block(
        Bucket=bucket,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )
    s3.put_bucket_encryption(
        Bucket=bucket,
        ServerSideEncryptionConfiguration={
            "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
        },
    )
    s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})


def _stack(cfn: Any, name: str) -> dict[str, Any] | None:
    try:
        stacks = cfn.describe_stacks(StackName=name).get("Stacks", [])
    except Exception:
        return None
    return stacks[0] if stacks else None


def _outputs(stack: Mapping[str, Any]) -> dict[str, str]:
    return {str(item["OutputKey"]): str(item["OutputValue"]) for item in stack.get("Outputs", [])}


def _resource_id(cfn: Any, stack_name: str, logical_id: str) -> str:
    try:
        detail = cfn.describe_stack_resource(StackName=stack_name, LogicalResourceId=logical_id)
        return str(detail["StackResourceDetail"]["PhysicalResourceId"])
    except Exception:
        return ""


def deploy(
    settings: Any,
    *,
    stack_name: str = "",
    vpc_id: str = "",
    subnet_id: str = "",
    bucket: str = "",
    update: bool = False,
    session_factory: Callable[..., Any] | None = None,
    out: Callable[[str], None] | None = None,
) -> ManagedDemodConfig:
    """Create or reuse the managed demod stack and return its outputs.

    ``settings`` is an ``AwsSettings`` with the caller's profile and Region.
    Existing stacks are left alone unless ``update`` is true.
    """
    if os.environ.get(SKIP_ENV) == "1":
        return load_config()
    say = out or (lambda _message: None)
    saved = load_config()
    region = getattr(settings, "region", "") or saved.region or "us-east-2"
    profile = getattr(settings, "profile", "")
    if not profile:
        raise ConfigError("managed demod needs an AWS profile; run strands-orbits setup")
    if session_factory is None:
        import boto3

        session_factory = boto3.Session
    session = session_factory(profile_name=profile, region_name=region)
    ec2 = _client(session, "ec2", region)
    s3 = _client(session, "s3", region)
    sts = _client(session, "sts", region)
    cfn = _client(session, "cloudformation", region)

    account = str(sts.get_caller_identity()["Account"])
    name = stack_name or saved.stack_name or DEFAULT_STACK_NAME
    bucket_name = bucket or saved.bucket or default_bucket_name(account, region)
    vpc, subnet = _find_network(ec2, vpc_id or saved.vpc_id, subnet_id or saved.subnet_id)
    _ensure_bucket(s3, bucket_name, region, say)

    existing = _stack(cfn, name)
    if existing is not None and not update:
        say(f"Managed demod stack {name} already exists.")
        outputs = _outputs(existing)
    else:
        parameters = [
            {"ParameterKey": "VpcId", "ParameterValue": vpc},
            {"ParameterKey": "SubnetId", "ParameterValue": subnet},
            {"ParameterKey": "ManagedDemodBucketName", "ParameterValue": bucket_name},
            {"ParameterKey": "CreateReceiverInstance", "ParameterValue": "Yes"},
            {"ParameterKey": "CloudWatchEventActions", "ParameterValue": "Start And Stop EC2 Receiver Instance"},
            {"ParameterKey": "CreateEC2VerificationForContacts", "ParameterValue": "No"},
            {"ParameterKey": "CreateVpcEndpoints", "ParameterValue": "Yes"},
            {"ParameterKey": "RouteTableId", "ParameterValue": _route_table(ec2, vpc, subnet)},
        ]
        body = template_path().read_text(encoding="utf-8")
        s3.put_object(
            Bucket=bucket_name,
            Key=TEMPLATE_KEY,
            Body=body.encode("utf-8"),
            ServerSideEncryption="AES256",
        )
        template_url = f"https://s3.{region}.amazonaws.com/{bucket_name}/{TEMPLATE_KEY}"
        if existing is None:
            say(f"Creating managed demod stack {name} (EC2 receiver, S3 recording, mission profile).")
            cfn.create_stack(
                StackName=name,
                TemplateURL=template_url,
                Parameters=parameters,
                Capabilities=["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM"],
                OnFailure="ROLLBACK",
                Tags=[{"Key": "Project", "Value": "strands-orbits"}],
            )
            waiter_name = "stack_create_complete"
        else:
            say(f"Updating managed demod stack {name}.")
            try:
                cfn.update_stack(
                    StackName=name,
                    TemplateURL=template_url,
                    Parameters=parameters,
                    Capabilities=["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM"],
                )
            except Exception as exc:
                if "No updates are to be performed" not in str(exc):
                    raise ManagedDemodError(f"could not update {name}: {exc}") from exc
                say("Managed demod stack is already up to date.")
            waiter_name = "stack_update_complete"
        cfn.get_waiter(waiter_name).wait(StackName=name, WaiterConfig={"Delay": 15, "MaxAttempts": 80})
        stack = _stack(cfn, name)
        if stack is None:
            raise ManagedDemodError(f"{name} disappeared during deployment")
        outputs = _outputs(stack)

    config = ManagedDemodConfig(
        stack_name=name,
        region=region,
        bucket=bucket_name,
        vpc_id=vpc,
        subnet_id=subnet,
        mission_profile_arn=(
            outputs.get("SnppJpssMissionProfileArn", "") or _resource_id(cfn, name, "SnppJpssMissionProfile")
        ).split("|")[-1],
        receiver_instance_id=outputs.get("ReceiverInstanceId", "") or _resource_id(cfn, name, "ReceiverInstance"),
        dataflow_endpoint_group_id=outputs.get("DataflowEndpointGroupId", "")
        or _resource_id(cfn, name, "DataflowEndpointGroup"),
        receiver_address=outputs.get("ReceiverAddress", ""),
        s3_recording_bucket=outputs.get("S3RecordingBucketName", ""),
        s3_recording_config_arn=outputs.get("S3RecordingConfigArn", ""),
    )
    if not config.mission_profile_arn:
        raise ManagedDemodError(f"{name} did not return a mission profile ARN")
    save_config(config)
    return config
