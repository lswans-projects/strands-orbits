"""The agent's side of the guarded path: plan locally, get a person's approval, then reserve through the Gateway.

With the Greenlight guard on, the agent has no direct way to reserve a contact. Its only reserve call goes to an
AgentCore Gateway, where a policy engine (written with AWS Greenlight) checks it, and then to the Lambda that
holds the permission. Approval is still typed on the local terminal; it becomes a one-use grant that the Lambda
reads. If the guard is on but not set up, this module refuses to start. It never falls back to a direct reserve.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from strands import tool

from .errors import ConfigError, OrbitsError
from .grants import GrantError, GrantStore, grant_key, new_grant, utc_text
from .groundstation import ContactTasker, GroundStationError, Region

SESSION_HEADER = "x-amzn-bedrock-agentcore-policy-session-id"
_GATEWAY_URL = re.compile(r"^https://[a-z0-9-]+\.gateway\.bedrock-agentcore\.[a-z0-9-]+\.amazonaws\.com/mcp$")
_TARGET = re.compile(r"^[a-zA-Z0-9-]{1,64}$")


class GatewayError(OrbitsError):
    """The Gateway could not be reached or answered badly."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401
        return None


def _sigv4_headers(url: str, body: bytes, region: str) -> dict[str, str]:
    import boto3
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest

    credentials = boto3.Session().get_credentials()
    if credentials is None:
        raise GatewayError("no AWS credentials for the Gateway")
    request = AWSRequest(method="POST", url=url, data=body, headers={"Content-Type": "application/json"})
    SigV4Auth(credentials.get_frozen_credentials(), "bedrock-agentcore", region).add_auth(request)
    return {k: str(v) for k, v in request.headers.items()}


def _post(url: str, body: bytes, headers: Mapping[str, str]) -> bytes:
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")  # noqa: S310
    try:
        with opener.open(request, timeout=30) as response:  # noqa: S310
            return bytes(response.read(1_000_000))
    except urllib.error.HTTPError as exc:
        return bytes(exc.read(100_000))
    except OSError as exc:
        raise GatewayError(f"could not reach the Gateway: {type(exc).__name__}") from exc


