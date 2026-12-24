"""Beacon-frequency deconfliction for simulated constellations.

AWS Greenlight is an external policy engine for AgentCore Gateway and Strands Box.
The Basilisk simulator has no such network path. This module gives the simulator
the same fail-closed check locally, so a Greenlight policy can reuse the same rule
if the simulator is later exposed through a Gateway.

Rules:
- Two satellites in one simulation may not share a beacon frequency.
- A frequency with more than two records in the reference database is refused.
- A satellite with no assigned frequency has nothing to check and may act.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


def _frequency(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("beacon frequency must be a positive integer number of Hz")
    return value


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("reference record count must be a non-negative integer")
    return value


@dataclass(frozen=True)
class BeaconDecision:
    allowed: bool
    code: str
    reason: str
    frequency_hz: int | None = None
    conflicting_satellites: tuple[str, ...] = ()
    reference_records: int = 0


class BeaconReferenceDatabase:
    """A small local reference database of beacon-frequency records."""

    def __init__(self, records: Mapping[int, int] | None = None) -> None:
        self._counts: dict[int, int] = {}
        for frequency_hz, count in (records or {}).items():
            self.set_count(frequency_hz, count)

    def count(self, frequency_hz: int) -> int:
        return self._counts.get(_frequency(frequency_hz), 0)

    def set_count(self, frequency_hz: int, count: int) -> None:
        self._counts[_frequency(frequency_hz)] = _count(count)

    def add_record(self, frequency_hz: int) -> None:
        frequency = _frequency(frequency_hz)
        self._counts[frequency] = self._counts.get(frequency, 0) + 1

    def remove_record(self, frequency_hz: int) -> None:
        frequency = _frequency(frequency_hz)
        self._counts[frequency] = max(0, self._counts.get(frequency, 0) - 1)

    def as_dict(self) -> dict[int, int]:
        return dict(self._counts)


class BeaconFrequencyGuard:
    """Local Greenlight-compatible beacon check for one simulated constellation."""

    def __init__(
        self,
        reference: BeaconReferenceDatabase | None = None,
        *,
        enabled: bool = True,
    ) -> None:
        self.reference = reference or BeaconReferenceDatabase()
        self.enabled = enabled

    def check(
        self,
        satellite: str,
        frequency_hz: int | None,
        assignments: Mapping[str, int],
    ) -> BeaconDecision:
        if not self.enabled or frequency_hz is None:
            return BeaconDecision(True, "ok", "beacon frequency check not required", frequency_hz)
        frequency = _frequency(frequency_hz)
        conflicts = tuple(
            sorted(name for name, other in assignments.items() if name != satellite and other == frequency)
        )
        if conflicts:
            names = ", ".join(conflicts)
            return BeaconDecision(
                False,
                "beacon_frequency_duplicate",
                f"beacon frequency {frequency} Hz is also assigned to {names}",
                frequency,
                conflicts,
                self.reference.count(frequency),
            )
        records = self.reference.count(frequency)
        if records > 2:
            return BeaconDecision(
                False,
                "beacon_frequency_reference_records",
                f"beacon frequency {frequency} Hz has {records} reference records (limit 2)",
                frequency,
                (),
                records,
            )
        return BeaconDecision(True, "ok", "beacon frequency is unique", frequency, (), records)
