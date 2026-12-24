"""Confirm that a mission profile has a usable data destination before a contact is reserved.

A reservation must never depend on an unverified receiver. The check accepts two
kinds of destination:

- ``s3-recording``: the recording config and its bucket are present.
- ``dataflow-endpoint``: the endpoint config exists, the configured EC2 receiver
  is running, and (when an SSM client is available) its agent is online.

An S3 recording destination is enough on its own. When a profile has both, the
contact records to S3 even if the EC2 receiver is unavailable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_CONFIG_ARN = re.compile(r"^arn:aws[a-z-]*:groundstation:[a-z0-9-]+:\d{12}:config/([a-z0-9-]+)/([0-9a-f-]{36})$")
_BUCKET_ARN = re.compile(r"^arn:aws[a-z-]*:s3:::([a-z0-9.-]{3,63})$")


@dataclass(frozen=True)
class DestinationStatus:
    confirmed: bool
    kind: str
    detail: str


def _config_refs(profile: object) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    if not isinstance(profile, dict):
        return refs
    for edge in profile.get("dataflowEdges") or []:
        for arn in edge:
            match = _CONFIG_ARN.match(str(arn))
            if match:
                refs.append((match.group(1), match.group(2)))
    return refs


def _bucket_name(bucket_arn: object) -> str:
    match = _BUCKET_ARN.match(str(bucket_arn))
    if not match:
        return ""
    return match.group(1)


def _check_s3(gs: Any, s3: Any, config_id: str) -> tuple[bool, str]:
    try:
        config = gs.get_config(configType="s3-recording", configId=config_id)
        bucket = _bucket_name(config["configData"]["s3RecordingConfig"]["bucketArn"])
        role = str(config["configData"]["s3RecordingConfig"].get("roleArn", ""))
        if not bucket.startswith("aws-groundstation"):
            return False, f"S3 bucket {bucket or '(missing)'} is not a Ground Station recording bucket"
        if not role:
            return False, f"S3 recording config {config_id} has no delivery role"
        if s3 is None:
            return False, f"S3 bucket {bucket} cannot be checked"
        s3.head_bucket(Bucket=bucket)
        return True, f"S3 recording to {bucket}"
    except Exception as exc:
        return False, f"S3 recording {config_id} is unavailable ({type(exc).__name__})"


def _check_ec2(ec2: Any, ssm: Any, receiver_instance_id: str) -> tuple[bool, str]:
    if not receiver_instance_id:
        return False, "no EC2 receiver configured"
    try:
        info = ec2.describe_instances(InstanceIds=[receiver_instance_id])
        instances = [i for r in info.get("Reservations", []) for i in r.get("Instances", [])]
        if not instances:
            return False, f"EC2 receiver {receiver_instance_id} does not exist"
        state = str(instances[0].get("State", {}).get("Name", "unknown"))
        if state != "running":
            return False, f"EC2 receiver {receiver_instance_id} is {state}"
        if ssm is not None:
            result = ssm.describe_instance_information(
                Filters=[{"Key": "InstanceIds", "Values": [receiver_instance_id]}]
            )
            online = any(item.get("PingStatus") == "Online" for item in result.get("InstanceInformationList", []))
            if not online:
                return False, f"EC2 receiver {receiver_instance_id} is not SSM-online"
        return True, f"EC2 receiver {receiver_instance_id} ({state})"
    except Exception as exc:
        return False, f"EC2 receiver {receiver_instance_id} is unavailable ({type(exc).__name__})"


def verify_data_destination(
    gs: Any,
    profile: object,
    *,
    ec2: Any = None,
    s3: Any = None,
    ssm: Any = None,
    receiver_instance_id: str = "",
) -> DestinationStatus:
    """Return whether the profile has at least one usable data destination."""
    found: list[tuple[str, bool, str]] = []
    for kind, config_id in _config_refs(profile):
        if kind == "s3-recording":
            ok, detail = _check_s3(gs, s3, config_id)
            found.append(("s3", ok, detail))
        elif kind == "dataflow-endpoint":
            ok, detail = _check_ec2(ec2, ssm, receiver_instance_id)
            found.append(("ec2", ok, detail))
    if not found:
        return DestinationStatus(False, "none", "the mission profile has no data destination")
    usable = [item for item in found if item[1]]
    if not usable:
        return DestinationStatus(False, "none", "; ".join(item[2] for item in found))
    kinds = "+".join(sorted({item[0] for item in usable}))
    return DestinationStatus(True, kinds, "; ".join(item[2] for item in found))
