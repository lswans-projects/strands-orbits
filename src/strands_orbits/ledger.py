"""A small append-only record of what the servers did: one JSON object per line, on this computer.

It answers "what happened to this contact?" without a database. Nothing secret goes in it: ids, times, statuses.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
MAX_LINE = 4000


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where this package keeps its records (``ORBITS_STATE_DIR``, else ``~/.local/state/strands-orbits``)."""
    env = os.environ if env is None else env
    explicit = env.get("ORBITS_STATE_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    base = env.get("XDG_STATE_HOME", "").strip() or str(Path.home() / ".local" / "state")
    return Path(base) / "strands-orbits"


class Ledger:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_dir() / "ledger.jsonl"

    def append(self, event: str, *, contact_id: str = "", **detail: Any) -> dict[str, Any]:
        entry = {"time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event, "contact_id": contact_id}
        entry.update(detail)
        line = json.dumps(entry, default=str, separators=(",", ":"))[:MAX_LINE]
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        return entry

    def read(self, *, contact_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        found: list[dict[str, Any]] = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # a torn or hand-edited line never hides the rest
            if isinstance(entry, dict) and (not contact_id or entry.get("contact_id") == contact_id):
                found.append(entry)
        return found[-limit:]
