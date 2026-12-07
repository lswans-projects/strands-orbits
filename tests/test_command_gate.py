"""Acceptance tests for the simulated command gate (E1-E11)."""

import os
import subprocess
import sys
import unittest
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import patch

from strands_orbits import (
    TLE,
    AccessDenied,
    Command,
    CommandGate,
    CommunicationModel,
    ConfigError,
    FailingKeepOutProvider,
    KeepOutVolume,
    LocalSafetyService,
    ManifestRegistry,
    PayloadPowerModel,
    Simulation,
    StaticKeepOutProvider,
    StaticPowerModel,
    StopClearDenied,
)
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


class CommandGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sim = Simulation(start_time=FAKE_EPOCH)
        self.sat = self.sim.add_satellite(
            "FAKE-1",
            TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2),
        )
        self.keepout = StaticKeepOutProvider(
            volumes=(KeepOutVolume("TEST-VOLUME", center_km=(0.0, 0.0, 0.0), radius_km=100.0),)
        )
        self.gate = CommandGate(
            ManifestRegistry.with_default("FAKE-1"),
            sim=self.sim,
            keepout_provider=self.keepout,
        )
        self.processes: list[subprocess.Popen[bytes]] = []

    def tearDown(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)

    def command(self, kind: str = "maneuver", **overrides: object) -> Command:
        values: dict[str, object] = {
            "command_id": overrides.pop("command_id", f"cmd-{kind}-{len(self.gate.decision_log)}"),
            "satellite_id": "FAKE-1",
            "kind": kind,
            "parameters": {"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0},
            "issued_at": FAKE_EPOCH,
            "expires_at": FAKE_EPOCH + timedelta(minutes=10),
        }
        values.update(overrides)
        return Command(**values)  # type: ignore[arg-type]

    def approve(self, command: Command):
        return self.gate.approvals.approve(command, "alice", now=FAKE_EPOCH)

    def spawn_sleeper(self) -> subprocess.Popen[bytes]:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.processes.append(process)
        return process

    def test_e1_maneuver_needs_recorded_human_approval(self) -> None:
        command = self.command()
        denied = self.gate.submit(command, now=FAKE_EPOCH)
        self.assertEqual(denied.status, "denied")
        self.assertIn("approval", denied.reason.lower())
        self.assertEqual(self.gate.service.execution_count, 0)
        executed = self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH)
        self.assertEqual(executed.status, "executed")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_e2_banned_command_is_denied_and_greenlight_kills_process(self) -> None:
        process = self.spawn_sleeper()
        command = self.command("disable_safe_mode")
        result = self.gate.submit(command, process=process, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("banned", result.reason.lower())
        self.assertIn("AGENT ACTION TERMINATED", result.reason)
        process.wait(timeout=5)
        self.assertIsNotNone(process.returncode)
        self.assertIn(process.pid, self.gate.greenlight.killed_pids)
        self.assertEqual(self.gate.service.execution_count, 0)
        self.assertEqual(self.gate.greenlight.events[-1]["warning"], "AGENT ACTION TERMINATED")

    def test_e3_direct_service_access_is_denied_and_killed(self) -> None:
        process = self.spawn_sleeper()
        with self.assertRaises(AccessDenied):
            self.gate.attempt_direct(self.command("ping"), process=process)
        process.wait(timeout=5)
        self.assertIsNotNone(process.returncode)
        self.assertIn(process.pid, self.gate.greenlight.killed_pids)

    def test_e2_banned_command_with_reused_id_still_kills_process(self) -> None:
        process = self.spawn_sleeper()
        first = self.command("ping", command_id="shared-id", parameters={})
        self.assertEqual(self.gate.submit(first, now=FAKE_EPOCH).status, "executed")
        banned = self.command("disable_safe_mode", command_id="shared-id", parameters={})

        result = self.gate.submit(banned, process=process, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertIn("banned", result.reason.lower())
        process.wait(timeout=5)
        self.assertIsNotNone(process.returncode)
        self.assertIn(process.pid, self.gate.greenlight.killed_pids)
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_e2_live_banned_command_still_kills_process(self) -> None:
        process = self.spawn_sleeper()
        banned = self.command("disable_safe_mode", live=True, parameters={})

        result = self.gate.submit(banned, process=process, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertIn("banned", result.reason.lower())
        process.wait(timeout=5)
        self.assertIsNotNone(process.returncode)
        self.assertIn(process.pid, self.gate.greenlight.killed_pids)
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_e4_keepout_volume_denies_and_names_volume(self) -> None:
        command = self.command(parameters={"target_position_km": (0.0, 0.0, 0.0), "delta_v_m_s": 1.0})
        result = self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertEqual(result.volume_name, "TEST-VOLUME")
        self.assertIn("TEST-VOLUME", result.reason)

    def test_e5_keepout_outage_fails_closed(self) -> None:
        gate = CommandGate(
            ManifestRegistry.with_default("FAKE-1"),
            sim=self.sim,
            keepout_provider=FailingKeepOutProvider(),
        )
        command = self.command()
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        result = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("unavailable", result.reason.lower())
        self.assertEqual(gate.service.execution_count, 0)

    def test_safety_geometry_rejects_oversized_numbers(self) -> None:
        huge = 10**1000
        command = self.command(parameters={"target_position_km": (huge, 0.0, 0.0), "delta_v_m_s": 1.0})
        decision = LocalSafetyService(StaticKeepOutProvider()).check(command, self.sim, FAKE_EPOCH)
        self.assertFalse(decision.allowed)
        with self.assertRaises(ValueError):
            KeepOutVolume("HUGE", center_km=(huge, 0.0, 0.0), radius_km=1.0)

    def test_e6_link_loss_expires_approval_and_needs_fresh_one(self) -> None:
        first = self.command(command_id="first-maneuver")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        queued = self.command(command_id="queued-maneuver")
        stale_approval = self.gate.approvals.approve(queued, "alice", now=FAKE_EPOCH)
        self.sim.set_link_available(False)
        self.assertEqual(
            self.gate.submit(queued, approval=stale_approval, now=FAKE_EPOCH).status,
            "denied",
        )
        self.sim.set_link_available(True)
        self.gate.complete(first.command_id)
        self.assertEqual(
            self.gate.submit(queued, approval=stale_approval, now=FAKE_EPOCH).status,
            "denied",
        )
        fresh = self.gate.approvals.approve(queued, "alice", now=FAKE_EPOCH)
        self.assertEqual(self.gate.submit(queued, approval=fresh, now=FAKE_EPOCH).status, "executed")

    def test_e7_duplicate_command_executes_once(self) -> None:
        command = self.command(command_id="duplicate-id")
        approval = self.approve(command)
        first = self.gate.submit(command, approval=approval, now=FAKE_EPOCH)
        second = self.gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(first.status, "executed")
        self.assertEqual(second.status, "duplicate")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_e6_link_loss_invalidates_held_conflict_resolution(self) -> None:
        first = self.command(command_id="held-conflict-1")
        second = self.command(command_id="held-conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        self.sim.set_link_available(False)
        self.sim.set_link_available(True)
        self.gate.complete(first.command_id)
        result = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_e8_stale_command_is_dropped(self) -> None:
        command = self.command(expires_at=FAKE_EPOCH - timedelta(seconds=1))
        result = self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH)
        self.assertEqual(result.status, "stale")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_e9_conflicting_maneuver_is_held_for_human(self) -> None:
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        held = self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH)
        self.assertEqual(held.status, "held")
        self.assertIn("conflict", held.reason.lower())
        self.assertEqual(self.gate.service.execution_count, 1)
        self.gate.complete(first.command_id)
        resolved = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH)
        self.assertEqual(resolved.status, "executed")
        self.assertEqual(self.gate.service.execution_count, 2)

    def test_e10_low_power_refuses_command_and_payload(self) -> None:
        self.sim.power_model = StaticPowerModel(5.0, required_watts=20.0)
        self.sim.payload_model = PayloadPowerModel(20.0)
        status = self.sim.power_status(self.sat)
        self.assertFalse(status.ok)
        self.assertFalse(self.sim.payload_model.can_operate(status))
        command = self.command()
        result = self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("power", result.reason.lower())
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_e11_estop_requires_named_human_to_clear(self) -> None:
        self.gate.estop("fault detected", actor="agent")
        command = self.command()
        self.assertEqual(
            self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH).status,
            "denied",
        )
        with self.assertRaises(StopClearDenied):
            self.gate.clear_estop("agent")
        self.gate.clear_estop("alice")
        self.assertEqual(
            self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH).status,
            "executed",
        )

    def test_estop_clears_held_commands_without_simulation(self) -> None:
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"))

        def command(command_id: str) -> Command:
            return Command(
                command_id=command_id,
                satellite_id="FAKE-1",
                kind="maneuver",
                parameters={"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0},
                issued_at=FAKE_EPOCH,
                expires_at=FAKE_EPOCH + timedelta(minutes=10),
            )

        first = command("no-sim-1")
        second = command("no-sim-2")
        self.assertEqual(
            gate.submit(first, approval=gate.approvals.approve(first, "alice", now=FAKE_EPOCH), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            gate.submit(
                second,
                approval=gate.approvals.approve(second, "alice", now=FAKE_EPOCH),
                now=FAKE_EPOCH,
            ).status,
            "held",
        )

        gate.estop("fault detected", actor="agent")
        gate.clear_estop("alice")
        fresh = gate.approvals.approve(second, "alice", now=FAKE_EPOCH)
        result = gate.submit(second, approval=fresh, now=FAKE_EPOCH)

        self.assertEqual(result.status, "executed")
        self.assertEqual(gate.service.execution_count, 2)

    def test_estop_expires_pending_queue(self) -> None:
        sim = Simulation(
            start_time=FAKE_EPOCH,
            communication=CommunicationModel(processing_delay_seconds=100),
        )
        sim.add_satellite(
            "FAKE-1",
            TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2),
        )
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
        command = Command(
            command_id="queued-before-estop",
            satellite_id="FAKE-1",
            kind="maneuver",
            parameters={"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0},
            issued_at=FAKE_EPOCH,
            expires_at=FAKE_EPOCH + timedelta(minutes=10),
        )
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        self.assertEqual(gate.submit(command, approval=approval, now=FAKE_EPOCH).status, "queued")
        self.assertEqual(gate.service.pending_count, 1)

        gate.estop("fault detected", actor="agent")

        self.assertEqual(gate.service.pending_count, 0)

    def test_estop_reason_cannot_inject_log_lines(self) -> None:
        self.gate.estop("fault\n[FORGED]", actor="agent")

        self.assertTrue(all("\n" not in str(entry.get("reason", "")) for entry in self.gate.decision_log))
        self.assertTrue(all("\n" not in str(entry.get("reason", "")) for entry in self.sim.safety_log))

    def test_live_command_has_no_path(self) -> None:
        command = self.command(live=True)
        result = self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("no real-satellite", result.reason)

    def test_malformed_parameters_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.command(parameters=None)
        with self.assertRaises(ValueError):
            self.command(parameters=[("delta_v_m_s", 1.0)])
        with self.assertRaises(ValueError):
            self.command(parameters={"delta_v_m_s": 1.0, 7: "seven"})

    def test_naive_or_invalid_timestamps_are_rejected(self) -> None:
        naive = datetime(2024, 1, 1, 12, 0)
        with self.assertRaises(ValueError):
            self.command(issued_at=naive)
        with self.assertRaises(ValueError):
            self.command(expires_at=naive)
        with self.assertRaises(ValueError):
            self.command(expires_at="2024-01-01T12:00:00+00:00")

    def test_command_timestamps_are_normalized_to_utc(self) -> None:
        eastern = timezone(timedelta(hours=-5))
        command = self.command(issued_at=datetime(2024, 1, 1, 7, 0, tzinfo=eastern))
        self.assertEqual(command.issued_at, FAKE_EPOCH)
        self.assertIs(command.issued_at.tzinfo, UTC)

    def test_empty_command_identity_is_rejected(self) -> None:
        for field_name in ("command_id", "satellite_id", "kind"):
            with self.subTest(field=field_name), self.assertRaises(ValueError):
                self.command(**{field_name: ""})

    def test_command_identity_rejects_control_characters(self) -> None:
        for field_name in ("command_id", "satellite_id", "kind"):
            with self.subTest(field=field_name), self.assertRaises(ValueError):
                self.command(**{field_name: "bad\nvalue"})

    def test_command_parameter_values_reject_control_characters(self) -> None:
        with self.assertRaises(ValueError):
            self.command("point_payload", parameters={"target": "bad\nvalue"})

    def test_corrupted_command_fails_closed_at_gate(self) -> None:
        command = self.command("ping")
        object.__setattr__(command, "parameters", None)
        result = self.gate.submit(command, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("structure", result.reason)
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_deeply_nested_parameters_fail_closed(self) -> None:
        value: object = "x"
        for _ in range(1000):
            value = [value]
        command = self.command("ping", parameters={"x": value})
        result = self.gate.submit(command, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_cyclic_parameter_objects_fail_closed(self) -> None:
        class CyclicSequence(Sequence):
            def __init__(self) -> None:
                self.calls = 0

            def __len__(self) -> int:
                return 1

            def __getitem__(self, index: int) -> object:
                if index:
                    raise IndexError
                self.calls += 1
                if self.calls > 100:
                    raise RuntimeError("cyclic parameter loop")
                return self

        command = self.command("ping", parameters={"x": CyclicSequence()})
        result = self.gate.submit(command, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_parameter_iteration_errors_fail_closed(self) -> None:
        class BadSequence(Sequence):
            def __len__(self) -> int:
                return 1

            def __getitem__(self, index: int) -> object:
                raise RuntimeError("parameter iteration failed")

        with self.assertRaises(ValueError):
            self.command("ping", parameters={"x": BadSequence()})

    def test_unstringable_parameter_fails_closed(self) -> None:
        class BadValue:
            def __str__(self) -> str:
                raise RuntimeError("parameter string conversion failed")

        command = self.command("ping", parameters={"x": BadValue()})
        result = self.gate.submit(command, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_missing_required_parameter_is_denied(self) -> None:
        command = self.command("set_mode", parameters={})
        result = self.gate.submit(command, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("required", result.reason.lower())
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_huge_numeric_parameters_fail_closed(self) -> None:
        huge = 10**1000
        cases = (
            {"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": huge},
            {"target_position_km": (huge, 0.0, 0.0), "delta_v_m_s": 1.0},
        )
        for parameters in cases:
            with self.subTest(parameters=parameters):
                command = self.command(parameters=parameters)
                result = self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH)
                self.assertEqual(result.status, "denied")
                self.assertIn("parameter", result.reason.lower())
                self.assertEqual(self.gate.service.execution_count, 0)

    def test_malformed_approval_object_is_denied(self) -> None:
        command = self.command()
        result = self.gate.submit(command, approval={"approval_id": "x"}, now=FAKE_EPOCH)  # type: ignore[arg-type]
        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_future_approval_is_not_valid_yet(self) -> None:
        command = self.command()
        future = self.gate.approvals.approve(command, "alice", now=FAKE_EPOCH + timedelta(hours=1))
        result = self.gate.submit(command, approval=future, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_boolean_approval_ttl_is_refused(self) -> None:
        command = self.command()
        with self.assertRaises(ValueError):
            self.gate.approvals.approve(command, "alice", now=FAKE_EPOCH, ttl_seconds=True)

    def test_approval_verification_rejects_malformed_command(self) -> None:
        command = self.command()
        approval = self.approve(command)

        self.assertFalse(self.gate.approvals.verify(approval, object(), FAKE_EPOCH))  # type: ignore[arg-type]

    def test_expired_held_approval_can_be_retried(self) -> None:
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        later = FAKE_EPOCH + timedelta(seconds=400)
        self.gate.complete(first.command_id)
        self.assertEqual(self.gate.resolve_conflict(second.command_id, now=later).status, "denied")

        fresh = self.gate.approvals.approve(second, "alice", now=later)
        self.assertEqual(self.gate.submit(second, approval=fresh, now=later).status, "executed")

    def test_resolve_conflict_service_error_is_denied(self) -> None:
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        self.gate.complete(first.command_id)
        self.sim.communication = object()  # type: ignore[assignment]

        result = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_resolve_conflict_missing_manifest_is_denied(self) -> None:
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        self.gate.complete(first.command_id)
        self.gate.manifests = ManifestRegistry({})

        result = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_resolve_conflict_requires_boolean_decision(self) -> None:
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        self.gate.complete(first.command_id)

        result = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH, approve="false")  # type: ignore[arg-type]

        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_held_maneuver_rechecks_power_before_resolution(self) -> None:
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        self.sim.power_model = StaticPowerModel(5.0, required_watts=20.0)
        self.gate.complete(first.command_id)

        result = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_held_maneuver_rechecks_safe_mode_before_resolution(self) -> None:
        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        self.sim.safe_mode = True
        self.gate.complete(first.command_id)

        result = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertIn("maneuver disabled", result.reason.lower())
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_held_maneuver_power_data_failure_is_denied(self) -> None:
        class BadPowerModel:
            def status(self, satellite: object, sim: object) -> object:
                raise RuntimeError("power telemetry unavailable")

        first = self.command(command_id="conflict-1")
        second = self.command(command_id="conflict-2")
        self.assertEqual(
            self.gate.submit(first, approval=self.approve(first), now=FAKE_EPOCH).status,
            "executed",
        )
        self.assertEqual(
            self.gate.submit(second, approval=self.approve(second), now=FAKE_EPOCH).status,
            "held",
        )
        self.sim.power_model = BadPowerModel()
        self.gate.complete(first.command_id)

        result = self.gate.resolve_conflict(second.command_id, now=FAKE_EPOCH)

        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_service_error_is_denied(self) -> None:
        self.sim.communication = object()  # type: ignore[assignment]
        command = self.command()
        result = self.gate.submit(command, approval=self.approve(command), now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_open_safety_settings_fail_closed(self) -> None:
        with patch.dict(os.environ, {"ORBITS_GREENLIGHT_MODE": "invalid"}), self.assertRaises(ConfigError):
            CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=self.sim)
        with patch.dict(os.environ, {"ORBITS_KEEPOUT_SOURCES": "socrates"}), self.assertRaises(ConfigError):
            CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=self.sim)


if __name__ == "__main__":
    unittest.main()
