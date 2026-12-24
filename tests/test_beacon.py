"""Beacon-frequency deconfliction: duplicates and crowded reference records deny commands."""

from __future__ import annotations

import unittest
from datetime import timedelta

from strands_orbits import (
    TLE,
    BeaconFrequencyGuard,
    BeaconReferenceDatabase,
    Command,
    CommandGate,
    ManifestRegistry,
    Simulation,
)
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


def tle(name: str) -> TLE:
    return TLE(name=name, line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2)


class GuardTest(unittest.TestCase):
    def test_unique_frequency_with_two_records_is_allowed(self) -> None:
        guard = BeaconFrequencyGuard(BeaconReferenceDatabase({437_000_000: 2}))
        decision = guard.check("A", 437_000_000, {"A": 437_000_000, "B": 437_100_000})
        self.assertTrue(decision.allowed)

    def test_duplicate_frequency_is_denied_and_names_the_other_satellite(self) -> None:
        decision = BeaconFrequencyGuard().check("A", 437_000_000, {"A": 437_000_000, "B": 437_000_000})
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, "beacon_frequency_duplicate")
        self.assertEqual(decision.conflicting_satellites, ("B",))

    def test_more_than_two_reference_records_is_denied(self) -> None:
        guard = BeaconFrequencyGuard(BeaconReferenceDatabase({437_000_000: 3}))
        decision = guard.check("A", 437_000_000, {"A": 437_000_000})
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, "beacon_frequency_reference_records")

    def test_no_frequency_means_nothing_to_check(self) -> None:
        self.assertTrue(BeaconFrequencyGuard().check("A", None, {}).allowed)

    def test_bad_frequencies_are_rejected(self) -> None:
        for bad in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                BeaconFrequencyGuard().check("A", bad, {})  # type: ignore[arg-type]


class SimulationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sim = Simulation(start_time=FAKE_EPOCH)
        self.a = self.sim.add_satellite("A", tle("A"), beacon_frequency_hz=437_000_000)
        self.b = self.sim.add_satellite("B", tle("B"), beacon_frequency_hz=437_100_000)

    def test_distinct_frequencies_allow_actions(self) -> None:
        self.assertEqual(self.a.act("ping").kind, "ping")

    def test_a_duplicate_denies_both_satellites_until_fixed(self) -> None:
        self.sim.set_beacon_frequency("B", 437_000_000)
        for sat in (self.a, self.b):
            with self.assertRaises(PermissionError) as caught:
                sat.act("ping")
            self.assertIn("Greenlight denied", str(caught.exception))
        self.sim.set_beacon_frequency("B", 437_100_000)
        self.assertEqual(self.a.act("ping").kind, "ping")
        self.assertEqual(self.b.act("ping").kind, "ping")

    def test_reference_records_over_two_deny_until_reduced(self) -> None:
        self.sim.set_beacon_reference_count(437_000_000, 3)
        with self.assertRaises(PermissionError):
            self.a.act("ping")
        self.sim.set_beacon_reference_count(437_000_000, 2)
        self.assertEqual(self.a.act("ping").kind, "ping")

    def test_holding_is_always_allowed(self) -> None:
        self.sim.set_beacon_frequency("B", 437_000_000)
        self.assertEqual(self.a.act("hold").kind, "hold")

    def test_denials_are_logged(self) -> None:
        self.sim.set_beacon_frequency("B", 437_000_000)
        with self.assertRaises(PermissionError):
            self.a.act("ping")
        self.assertEqual(self.sim.safety_log[-1]["event"], "beacon_frequency_denied")


class GateTest(unittest.TestCase):
    def test_the_command_gate_denies_until_the_discrepancy_is_resolved(self) -> None:
        sim = Simulation(start_time=FAKE_EPOCH)
        sim.add_satellite("FAKE-1", tle("FAKE-1"), beacon_frequency_hz=437_000_000)
        sim.add_satellite("OTHER", tle("OTHER"), beacon_frequency_hz=437_000_000)
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)

        def command(command_id: str) -> Command:
            return Command(
                command_id=command_id,
                satellite_id="FAKE-1",
                kind="ping",
                parameters={},
                issued_at=FAKE_EPOCH,
                expires_at=FAKE_EPOCH + timedelta(minutes=10),
            )

        denied = gate.submit(command("beacon-1"), now=FAKE_EPOCH)
        self.assertEqual(denied.status, "denied")
        self.assertIn("beacon frequency", denied.reason)
        self.assertEqual(gate.service.execution_count, 0)
        sim.set_beacon_frequency("OTHER", 437_100_000)
        allowed = gate.submit(command("beacon-2"), now=FAKE_EPOCH)
        self.assertEqual(allowed.status, "executed")


if __name__ == "__main__":
    unittest.main()