@dataclass
class GatewayClient:
    """Calls Gateway tools over MCP JSON-RPC, signed with SigV4. One session id per task."""

    url: str
    region: str
    target: str = "contacts"
    transport: Callable[[str, bytes, Mapping[str, str]], bytes] = _post
    signer: Callable[[str, bytes, str], dict[str, str]] = _sigv4_headers

    def __post_init__(self) -> None:
        if not _GATEWAY_URL.match(self.url):
            raise ConfigError(
                "the Gateway URL must look like https://<id>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp"
            )
        if not _TARGET.match(self.target):
            raise ConfigError("the Gateway target name has unexpected characters")
        self.session_id = str(uuid.uuid4())

    def new_session(self) -> str:
        """Start a new policy session. Call it once per task, so rules about earlier calls do not carry over."""
        self.session_id = str(uuid.uuid4())
        return self.session_id

    def call(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": f"{self.target}___{tool_name}", "arguments": dict(arguments)},
            }
        ).encode()
        headers = {**self.signer(self.url, body, self.region), SESSION_HEADER: self.session_id}
        raw = self.transport(self.url, body, headers)
        try:
            reply = json.loads(raw)
        except ValueError as exc:
            raise GatewayError("the Gateway sent something that is not JSON") from exc
        if not isinstance(reply, dict):
            raise GatewayError("the Gateway sent an unexpected reply")
        if "error" in reply:
            message = str((reply["error"] or {}).get("message", "denied"))[:300]
            return {"status": "denied_by_gateway", "detail": message}
        result = reply.get("result") or {}
        text = next((c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"), "")
        if result.get("isError"):
            return {"status": "denied_by_gateway", "detail": str(text)[:300]}
        try:
            parsed = json.loads(text)
        except ValueError:
            return {"status": "denied_by_gateway", "detail": "the tool returned text that is not JSON"}
        return parsed if isinstance(parsed, dict) else {"status": "denied_by_gateway", "detail": "unexpected result"}


@dataclass(frozen=True)
class GuardSettings:
    gateway_url: str
    grants_table: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GuardSettings | None:
        """None when the guard is off. A guard that is on but half set up is an error, never a quiet fallback."""
        source = os.environ if env is None else env
        if source.get("ORBITS_GREENLIGHT", "").strip().lower() not in {"1", "true", "yes"}:
            return None
        url = source.get("ORBITS_GATEWAY_URL", "").strip()
        table = source.get("ORBITS_GRANTS_TABLE", "").strip()
        if not url or not table:
            raise ConfigError(
                "the Greenlight guard is on but not set up: set ORBITS_GATEWAY_URL and ORBITS_GRANTS_TABLE "
                "(see docs/greenlight-setup.md), or turn it off with strands-orbits setup --disable greenlight"
            )
        return cls(url, table)


def select_tool(tasker: ContactTasker, env: Mapping[str, str] | None = None) -> tuple[Any, GatewayClient | None]:
    """The Ground Station tool to give the agent, and the Gateway client if the guard is on.

    Every place that builds an agent calls this, so no path can hand the agent a direct reserve while the
    guard is on.
    """
    from .grants import DynamoGrants
    from .groundstation import ground_station_tool

    guard = GuardSettings.from_env(env)
    if guard is None:
        return ground_station_tool(tasker), None
    from .awssetup import from_environment, verify_greenlight

    verify_greenlight(from_environment(env))
    gateway = GatewayClient(guard.gateway_url, tasker.settings.region)
    source = os.environ if env is None else env
    profile = source.get("ORBITS_APPROVER_PROFILE", "").strip()
    client = None
    if profile:  # the person's own credentials write grants; the agent's credentials cannot
        import boto3

        client = boto3.Session(profile_name=profile).client("dynamodb", region_name=tasker.settings.region)
    grants = DynamoGrants(guard.grants_table, client=client, region=tasker.settings.region)
    return guarded_ground_station_tool(tasker, gateway, grants), gateway


def guarded_ground_station_tool(tasker: ContactTasker, gateway: GatewayClient, grants: GrantStore) -> Any:
    """The Strands tool used when the guard is on. It has no direct reserve."""

    settings = tasker.settings

    def _window(candidate_id: str) -> dict[str, str]:
        found = tasker.candidate(candidate_id)
        return {
            "ground_station": found.ground_station,
            "start": utc_text(found.start),
            "end": utc_text(found.end),
        }

    @tool(
        name="orbits_ground_station",
        description=(
            "Plan and reserve REAL AWS Ground Station downlink contacts for NOAA-20 / JPSS-1 (VIIRS), behind a "
            "policy Gateway. Actions: describe, plan, authorize, check, reserve, status, cancel. 'plan' needs "
            "region_json [west,south,east,north] and hours_ahead. 'authorize' needs a candidate_id from 'plan' "
            "and waits for a person to approve on the local terminal. 'reserve' needs the same candidate_id and "
            "works only after 'check' returned authorized true. Never claim a reservation happened unless the "
            "result says status 'reserved'. If the result says denied or denied_by_gateway, report it and stop."
        ),
    )
    def ground_station(
        action: str,
        region_json: str = "",
        hours_ahead: float = 24.0,
        min_coverage: float = 0.5,
        candidate_id: str = "",
        contact_id: str = "",
    ) -> dict[str, Any]:
        """Run one guarded Ground Station action."""
        try:
            if action == "describe":
                return {**tasker.describe(), "guard": "AgentCore Gateway policy"}
            if action == "plan":
                found = tasker.plan(
                    Region.from_json(region_json), hours=float(hours_ahead), min_coverage=float(min_coverage)
                )
                result: dict[str, Any] = {"candidates": [c.as_dict() for c in found], "count": len(found)}
                if tasker.planner.skipped:
                    result["stations_not_queried"] = dict(tasker.planner.skipped)
                return result
            if action == "authorize":
                approved = tasker.authorize(candidate_id)
                if approved.get("status") != "approved":
                    return approved
                start, end = utc_text(approved["start"]), utc_text(approved["end"])
                key = grant_key(approved["ground_station"], start, end, settings.mission_profile_arn, settings.norad_id)
                seconds = int((approved["start"] - tasker.now()).total_seconds()) - 120
                grants.put(
                    new_grant(key, approved["approved_by"], approved["digest"], ttl_seconds=max(30, min(1800, seconds)))
                )
                return {"status": "authorized", "candidate_id": candidate_id, "start": start, "end": end}
            if action == "check":
                return gateway.call("check_authorization", _window(candidate_id))
            if action == "reserve":
                return gateway.call("reserve_contact", _window(candidate_id))
            if action == "status":
                return tasker.status(contact_id)
            if action == "cancel":
                return gateway.call("cancel_contact", {"contact_id": contact_id})
        except (GroundStationError, GrantError, GatewayError) as exc:
            return {"status": "denied", "reason": str(exc)}
        raise ValueError(f"unsupported action {action!r}")

    return ground_station
