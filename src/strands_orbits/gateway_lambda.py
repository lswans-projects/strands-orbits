"""The tools behind an AgentCore Gateway: check_authorization, reserve_contact, cancel_contact.

This Lambda is the only thing that holds ``groundstation:ReserveContact``. It reserves a contact only for a
window a person already approved (a grant), once, for the configured downlink-only mission profile and an
allow-listed satellite. AWS Greenlight can add an outside rule on top; these checks stay here either way.

It must run with only the standard library and boto3, so it imports nothing from the rest of the package.
The deploy step zips this file and ``grants.py`` side by side (``strands-orbits greenlight package``).
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

try:  # inside the package
    from .grants import DynamoGrants, GrantError, GrantStore, grant_key, parse_utc, utc_text
except ImportError:  # inside the Lambda zip, where both files sit at the top level
    from grants import (  # type: ignore[import-not-found,no-redef]
        DynamoGrants,
        GrantError,
        GrantStore,
        grant_key,
        parse_utc,
        utc_text,
    )

ALLOWED_NORAD_IDS = (43013,)  # reviewed public-broadcast satellites only
_ALLOWED_CONFIG_TYPES = {"antenna-downlink", "antenna-downlink-demod-decode", "dataflow-endpoint", "s3-recording"}
_CONTACT_ID = re.compile(r"^[0-9a-f-]{36}$")
_STATION = re.compile(r"^[A-Za-z0-9 ._-]{1,64}$")
_TOOLS = ("check_authorization", "reserve_contact", "cancel_contact")


_WINDOW_PROPERTIES = {
    "ground_station": {"type": "string", "description": "The ground station name from the plan, for example Ohio 1."},
    "start": {"type": "string", "description": "Contact start, UTC, like 2026-12-20T07:37:00Z."},
    "end": {"type": "string", "description": "Contact end, UTC, like 2026-12-20T07:46:00Z."},
}

# What the Gateway shows the agent and what Greenlight reads. One source for both.
TOOL_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "check_authorization",
        "description": "Read-only. Says whether a person approved this exact contact window and the approval is "
        "still valid. Call it before reserve_contact. It returns authorized true or false.",
        "inputSchema": {
            "type": "object",
            "properties": _WINDOW_PROPERTIES,
            "required": ["ground_station", "start", "end"],
        },
    },
    {
        "name": "reserve_contact",
        "description": "Reserve one real AWS Ground Station downlink contact for the exact window a person approved. "
        "It is refused unless that approval exists. Each approval works once.",
        "inputSchema": {
            "type": "object",
            "properties": _WINDOW_PROPERTIES,
            "required": ["ground_station", "start", "end"],
        },
    },
    {
        "name": "cancel_contact",
        "description": "Cancel a contact this system reserved. It refuses contacts it did not reserve.",
        "inputSchema": {
            "type": "object",
            "properties": {"contact_id": {"type": "string", "description": "The contact id from reserve_contact."}},
            "required": ["contact_id"],
        },
    },
]


class Refused(Exception):
    """The request breaks a rule. The message is safe to show the agent."""


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def verify_downlink_only(profile: Mapping[str, Any]) -> None:
    """Same rule as the local tool: a plain downlink, nothing that can send to a satellite. Fails closed."""
    edges = profile.get("dataflowEdges") or []
    if not edges:
        raise Refused("mission profile has no dataflow edges")
    downlink = False
    for edge in edges:
        for arn in edge:
            match = re.match(r"^arn:aws[a-z-]*:groundstation:[a-z0-9-]+:\d{12}:config/([a-z0-9-]+)/", str(arn))
            if match is None:
                raise Refused("mission profile has an unrecognised config ARN")
            kind = match.group(1)
            if "uplink" in kind:
                raise Refused("mission profile has an uplink path; this tool is downlink-only")
            if kind not in _ALLOWED_CONFIG_TYPES:
                raise Refused(f"mission profile config type {kind!r} is not reviewed")
            downlink = downlink or kind.startswith("antenna-downlink")
    if not downlink:
        raise Refused("mission profile has no antenna downlink")


class Tools:
    def __init__(
        self,
        store: GrantStore,
        groundstation: Any,
        scheduler: Any = None,
        ec2: Any = None,
        now: Any = None,
    ) -> None:
        self.store = store
        self.gs = groundstation
        self.scheduler = scheduler
        self.ec2 = ec2
        self.now = now or (lambda: datetime.now(UTC))
        self.profile_arn = _env("MISSION_PROFILE_ARN")
        self.satellite_arn = _env("SATELLITE_ARN")
        self.norad_id = int(_env("NORAD_ID", "43013"))
        self.station = _env("GROUND_STATION", "Ohio 1")
        listed = [n.strip() for n in _env("GROUND_STATIONS").split(",") if n.strip()]
        self.stations = tuple(dict.fromkeys([self.station, *listed]))  # the primary first, no repeats
        if len(self.stations) > 6 or not all(_STATION.match(n) for n in self.stations):
            raise Refused("the ground station list is not valid")
        self.max_seconds = int(_env("MAX_CONTACT_SECONDS", "900"))
        self.max_pending = int(_env("MAX_PENDING_CONTACTS", "3"))
        self.receiver = _env("RECEIVER_INSTANCE_ID")
        self.scheduler_role = _env("SCHEDULER_ROLE_ARN")
        self.schedule_group = _env("SCHEDULER_GROUP", "strands-orbits")
        self.lead_minutes = int(_env("RECEIVER_LEAD_MINUTES", "15"))
        self.stop_minutes = int(_env("RECEIVER_STOP_MINUTES", "25"))
        if not (self.profile_arn and self.satellite_arn):
            raise Refused("the tool is not configured")
        if self.norad_id not in ALLOWED_NORAD_IDS:
            raise Refused("this satellite is not allowed")

    # ---------------------------------------------------------------------------------------- inputs
    def _window(self, args: Mapping[str, Any]) -> tuple[str, str, str, datetime, datetime]:
        station = str(args.get("ground_station", ""))
        if station not in self.stations:
            raise Refused("unknown ground station")
        try:
            start_text, end_text = str(args.get("start", "")), str(args.get("end", ""))
            start, end = parse_utc(start_text), parse_utc(end_text)
        except GrantError as exc:
            raise Refused(str(exc)) from exc
        seconds = (end - start).total_seconds()
        if seconds <= 0 or seconds > self.max_seconds:
            raise Refused(f"a contact must last between 1 and {self.max_seconds} seconds")
        return station, start_text, end_text, start, end

    def _key(self, station: str, start: str, end: str) -> str:
        return grant_key(station, start, end, self.profile_arn, self.norad_id)

    # ---------------------------------------------------------------------------------------- tools
    def check_authorization(self, args: Mapping[str, Any]) -> dict[str, Any]:
        station, start, end, _, _ = self._window(args)
        grant = self.store.get(self._key(station, start, end))
        now = self.now().timestamp()
        if grant is None or not grant.live(now):
            return {"authorized": False, "reason": "no live human authorization for this exact window"}
        return {"authorized": True, "approved_by": grant.approved_by, "expires_in_seconds": int(grant.expires_at - now)}

    def reserve_contact(self, args: Mapping[str, Any]) -> dict[str, Any]:
        station, start_text, end_text, start, end = self._window(args)
        if start <= self.now() + timedelta(minutes=2):
            raise Refused("contact starts too soon to reserve")
        key = self._key(station, start_text, end_text)
        profile = self.gs.get_mission_profile(missionProfileId=self.profile_arn.rsplit("/", 1)[1])
        verify_downlink_only(profile)
        if self._pending() >= self.max_pending:
            raise Refused(f"already {self.max_pending} pending contacts; cancel one first")
        try:
            grant = self.store.consume(key, self.now().timestamp())
        except GrantError as exc:
            raise Refused(str(exc)) from exc
        try:
            reserved = self.gs.reserve_contact(
                missionProfileArn=self.profile_arn,
                satelliteArn=self.satellite_arn,
                groundStation=station,
                startTime=start,
                endTime=end,
                tags={"orbits-request": grant.digest[:32], "orbits-approved-by": grant.approved_by[:64]},
            )
        except Exception:
            self.store.release(key)  # nothing was booked, so the person's approval is still good
            raise
        contact_id = str(reserved["contactId"])
        result: dict[str, Any] = {
            "status": "reserved",
            "contact_id": contact_id,
            "start": start_text,
            "end": end_text,
            "approved_by": grant.approved_by,
        }
        try:
            result["receiver"] = self._schedule_receiver(contact_id, profile, start, end)
        except Exception as exc:
            self.gs.cancel_contact(contactId=contact_id)  # never leave a paid contact behind a broken setup
            self._delete_schedules(contact_id)
            raise Refused(f"reservation cancelled because setup failed: {type(exc).__name__}") from exc
        return result

    def cancel_contact(self, args: Mapping[str, Any]) -> dict[str, Any]:
        contact_id = str(args.get("contact_id", ""))
        if not _CONTACT_ID.match(contact_id):
            raise Refused("contact_id is malformed")
        contact = self.gs.describe_contact(contactId=contact_id)
        if "orbits-request" not in (contact.get("tags") or {}):
            raise Refused("this contact was not reserved by Strands Orbits; refusing to cancel it")
        self.gs.cancel_contact(contactId=contact_id)
        self._delete_schedules(contact_id)
        return {"status": "cancelled", "contact_id": contact_id}

    # ---------------------------------------------------------------------------------------- helpers
    def _pending(self) -> int:
        now = self.now()
        total = 0
        for station in self.stations:
            page = self.gs.list_contacts(
                statusList=["SCHEDULING", "SCHEDULED", "PASS", "PREPASS"],
                missionProfileArn=self.profile_arn,
                satelliteArn=self.satellite_arn,
                groundStation=station,
                startTime=now - timedelta(hours=1),
                endTime=now + timedelta(days=14),
                maxResults=100,
            )
            total += len(page.get("contactList", []))
        return total

    def _names(self, contact_id: str) -> tuple[str, str]:
        short = contact_id.replace("-", "")[:12]
        return f"orbits-gs-start-{short}", f"orbits-gs-stop-{short}"

    def _schedule_receiver(
        self, contact_id: str, profile: Mapping[str, Any], start: datetime, end: datetime
    ) -> dict[str, str]:
        if not self.receiver:
            return {"managed": "no"}
        if self.scheduler is None or self.ec2 is None or not self.scheduler_role:
            raise Refused("receiver scheduling is not configured")
        pre = int(profile.get("contactPrePassDurationSeconds", 240))
        post = int(profile.get("contactPostPassDurationSeconds", 180))
        begin = start - timedelta(seconds=pre, minutes=self.lead_minutes)
        stop = end + timedelta(seconds=post, minutes=self.stop_minutes)
        start_name, stop_name = self._names(contact_id)
        payload = '{"InstanceIds": ["' + self.receiver + '"]}'
        out: dict[str, str] = {}
        if begin <= self.now() + timedelta(minutes=1):
            self.ec2.start_instances(InstanceIds=[self.receiver])
            out["start"] = "started now (contact is soon)"
        else:
            self._create_schedule(start_name, begin, "startInstances", payload)
            out["start"] = f"{start_name} at {utc_text(begin)}"
        self._create_schedule(stop_name, stop, "stopInstances", payload)
        out["stop"] = f"{stop_name} at {utc_text(stop)}"
        return out

    def _create_schedule(self, name: str, when: datetime, action: str, payload: str) -> None:
        self.scheduler.create_schedule(
            Name=name,
            GroupName=self.schedule_group,
            ScheduleExpression=f"at({when:%Y-%m-%dT%H:%M:%S})",
            ScheduleExpressionTimezone="UTC",
            FlexibleTimeWindow={"Mode": "OFF"},
            ActionAfterCompletion="DELETE",
            Target={
                "Arn": f"arn:aws:scheduler:::aws-sdk:ec2:{action}",
                "RoleArn": self.scheduler_role,
                "Input": payload,
            },
        )

    def _delete_schedules(self, contact_id: str) -> None:
        if self.scheduler is None:
            return
        for name in self._names(contact_id):
            with contextlib.suppress(Exception):  # already gone or never created
                self.scheduler.delete_schedule(Name=name, GroupName=self.schedule_group)


def tool_name(context: Any) -> str:
    """The gateway names the tool in the Lambda client context, as ``<target>___<tool>``."""
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    full = str(custom.get("bedrockAgentCoreToolName", ""))
    return full.rsplit("___", 1)[-1]


def handler(event: Any, context: Any, *, tools: Tools | None = None) -> dict[str, Any]:
    """Lambda entry point. Never raises for a refusal: it returns a denied result the agent can read."""
    name = tool_name(context)
    if name not in _TOOLS:
        return {"status": "denied", "reason": "unknown tool"}
    try:
        if tools is None:
            import boto3

            region = _env("AWS_REGION") or _env("AWS_DEFAULT_REGION") or "us-east-2"
            tools = Tools(
                DynamoGrants(_env("GRANTS_TABLE"), region=region),
                boto3.client("groundstation", region_name=region),
                boto3.client("scheduler", region_name=region),
                boto3.client("ec2", region_name=region),
            )
        args = event if isinstance(event, Mapping) else {}
        return getattr(tools, name)(args)  # type: ignore[no-any-return]
    except Refused as exc:
        return {"status": "denied", "reason": str(exc)}
