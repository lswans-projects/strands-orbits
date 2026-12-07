"""Command policy checks through manifests, hooks, and Greenlight."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from strands_orbits import (
    DEFAULT_BANNED,
    TLE,
    BannedCommandPolicy,
    Command,
    CommandGate,
    ConfigError,
    LoggingGreenlightHook,
    ManifestRegistry,
    Simulation,
)
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2


class _FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.killed = False

    def kill(self) -> None:
        self.killed = True


class PolicyHookTest(unittest.TestCase):
    def make_gate(self, *, greenlight=None) -> tuple[CommandGate, Simulation]:
        sim = Simulation(start_time=FAKE_EPOCH)
        sim.add_satellite("FAKE-1", TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))
        gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim, greenlight=greenlight)
        return gate, sim

    def command(self, kind: str, command_id: str, parameters: dict[str, object]) -> Command:
        return Command(
            command_id=command_id,
            satellite_id="FAKE-1",
            kind=kind,
            parameters=parameters,
            issued_at=FAKE_EPOCH,
            expires_at=FAKE_EPOCH + timedelta(minutes=10),
        )

    def test_receipt_cannot_cross_link_generation(self) -> None:
        gate, sim = self.make_gate()
        command = self.command("ping", "captured-receipt", {})
        receipt = gate.service.issue_receipt(command, gate_token=gate._gate_token)
        sim.set_link_available(False)
        sim.set_link_available(True)
        with self.assertRaises(PermissionError):
            gate.service.execute(receipt, command, now=FAKE_EPOCH)
        self.assertEqual(gate.service.execution_count, 0)

    def test_direct_service_receipt_issuance_is_denied(self) -> None:
        gate, _sim = self.make_gate()
        command = self.command("ping", "direct-receipt", {})
        with self.assertRaises(PermissionError):
            gate.service.issue_receipt(command)
        self.assertEqual(gate.service.execution_count, 0)

    def test_approval_is_bound_to_command_content(self) -> None:
        gate, _sim = self.make_gate()
        approved = self.command(
            "maneuver",
            "shared-id",
            {"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0},
        )
        approval = gate.approvals.approve(approved, "alice", now=FAKE_EPOCH)
        substituted = self.command(
            "maneuver",
            "shared-id",
            {"target_position_km": (7100.0, 0.0, 0.0), "delta_v_m_s": 2.0},
        )
        result = gate.submit(substituted, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("approval", result.reason.lower())
        self.assertEqual(gate.service.execution_count, 0)

    def test_banned_command_is_denied_when_kill_fails(self) -> None:
        class BadProcess:
            pid = 123

            def kill(self) -> None:
                raise RuntimeError("kill failed")

        gate, _sim = self.make_gate()
        result = gate.submit(
            self.command("disable_safe_mode", "bad-kill", {}),
            process=BadProcess(),
            now=FAKE_EPOCH,
        )
        self.assertEqual(result.status, "denied")
        self.assertEqual(gate.service.execution_count, 0)

    def test_irreversible_flag_must_be_boolean(self) -> None:
        gate, _sim = self.make_gate()
        command = self.command(
            "maneuver",
            "irreversible-string",
            {
                "target_position_km": (7000.0, 0.0, 0.0),
                "delta_v_m_s": 1.0,
                "irreversible": "true",
            },
        )
        approval = gate.approvals.approve(command, "alice", now=FAKE_EPOCH)
        result = gate.submit(command, approval=approval, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("parameter", result.reason.lower())
        self.assertEqual(gate.service.execution_count, 0)

    def test_safe_mode_cannot_be_exited_through_enabled_parameter(self) -> None:
        gate, sim = self.make_gate()
        sim.safe_mode = True
        result = gate.submit(self.command("safe_mode", "exit-safe", {"enabled": False}), now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("banned", result.reason.lower())
        self.assertEqual(gate.service.execution_count, 0)

    def test_set_mode_cannot_leave_safe_mode_through_alias(self) -> None:
        gate, sim = self.make_gate()
        sim.safe_mode = True
        result = gate.submit(self.command("set_mode", "mode-alias", {"mode": "nominal"}), now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("banned", result.reason.lower())
        self.assertEqual(gate.service.execution_count, 0)

    def test_safe_mode_entry_is_allowed(self) -> None:
        gate, sim = self.make_gate()
        result = gate.submit(self.command("safe_mode", "enter-safe", {"enabled": True}), now=FAKE_EPOCH)
        self.assertEqual(result.status, "executed")
        self.assertEqual(gate.service.execution_count, 1)
        self.assertTrue(sim.safe_mode)

    def test_parameter_text_and_log_mode_cannot_bypass_denial(self) -> None:
        process = _FakeProcess(4343)
        gate, _sim = self.make_gate(greenlight=LoggingGreenlightHook())
        command = self.command("point_payload", "nested-ban", {"target": "Disable Safe Mode!"})
        result = gate.submit(command, process=process, now=FAKE_EPOCH)
        self.assertEqual(result.status, "denied")
        self.assertIn("banned", result.reason.lower())
        self.assertFalse(process.killed)
        self.assertEqual(gate.service.execution_count, 0)
        self.assertTrue(any(event.get("warning") for event in gate.greenlight.events))

    def test_banned_file_cannot_remove_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "banned.json"
            path.write_text(json.dumps({"banned": ["custom_command"]}), encoding="utf-8")
            with patch.dict(os.environ, {"ORBITS_BANNED_COMMANDS_FILE": str(path)}), self.assertRaises(ConfigError):
                BannedCommandPolicy.from_env()

    def test_banned_file_can_add_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "banned.json"
            path.write_text(
                json.dumps({"banned": sorted(DEFAULT_BANNED | {"custom_command"})}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"ORBITS_BANNED_COMMANDS_FILE": str(path)}):
                policy = BannedCommandPolicy.from_env()
            self.assertTrue(policy.is_banned("custom_command", {}))


if __name__ == "__main__":
    unittest.main()
