"""Strict TLE and OMM feed parsing.

Feed text is data, never instructions. The parser returns records only after
the whole feed validates; no sink or tool runs for a rejected feed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from .errors import TLEError
from .omm import OMMRecord
from .text_security import validate_public_name
from .tle import TLE


class FeedRejected(Exception):
    """A feed failed validation. The message never includes the raw feed."""

    def __init__(self, reason: str, *, host: str | None = None, record_index: int | None = None) -> None:
        self.reason = reason
        self.host = host
        self.record_index = record_index
        suffix = f" at record {record_index}" if record_index is not None else ""
        super().__init__(f"{reason}{suffix}")


@dataclass(frozen=True)
class FeedAuditEntry:
    timestamp: datetime
    outcome: str
    reason: str
    host: str | None = None
    record_count: int = 0
    source: str = "feed"

    def __str__(self) -> str:
        return f"{self.timestamp.isoformat()} {self.outcome} {self.source} host={self.host or '-'} {self.reason}"


def _audit(audit: list[FeedAuditEntry] | None, entry: FeedAuditEntry) -> None:
    if audit is not None:
        audit.append(entry)


def _entry(outcome: str, reason: str, *, host: str | None = None, record_count: int = 0) -> FeedAuditEntry:
    return FeedAuditEntry(
        timestamp=datetime.now(UTC),
        outcome=outcome,
        reason=reason,
        host=host,
        record_count=record_count,
    )


def _decode(data: str | bytes, *, max_bytes: int) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > max_bytes:
        raise FeedRejected(f"feed exceeds the {max_bytes}-byte limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FeedRejected("feed is not valid UTF-8") from exc
    if "\x00" in text or any(ord(char) < 32 and char not in "\n\r\t" for char in text):
        raise FeedRejected("feed contains control characters")
    return text


def _lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n")
    if "\r" in normalized:
        raise FeedRejected("feed contains an unsupported carriage return")
    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or any(line == "" for line in lines):
        raise FeedRejected("feed contains an empty line")
    return lines


def _finish[T](records: list[T], audit: list[FeedAuditEntry] | None, sink: Callable[[T], None] | None) -> list[T]:
    if sink is not None:
        for record in records:
            sink(record)
    _audit(audit, _entry("accepted", "feed validated", record_count=len(records)))
    return records


def parse_tle_feed(
    data: str | bytes,
    *,
    max_records: int = 100,
    max_bytes: int = 1_048_576,
    audit: list[FeedAuditEntry] | None = None,
    sink: Callable[[TLE], None] | None = None,
) -> list[TLE]:
    """Parse two-line and three-line TLE records. Never returns partial data."""

    try:
        text = _decode(data, max_bytes=max_bytes)
        lines = _lines(text)
        records: list[TLE] = []
        index = 0
        while index < len(lines):
            if len(records) >= max_records:
                raise FeedRejected(f"feed exceeds the {max_records}-record limit")
            name = ""
            if not lines[index].startswith("1 "):
                try:
                    name = validate_public_name(lines[index], field="TLE name")
                except ValueError as exc:
                    raise FeedRejected(str(exc), record_index=len(records)) from exc
                index += 1
            if index + 1 >= len(lines) or not lines[index].startswith("1 ") or not lines[index + 1].startswith("2 "):
                raise FeedRejected("TLE record is missing its two element lines", record_index=len(records))
            try:
                records.append(TLE(name=name, line1=lines[index], line2=lines[index + 1]))
            except TLEError as exc:
                raise FeedRejected(str(exc), record_index=len(records)) from exc
            index += 2
        if not records:
            raise FeedRejected("feed contains no TLE records")
        return _finish(records, audit, sink)
    except FeedRejected as exc:
        _audit(audit, _entry("rejected", exc.reason, record_count=0))
        raise
    except Exception as exc:
        _audit(audit, _entry("rejected", "unexpected TLE parse failure", record_count=0))
        raise FeedRejected("unexpected TLE parse failure") from exc


def _extract_omm_records(value: object) -> Sequence[object]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict) and isinstance(value.get("data"), list):
        return cast(Sequence[object], value["data"])
    raise FeedRejected("OMM feed must be a list or an object with a data list")


def parse_omm_feed(
    data: str | bytes,
    *,
    max_records: int = 100,
    max_bytes: int = 1_048_576,
    audit: list[FeedAuditEntry] | None = None,
    sink: Callable[[TLE], None] | None = None,
) -> list[TLE]:
    """Parse OMM JSON into TLE records for the same backend interface."""

    try:
        text = _decode(data, max_bytes=max_bytes)
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise FeedRejected("OMM feed is not valid JSON") from exc
        raw_records = _extract_omm_records(payload)
        if not raw_records:
            raise FeedRejected("OMM feed contains no records")
        if len(raw_records) > max_records:
            raise FeedRejected(f"feed exceeds the {max_records}-record limit")
        records: list[TLE] = []
        for index, raw in enumerate(raw_records):
            try:
                records.append(OMMRecord.from_mapping(raw).to_tle())
            except (TLEError, ValueError) as exc:
                raise FeedRejected(str(exc), record_index=index) from exc
        return _finish(records, audit, sink)
    except FeedRejected as exc:
        _audit(audit, _entry("rejected", exc.reason, record_count=0))
        raise
    except Exception as exc:
        _audit(audit, _entry("rejected", "unexpected OMM parse failure", record_count=0))
        raise FeedRejected("unexpected OMM parse failure") from exc


def parse_feed(
    data: str | bytes,
    *,
    format: str,
    max_records: int = 100,
    max_bytes: int = 1_048_576,
    audit: list[FeedAuditEntry] | None = None,
    sink: Callable[[TLE], None] | None = None,
) -> list[TLE]:
    if format.lower() == "tle":
        return parse_tle_feed(data, max_records=max_records, max_bytes=max_bytes, audit=audit, sink=sink)
    if format.lower() in {"omm", "json"}:
        return parse_omm_feed(data, max_records=max_records, max_bytes=max_bytes, audit=audit, sink=sink)
    raise FeedRejected(f"unsupported feed format {format!r}")
