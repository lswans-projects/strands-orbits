"""Local stand-in for a validated feed bucket.

The fetch path writes checked records here. An agent can read them without any
network route. A deployment should replace this directory with a private
bucket reached through a VPC endpoint and a bucket policy.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .fetcher import FetchResult
from .tle import TLE

_HOST_PATTERN = re.compile(r"^[a-z0-9.-]{1,253}$")


@dataclass(frozen=True)
class StoredFeed:
    source_host: str
    fetched_at: datetime
    records: tuple[TLE, ...]


class ValidatedFeedStore:
    """Write and read validated TLE records without network access."""

    def __init__(self, root: Path, *, max_bytes: int = 1_048_576) -> None:
        self.root = Path(root)
        self.max_bytes = max_bytes

    def write(self, result: FetchResult, *, fetched_at: datetime | None = None) -> Path:
        if not isinstance(result.source_host, str) or not _HOST_PATTERN.fullmatch(result.source_host):
            raise ValueError("feed store source host is invalid")
        if fetched_at is not None and (
            not isinstance(fetched_at, datetime) or fetched_at.tzinfo is None or fetched_at.utcoffset() is None
        ):
            raise ValueError("feed store timestamp must be timezone-aware")
        timestamp = (fetched_at or datetime.now(UTC)).astimezone(UTC)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        records = []
        for record in result.records:
            checked = TLE(name=record.name, line1=record.line1, line2=record.line2)
            records.append({"name": checked.name, "line1": checked.line1, "line2": checked.line2})
        payload = {
            "version": 1,
            "source_host": result.source_host,
            "fetched_at": timestamp.isoformat(),
            "records": records,
        }
        name = f"{timestamp:%Y%m%dT%H%M%S%fZ}-{uuid.uuid4().hex}.json"
        destination = self.root / name
        temporary = self.root / f".{name}.tmp"
        with temporary.open("x", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        os.chmod(destination, 0o600)
        return destination

    def read(self, path: Path) -> StoredFeed:
        root = self.root.resolve()
        candidate = Path(path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("feed store path is outside the configured root")
        if candidate.suffix != ".json":
            raise ValueError("feed store file must be JSON")
        try:
            raw = candidate.read_bytes()
        except OSError as exc:
            raise ValueError("feed store file cannot be read") from exc
        if len(raw) > self.max_bytes:
            raise ValueError("feed store file exceeds the byte limit")
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("feed store file is not valid JSON") from exc
        if not isinstance(payload, dict) or set(payload) != {"version", "source_host", "fetched_at", "records"}:
            raise ValueError("feed store document has an unexpected shape")
        version = payload["version"]
        if isinstance(version, bool) or not isinstance(version, int) or version != 1:
            raise ValueError("feed store version is not supported")
        source_host = payload["source_host"]
        if not isinstance(source_host, str) or not _HOST_PATTERN.fullmatch(source_host):
            raise ValueError("feed store source host is invalid")
        try:
            fetched_at = datetime.fromisoformat(payload["fetched_at"])
        except (TypeError, ValueError) as exc:
            raise ValueError("feed store timestamp is invalid") from exc
        if fetched_at.tzinfo is None:
            raise ValueError("feed store timestamp must be timezone-aware")
        raw_records = payload["records"]
        if not isinstance(raw_records, list):
            raise ValueError("feed store records must be a list")
        records = []
        for raw_record in raw_records:
            if not isinstance(raw_record, dict) or set(raw_record) != {"name", "line1", "line2"}:
                raise ValueError("feed store record has an unexpected shape")
            records.append(
                TLE(
                    name=raw_record["name"],
                    line1=raw_record["line1"],
                    line2=raw_record["line2"],
                )
            )
        return StoredFeed(
            source_host=source_host,
            fetched_at=fetched_at.astimezone(UTC),
            records=tuple(records),
        )

    def list_feeds(self) -> tuple[Path, ...]:
        if not self.root.exists():
            return ()
        return tuple(sorted(path for path in self.root.glob("*.json") if path.is_file()))
