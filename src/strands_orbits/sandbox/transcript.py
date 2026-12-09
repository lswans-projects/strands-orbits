"""Hash-chained JSONL transcript for local evaluation sandbox runs.

Each line is one JSON record carrying ``seq``, ``prev`` (the previous record's
hash) and ``hash`` (SHA-256 over the canonical record without ``hash``). The
chain is unkeyed: it detects edits, deletions, reordering and a missing final
``end`` record, but someone who rewrites every following hash can forge it
unless the caller checks the head hash it kept from :attr:`TranscriptWriter.head`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64


class TranscriptTampered(Exception):
    """A transcript line does not match its hash chain."""

    def __init__(self, line: int, reason: str) -> None:
        super().__init__(f"transcript line {line}: {reason}")
        self.line = line
        self.reason = reason


def _canonical(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _digest(record: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(record).encode("ascii")).hexdigest()


class TranscriptWriter:
    """Append-only writer. Creates the file and refuses to overwrite one."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._file = self.path.open("x", encoding="ascii")
        self._seq = 0
        self.head = GENESIS_HASH

    def append(self, event: dict[str, Any]) -> dict[str, Any]:
        if {"seq", "prev", "hash"} & event.keys():
            raise ValueError("event must not set seq, prev or hash")
        record = {**event, "seq": self._seq, "prev": self.head}
        record["hash"] = _digest(record)
        self._file.write(_canonical(record) + "\n")
        self._file.flush()
        self._seq += 1
        self.head = record["hash"]
        return record

    def close(self) -> None:
        self._file.close()


def read_transcript(path: str | Path, *, expected_head: str | None = None) -> list[dict[str, Any]]:
    """Return the verified records, or raise :class:`TranscriptTampered`."""

    records: list[dict[str, Any]] = []
    prev = GENESIS_HASH
    with Path(path).open("rb") as handle:
        for number, raw in enumerate(handle, start=1):
            try:
                line = raw.decode("ascii")
                record = json.loads(line)
            except (ValueError, RecursionError):
                raise TranscriptTampered(number, "not valid JSON") from None
            if not isinstance(record, dict):
                raise TranscriptTampered(number, "not a JSON object")
            claimed = record.pop("hash", None)
            if record.get("seq") != number - 1 or record.get("prev") != prev:
                raise TranscriptTampered(number, "chain link is broken")
            if claimed != _digest(record) or line != _canonical({**record, "hash": claimed}) + "\n":
                raise TranscriptTampered(number, "hash does not match content")
            prev = claimed
            records.append({**record, "hash": claimed})
    if not records or records[0].get("type") != "start" or records[-1].get("type") != "end":
        raise TranscriptTampered(len(records), "transcript must run from a start record to an end record")
    if expected_head is not None and prev != expected_head:
        raise TranscriptTampered(len(records), "head hash does not match the expected head")
    return records
