"""The purchasing switch: nothing that costs money runs while it is off.

One switch, two places that can see it:

- The Greenlight side keeps it in the grants table as the item ``purchasing-enabled``. A person turns it on with
  their own credentials (``strands-orbits purchasing on``). The agent's credentials cannot write that item. The
  gateway Lambda reads it, so Greenlight can see the switch through the tools' answers.
- The strands side keeps a small local file, written by the same command. The hooks in the tasker and the imagery
  desk read it before they ask a person to approve anything. The local file stops honest mistakes. It cannot stop
  an agent that can write to your home folder, which is why the grants table is the control.

The switch is off by default and turns itself off: it lasts at most four hours. Turning it on does not approve a
purchase. Each purchase still needs a price shown to the person and a typed approval for that one purchase.

This file uses only the standard library, so it also runs inside the gateway Lambda.
"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:  # inside the package
    from .grants import Grant
except ImportError:  # inside the Lambda zip
    from grants import Grant  # type: ignore[import-not-found,no-redef]

KEY = "purchasing-enabled"
# The most the Ground Station contact rate may be set to, in US dollars per minute. A rate above it is refused,
# so a typo cannot make the price warnings or the price limit meaningless.
MAX_CONTACT_RATE_USD_PER_MINUTE = 12.0
DEFAULT_MINUTES = 60
MAX_MINUTES = 240


class PurchasingError(Exception):
    """A purchase was refused because the switch is off or the price is unknown."""


@dataclass(frozen=True)
class PurchasingStatus:
    enabled: bool
    detail: str
    expires_at: int = 0


def _minutes(minutes: int) -> int:
    if not 1 <= minutes <= MAX_MINUTES:
        raise PurchasingError(f"the purchasing switch can stay on for 1 to {MAX_MINUTES} minutes")
    return minutes


def status_from_store(store: Any, now: float) -> PurchasingStatus:
    """The switch as Greenlight sees it: the grants-table item."""
    item = store.get(KEY)
    if item is None or item.expires_at <= now:
        return PurchasingStatus(False, "purchasing is off. A person must run: strands-orbits purchasing on")
    return PurchasingStatus(True, f"purchasing is on (set by {item.approved_by})", int(item.expires_at))


def turn_on_in_store(
    store: Any, who: str, minutes: int = DEFAULT_MINUTES, *, clock: Callable[[], float] = time.time
) -> PurchasingStatus:
    expires = int(clock()) + _minutes(minutes) * 60
    store.put(Grant(KEY, who[:64], expires, "purchasing-switch"))
    return PurchasingStatus(True, f"purchasing is on for {minutes} minutes", expires)


def turn_off_in_store(store: Any, who: str, *, clock: Callable[[], float] = time.time) -> PurchasingStatus:
    store.put(Grant(KEY, who[:64], int(clock()) - 1, "purchasing-switch"))  # already expired: off at once
    return PurchasingStatus(False, "purchasing is off")


def default_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(os.environ.get("ORBITS_PURCHASING_FILE") or Path(base) / "strands-orbits" / "purchasing.json")


class LocalSwitch:
    """The switch as the strands hooks see it: one small file."""

    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self.path = path or default_path()
        self.clock = clock

    def status(self) -> PurchasingStatus:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            expires = int(data["enabled_until"])
        except (OSError, ValueError, KeyError, TypeError):
            return PurchasingStatus(False, "purchasing is off. A person must run: strands-orbits purchasing on")
        if expires <= self.clock():
            return PurchasingStatus(False, "purchasing was on and has expired. Run: strands-orbits purchasing on")
        return PurchasingStatus(True, "purchasing is on", expires)

    def on(self, minutes: int = DEFAULT_MINUTES) -> PurchasingStatus:
        expires = int(self.clock()) + _minutes(minutes) * 60
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"enabled_until": expires}), encoding="utf-8")
        self.path.chmod(0o600)
        return PurchasingStatus(True, f"purchasing is on for {minutes} minutes", expires)

    def off(self) -> PurchasingStatus:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"enabled_until": 0}), encoding="utf-8")
        self.path.chmod(0o600)
        return PurchasingStatus(False, "purchasing is off")


def money(price_usd: float) -> str:
    return f"${price_usd:,.2f}"


def require_rate(rate_usd_per_minute: float) -> float:
    """A contact rate is zero (unknown) or between zero and the limit. Anything else is a mistake."""
    if not math.isfinite(rate_usd_per_minute) or rate_usd_per_minute < 0:
        raise PurchasingError("the contact rate must be a number of dollars per minute, zero or more")
    if rate_usd_per_minute > MAX_CONTACT_RATE_USD_PER_MINUTE:
        raise PurchasingError(
            f"the contact rate {money(rate_usd_per_minute)} per minute is above the limit of "
            f"{money(MAX_CONTACT_RATE_USD_PER_MINUTE)} per minute"
        )
    return rate_usd_per_minute


def require_price(price_usd: float, what: str) -> float:
    """A purchase with no known price does not happen."""
    if not math.isfinite(price_usd) or price_usd <= 0:
        raise PurchasingError(f"the price of {what} is not known, so it will not be bought. Set the price first")
    return price_usd


def require_on(status: PurchasingStatus, what: str) -> None:
    if not status.enabled:
        raise PurchasingError(f"{what} costs money and purchasing is off. {status.detail}")


def warning(what: str, price_usd: float, basis: str = "") -> str:
    """The line a person reads before approving. It always states that money will be spent, and how much."""
    extra = f" ({basis})" if basis else ""
    return f"COST WARNING: {what} will charge about {money(price_usd)}{extra}. This cannot be refunded here."
