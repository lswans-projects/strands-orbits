"""Follow a contact's data from the antenna to GeoNeMo, one stage at a time.

Stages, in order. Each is its own call, so a person, an agent or a policy (AWS Greenlight) can act between them:

1. ``check_contact_complete``: did the contact finish, and did data land in the capture folder?
2. ``start_processing``: start the processing run for that contact (costs money; needs approval; once per contact).
3. ``check_processing``: where is the run?
4. ``list_products``: what did it write?
(Registering the result in GeoNeMo is the geoprocessing server's ``export_stac_item``.)

AWS is reached through clients you pass in, so tests use fakes and nothing here calls AWS on import.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .errors import ConfigError, OrbitsError
from .ledger import Ledger

CONTACT_ID = re.compile(r"^[0-9a-f-]{36}$")
DONE_STATES = {"COMPLETED"}
FAILED_STATES = {"FAILED", "FAILED_TO_SCHEDULE", "AWS_FAILED", "AWS_CANCELLED", "CANCELLED"}
LIVE_RUN_STATES = {"RUNNING", "SUCCEEDED"}  # a run in either state means "already started"


class PipelineError(OrbitsError):
    """A pipeline request was refused or a lookup failed."""


def _utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)


def valid_contact(contact_id: str) -> str:
    if not CONTACT_ID.match(contact_id or ""):
        raise PipelineError("contact_id is malformed")
    return contact_id


@dataclass(frozen=True)
class PipelineSettings:
    region: str = "us-east-2"
    data_bucket: str = ""
    output_prefix: str = ""  # where runs write: <prefix><contact id>/<run id>/
    capture_prefix: str = ""  # where the receiver writes captures (named by time, not by contact)
    state_machine_arn: str = ""
    phase3: str = "nodd"  # nodd | cspp | none
    receiver_instance_id: str = ""
    min_capture_bytes: int = 1_000_000
    capture_slack_minutes: int = 10  # captures may start before and end after the contact window

    def __post_init__(self) -> None:
        if self.phase3 not in {"nodd", "cspp", "none"}:
            raise ConfigError("phase3 must be nodd, cspp or none")
        if self.min_capture_bytes < 1:
            raise ConfigError("min_capture_bytes must be positive")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PipelineSettings:
        source = os.environ if env is None else env

        def text(name: str, default: str = "") -> str:
            return source.get(name, default).strip()

        def folder(value: str) -> str:
            return value if not value or value.endswith("/") else value + "/"

        return cls(
            region=text("ORBITS_GS_REGION", "us-east-2"),
            data_bucket=text("ORBITS_PIPELINE_BUCKET"),
            output_prefix=folder(text("ORBITS_PIPELINE_OUTPUT_PREFIX")),
            capture_prefix=folder(text("ORBITS_PIPELINE_CAPTURE_PREFIX")),
            state_machine_arn=text("ORBITS_GS_PIPELINE_STATE_MACHINE_ARN"),
            phase3=text("ORBITS_PIPELINE_PHASE3", "nodd"),
            receiver_instance_id=text("ORBITS_GS_RECEIVER_INSTANCE_ID"),
            min_capture_bytes=int(text("ORBITS_PIPELINE_MIN_CAPTURE_BYTES", "1000000")),
        )


@dataclass
class PipelineClients:
    groundstation: Any
    s3: Any
    stepfunctions: Any
    ec2: Any = None


def aws_pipeline_clients(region: str) -> PipelineClients:
    from .awssetup import require_profile

    require_profile()  # orchestration needs a working profile
    import boto3  # lazy: the aws extra is optional

    return PipelineClients(
        boto3.client("groundstation", region_name=region),
        boto3.client("s3", region_name=region),
        boto3.client("stepfunctions", region_name=region),
        boto3.client("ec2", region_name=region),
    )


class Pipeline:
    def __init__(
        self,
        settings: PipelineSettings,
        clients: PipelineClients,
        *,
        ledger: Ledger | None = None,
        now: Any = None,
    ) -> None:
        self.settings, self.clients = settings, clients
        self.ledger = ledger or Ledger()
        self.now = now or (lambda: datetime.now(UTC))

    # ----------------------------------------------------------------------------------------- reads
    def contact(self, contact_id: str) -> dict[str, Any]:
        found = self.clients.groundstation.describe_contact(contactId=valid_contact(contact_id))
        return {
            "contact_id": contact_id,
            "status": found.get("contactStatus"),
            "start": _utc(found["startTime"]).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": _utc(found["endTime"]).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ground_station": found.get("groundStation"),
        }

    def _objects(self, prefix: str, limit: int = 1000) -> list[dict[str, Any]]:
        if not self.settings.data_bucket:
            raise PipelineError("no data bucket is set. Set ORBITS_PIPELINE_BUCKET")
        found: list[dict[str, Any]] = []
        token: str | None = None
        while len(found) < limit:
            args: dict[str, Any] = {"Bucket": self.settings.data_bucket, "Prefix": prefix, "MaxKeys": 1000}
            if token:
                args["ContinuationToken"] = token
            page = self.clients.s3.list_objects_v2(**args)
            found.extend(page.get("Contents", []))
            token = page.get("NextContinuationToken")
            if not token:
                break
        return found[:limit]

    def capture_files(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Capture objects written during the contact (plus slack). Captures are named by time, not by contact."""
        if not self.settings.capture_prefix:
            raise PipelineError("no capture folder is set. Set ORBITS_PIPELINE_CAPTURE_PREFIX")
        slack = timedelta(minutes=self.settings.capture_slack_minutes)
        files = []
        for item in self._objects(self.settings.capture_prefix):
            modified = _utc(item["LastModified"])
            if start - slack <= modified <= end + slack + timedelta(minutes=20):
                files.append(
                    {
                        "key": item["Key"],
                        "bytes": int(item["Size"]),
                        "modified": modified.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                )
        return files

    def check_contact_complete(self, contact_id: str) -> dict[str, Any]:
        info = self.contact(contact_id)
        out: dict[str, Any] = {
            **info,
            "complete": info["status"] in DONE_STATES,
            "failed": info["status"] in FAILED_STATES,
        }
        if self.settings.capture_prefix and self.settings.data_bucket:
            files = self.capture_files(_utc(info["start"]), _utc(info["end"]))
            total = sum(f["bytes"] for f in files)
            out["captured"] = total >= self.settings.min_capture_bytes
            out["capture_bytes"] = total
            out["capture_files"] = [f["key"] for f in files][:10]
        else:
            out["captured"] = None
            out["note"] = "capture check skipped: set ORBITS_PIPELINE_BUCKET and ORBITS_PIPELINE_CAPTURE_PREFIX"
        return out

    def find_run(self, contact_id: str) -> dict[str, Any] | None:
        if not self.settings.state_machine_arn:
            raise PipelineError("no pipeline is set. Set ORBITS_GS_PIPELINE_STATE_MACHINE_ARN")
        runs = self.clients.stepfunctions.list_executions(
            stateMachineArn=self.settings.state_machine_arn, maxResults=50
        )
        for run in runs.get("executions", []):
            detail = self.clients.stepfunctions.describe_execution(executionArn=run["executionArn"])
            try:
                started_for = json.loads(detail.get("input", "{}")).get("contactId")
            except ValueError:
                continue
            if started_for == contact_id:
                return {
                    "execution": run["name"],
                    "execution_arn": run["executionArn"],
                    "status": run["status"],
                    "started": str(run["startDate"]),
                }
        return None

    def check_processing(self, contact_id: str) -> dict[str, Any]:
        run = self.find_run(valid_contact(contact_id))
        return {"contact_id": contact_id, **(run or {"status": "no run yet"})}

    def list_products(self, contact_id: str) -> dict[str, Any]:
        prefix = f"{self.settings.output_prefix}{valid_contact(contact_id)}/"
        runs: dict[str, dict[str, Any]] = {}
        for item in self._objects(prefix):
            run_id, _, rest = item["Key"][len(prefix) :].partition("/")
            entry = runs.setdefault(run_id, {"run": run_id, "files": 0, "bytes": 0, "stac": None, "geotiffs": []})
            entry["files"] += 1
            entry["bytes"] += int(item["Size"])
            if rest.endswith("_stac.json"):
                entry["stac"] = f"s3://{self.settings.data_bucket}/{item['Key']}"
            elif rest.endswith(".tif") and "science" in rest:
                entry["geotiffs"].append(f"s3://{self.settings.data_bucket}/{item['Key']}")
        return {"contact_id": contact_id, "runs": sorted(runs.values(), key=lambda r: r["run"])}

    # ---------------------------------------------------------------------------------------- actions
    def ensure_receiver(self) -> dict[str, Any]:
        """If the receiver instance is stopped, start it. The reservation already approved this exact action."""
        instance = self.settings.receiver_instance_id
        if not instance or self.clients.ec2 is None:
            return {"receiver": "not managed here"}
        described = self.clients.ec2.describe_instances(InstanceIds=[instance])
        state = str(described["Reservations"][0]["Instances"][0]["State"]["Name"])
        if state in {"stopped", "stopping"}:
            self.clients.ec2.start_instances(InstanceIds=[instance])
            return {"receiver": "was " + state + "; started it now"}
        return {"receiver": state}

    def start_processing(self, contact_id: str, approver: Any, *, pre_approved_by: str = "") -> dict[str, Any]:
        """Start the processing run for one finished contact. Once per contact. Costs money."""
        valid_contact(contact_id)
        if not self.settings.state_machine_arn:
            raise PipelineError("no pipeline is set. Set ORBITS_GS_PIPELINE_STATE_MACHINE_ARN")
        report = self.check_contact_complete(contact_id)
        if not report["complete"]:
            return {"status": "denied", "reason": f"the contact is {report['status']}, not COMPLETED"}
        if report.get("captured") is False:
            return {
                "status": "denied",
                "reason": f"only {report['capture_bytes']} bytes were captured; nothing to process",
            }
        existing = self.find_run(contact_id)
        if existing and existing["status"] in LIVE_RUN_STATES:
            return {**existing, "run_status": existing["status"], "status": "already_started"}
        approved_by = pre_approved_by
        if not approved_by:
            summary = (
                f"Start the processing run for contact {contact_id}.\n"
                f"It runs SageMaker Processing jobs and Lambda functions in your account and costs money.\n"
                f"Pipeline {self.settings.state_machine_arn.rsplit(':', 1)[-1]}, phase 3 mode {self.settings.phase3}."
            )
            code = re.sub(r"[^0-9a-f]", "", contact_id)[:6]
            approved_by = approver.approve(summary, code, 300) or ""
        if not approved_by:
            self.ledger.append("processing_denied", contact_id=contact_id)
            return {"status": "denied", "reason": "no human approval"}
        name = f"orbits-{contact_id}-{self.now():%Y%m%d%H%M%S}"
        started = self.clients.stepfunctions.start_execution(
            stateMachineArn=self.settings.state_machine_arn,
            name=name,
            input=json.dumps({"contactId": contact_id, "phase3": self.settings.phase3}),
        )
        self.ledger.append("processing_started", contact_id=contact_id, execution=name, approved_by=approved_by)
        return {
            "status": "started",
            "execution": name,
            "execution_arn": started.get("executionArn"),
            "approved_by": approved_by,
        }
