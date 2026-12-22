"""Create the S3 bucket that holds the Greenlight tools Lambda zip.

The command is explicit: it creates one bucket with public access blocked,
SSE-S3 encryption, versioning and bucket-owner-enforced ownership. It never
uploads the zip.
"""

from __future__ import annotations

import re
from typing import Any

from .errors import OrbitsError

_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


class BucketError(OrbitsError):
    """The code bucket could not be created or secured."""


def validate_bucket_name(name: str) -> str:
    if not _BUCKET_NAME.match(name) or ".." in name or ".-" in name or "-." in name:
        raise BucketError("bucket must be 3-63 lowercase letters, digits, dots or hyphens")
    return name


def create_code_bucket(
    bucket: str,
    *,
    profile: str,
    region: str,
    client: Any = None,
) -> dict[str, Any]:
    """Create and secure one code bucket. Return its name, region and whether it was new."""
    validate_bucket_name(bucket)
    if not profile:
        raise BucketError("choose an AWS profile with --profile or strands-orbits setup")
    if client is None:
        try:
            import boto3
        except ImportError as exc:
            raise BucketError("the AWS packages are missing. Install strands-orbits with the aws extra") from exc
        client = boto3.Session(profile_name=profile).client("s3", region_name=region)

    created = True
    try:
        kwargs: dict[str, Any] = {"Bucket": bucket}
        if region != "us-east-1":
            kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
        client.create_bucket(**kwargs)
    except Exception as exc:  # noqa: BLE001 - boto3 errors carry the useful code
        code = ""
        response = getattr(exc, "response", None)
        if isinstance(response, dict):
            code = str(response.get("Error", {}).get("Code", ""))
        if code == "BucketAlreadyOwnedByYou":
            created = False
        elif code == "BucketAlreadyExists":
            raise BucketError("that bucket name is already used by another AWS account") from exc
        else:
            raise BucketError(f"could not create bucket: {code or type(exc).__name__}") from exc

    try:
        client.put_public_access_block(
            Bucket=bucket,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
        client.put_bucket_encryption(
            Bucket=bucket,
            ServerSideEncryptionConfiguration={
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
            },
        )
        client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        client.put_bucket_ownership_controls(
            Bucket=bucket,
            OwnershipControls={"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
        )
        client.get_waiter("bucket_exists").wait(Bucket=bucket)
    except Exception as exc:  # noqa: BLE001 - report the operation that failed
        raise BucketError(f"bucket could not be secured: {type(exc).__name__}") from exc
    return {"bucket": bucket, "region": region, "created": created}
