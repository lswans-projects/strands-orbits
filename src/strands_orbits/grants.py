"""Authorization grants: the fact a person approved one exact contact window.

A grant is written by the person's own credentials after they type the approval code. The agent's
credentials can read nothing here and write nothing here. The gateway tool reads a grant and uses it up
once. This file uses only the standard library and (lazily) boto3, so it also runs inside the gateway Lambda.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class GrantError(Exception):
    """A grant is missing, expired, used, or malformed."""


def utc_text(value: datetime) -> str:
    """One canonical spelling of a time, so the same window always gives the same grant key."""
    if value.tzinfo is None:
        raise GrantError("times must carry a time zone")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: str) -> datetime:
    if not isinstance(text, str) or not _TIME.match(text):
        raise GrantError("time must look like 2026-12-20T07:37:00Z")
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def grant_key(ground_station: str, start: str, end: str, mission_profile_arn: str, norad_id: int) -> str:
    """The grant id for one exact window. Any change to the window changes the id."""
    parse_utc(start)
    parse_utc(end)
    raw = "|".join((ground_station, start, end, mission_profile_arn, str(int(norad_id))))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Grant:
    grant_id: str
    approved_by: str
    expires_at: int  # epoch seconds
    digest: str
    used: bool = False

    def live(self, now: float) -> bool:
        return not self.used and self.expires_at > now


class GrantStore:
    """Interface: put (person), get (read), consume and release (tool)."""

    def put(self, grant: Grant) -> None:
        raise NotImplementedError

    def get(self, grant_id: str) -> Grant | None:
        raise NotImplementedError

    def consume(self, grant_id: str, now: float) -> Grant:
        """Use the grant up, once. Raises GrantError if it is missing, expired or already used."""
        raise NotImplementedError

    def release(self, grant_id: str) -> None:
        """Give a consumed grant back when the reservation failed before it reached AWS."""
        raise NotImplementedError


@dataclass
class MemoryGrants(GrantStore):
    """For tests and local trials."""

    items: dict[str, Grant] = field(default_factory=dict)

    def put(self, grant: Grant) -> None:
        self.items[grant.grant_id] = grant

    def get(self, grant_id: str) -> Grant | None:
        return self.items.get(grant_id)

    def consume(self, grant_id: str, now: float) -> Grant:
        grant = self.items.get(grant_id)
        if grant is None or not grant.live(now):
            raise GrantError("no live authorization for this window")
        self.items[grant_id] = Grant(grant.grant_id, grant.approved_by, grant.expires_at, grant.digest, used=True)
        return grant

    def release(self, grant_id: str) -> None:
        grant = self.items.get(grant_id)
        if grant is not None:
            self.items[grant_id] = Grant(grant.grant_id, grant.approved_by, grant.expires_at, grant.digest, used=False)


class DynamoGrants(GrantStore):
    """DynamoDB-backed. Table key: grant_id (S). Turn on TTL for expires_at to clean up old items."""

    def __init__(self, table: str, client: Any = None, region: str | None = None) -> None:
        if client is None:
            import boto3  # lazy: the aws extra is optional

            client = boto3.client("dynamodb", region_name=region)
        self._client = client
        self._table = table

    def put(self, grant: Grant) -> None:
        self._client.put_item(
            TableName=self._table,
            Item={
                "grant_id": {"S": grant.grant_id},
                "approved_by": {"S": grant.approved_by},
                "expires_at": {"N": str(int(grant.expires_at))},
                "digest": {"S": grant.digest},
                "used": {"BOOL": grant.used},
            },
        )

    def get(self, grant_id: str) -> Grant | None:
        found = self._client.get_item(TableName=self._table, Key={"grant_id": {"S": grant_id}}, ConsistentRead=True)
        item = found.get("Item")
        if not item:
            return None
        return Grant(
            grant_id=item["grant_id"]["S"],
            approved_by=item["approved_by"]["S"],
            expires_at=int(item["expires_at"]["N"]),
            digest=item["digest"]["S"],
            used=bool(item.get("used", {}).get("BOOL", False)),
        )

    def consume(self, grant_id: str, now: float | None = None) -> Grant:
        moment = int(time.time() if now is None else now)
        try:
            result = self._client.update_item(
                TableName=self._table,
                Key={"grant_id": {"S": grant_id}},
                UpdateExpression="SET #u = :t",
                ConditionExpression="attribute_exists(grant_id) AND #u = :f AND expires_at > :now",
                ExpressionAttributeNames={"#u": "used"},
                ExpressionAttributeValues={":t": {"BOOL": True}, ":f": {"BOOL": False}, ":now": {"N": str(moment)}},
                ReturnValues="ALL_OLD",
            )
        except Exception as exc:
            if type(exc).__name__ == "ConditionalCheckFailedException":
                raise GrantError("no live authorization for this window") from exc
            raise
        item = result["Attributes"]
        return Grant(
            grant_id=item["grant_id"]["S"],
            approved_by=item["approved_by"]["S"],
            expires_at=int(item["expires_at"]["N"]),
            digest=item["digest"]["S"],
        )

    def release(self, grant_id: str) -> None:
        self._client.update_item(
            TableName=self._table,
            Key={"grant_id": {"S": grant_id}},
            UpdateExpression="SET #u = :f",
            ConditionExpression="attribute_exists(grant_id)",
            ExpressionAttributeNames={"#u": "used"},
            ExpressionAttributeValues={":f": {"BOOL": False}},
        )


def new_grant(
    key: str,
    approved_by: str,
    digest: str,
    *,
    ttl_seconds: int,
    clock: Callable[[], float] = time.time,
) -> Grant:
    if not 30 <= ttl_seconds <= 3600:
        raise GrantError("a grant must last between 30 seconds and one hour")
    return Grant(key, approved_by[:64], int(clock()) + ttl_seconds, digest[:32])
