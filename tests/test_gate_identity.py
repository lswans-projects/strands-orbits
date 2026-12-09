"""Command gate tool identity: token-bound requester, approver separation, fail-closed flag (T2)."""

from __future__ import annotations

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from strands_orbits import (
    TLE,
    Command,
    CommandGate,
    ConfigError,
    IdentityService,
    ManifestRegistry,
    RevocationStore,
    Simulation,
    TokenSigner,
)
from strands_orbits.tools import command_gate_tool
from tests.helpers import FAKE_EPOCH, FAKE_TLE_LINE1, FAKE_TLE_LINE2

POINT = {"target_position_km": (7000.0, 0.0, 0.0), "delta_v_m_s": 1.0}


class GateIdentityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = self.make_gate()
        self.signer = TokenSigner(b"test-secret-not-a-real-key")
        self.revocations = RevocationStore()
        self.identity = IdentityService(self.signer, revocations=self.revocations)
        self.tool = command_gate_tool(self.gate, self.identity)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORBITS_REQUIRE_IDENTITY", None)

    def make_gate(self) -> CommandGate:
        sim = Simulation(start_time=FAKE_EPOCH)
        sim.add_satellite("FAKE-1", TLE(name="FAKE-SAT", line1=FAKE_TLE_LINE1, line2=FAKE_TLE_LINE2))
        return CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)

    def token(self, subject: str = "alice", *, us_person: bool = True) -> str:
        return self.signer.issue(subject, us_person=us_person, now=datetime.now(UTC), ttl_seconds=300)

    def command(self, command_id: str, requested_by: str) -> Command:
        return Command(
            command_id=command_id,
            satellite_id="FAKE-1",
            kind="maneuver",
            parameters=POINT,
            issued_at=FAKE_EPOCH,
            expires_at=FAKE_EPOCH + timedelta(minutes=5),
            requested_by=requested_by,
        )

    def submit(self, tool: object, command: Command, **kwargs: str) -> dict[str, object]:
        return tool(  # type: ignore[operator]
            action="submit",
            command_id=command.command_id,
            satellite_id=command.satellite_id,
            kind=command.kind,
            parameters_json=json.dumps(command.parameters),
            issued_at=command.issued_at.isoformat(),
            expires_at=command.expires_at.isoformat(),
            **kwargs,
        )

    def test_requested_by_equals_token_subject(self) -> None:
        # The approval digest covers requested_by, so it only verifies if the tool used the token subject.
        command = self.command("id-subject", "alice")
        approval = self.gate.approvals.approve(command, "bob", now=FAKE_EPOCH)

        result = self.submit(
            self.tool, command, token=self.token("alice"), approval_json=json.dumps(approval.as_dict())
        )

        self.assertEqual(result["status"], "executed")
        self.assertEqual(self.gate.service.execution_count, 1)

    def test_approval_for_other_requester_does_not_verify(self) -> None:
        signed_for_mallory = self.command("id-swap", "mallory")
        approval = self.gate.approvals.approve(signed_for_mallory, "bob", now=FAKE_EPOCH)

        result = self.submit(
            self.tool, signed_for_mallory, token=self.token("alice"), approval_json=json.dumps(approval.as_dict())
        )

        self.assertEqual(result["status"], "denied")
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_missing_or_bad_token_denied(self) -> None:
        command = self.command("id-missing", "alice")
        for token in ("", "not-a-token", self.token("alice")[:-2] + "xx"):
            result = self.submit(self.tool, command, token=token)
            self.assertEqual(result["status"], "denied")
            self.assertIn("identity", str(result["reason"]))
            self.assertEqual(self.gate.decision_log[-1]["status"], "denied")
            self.assertIn("identity", str(self.gate.decision_log[-1]["reason"]))
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_revoked_token_denied(self) -> None:
        token = self.token("alice")
        self.revocations.revoke_subject("alice")
        command = self.command("id-revoked", "alice")
        approval = self.gate.approvals.approve(command, "bob", now=FAKE_EPOCH)

        result = self.submit(self.tool, command, token=token, approval_json=json.dumps(approval.as_dict()))

        self.assertEqual(result["status"], "denied")
        self.assertIn("revoked", str(result["reason"]))
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_non_us_person_denied(self) -> None:
        command = self.command("id-foreign", "alice")
        approval = self.gate.approvals.approve(command, "bob", now=FAKE_EPOCH)

        result = self.submit(
            self.tool,
            command,
            token=self.token("alice", us_person=False),
            approval_json=json.dumps(approval.as_dict()),
        )

        self.assertEqual(result["status"], "denied")
        self.assertIn("US-person", str(result["reason"]))
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_approver_must_differ_from_requester(self) -> None:
        command = self.command("id-self", "alice")
        for approver in ("alice", " Alice ", "\uff21\uff2c\uff29\uff23\uff25", "alice\u200b", "AL\u0130CE"):
            approval = self.gate.approvals.approve(command, approver, now=FAKE_EPOCH)
            result = self.submit(
                self.tool, command, token=self.token("alice"), approval_json=json.dumps(approval.as_dict())
            )
            self.assertEqual(result["status"], "denied")
            self.assertIn("approver must differ", str(result["reason"]))
            self.assertIn("approver must differ", str(self.gate.decision_log[-1]["reason"]))
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_require_identity_without_service_fails_closed(self) -> None:
        tool = command_gate_tool(self.gate)
        command = self.command("id-required", "agent")
        approval = self.gate.approvals.approve(command, "bob", now=FAKE_EPOCH)
        for value in ("true", "1", "on"):
            os.environ["ORBITS_REQUIRE_IDENTITY"] = value
            result = self.submit(tool, command, approval_json=json.dumps(approval.as_dict()))
            self.assertEqual(result["status"], "denied")
            self.assertIn("identity service required", str(result["reason"]))
        os.environ["ORBITS_REQUIRE_IDENTITY"] = "maybe"
        with self.assertRaises(ConfigError):
            self.submit(tool, command, approval_json=json.dumps(approval.as_dict()))
        self.assertEqual(self.gate.service.execution_count, 0)

    def test_demo_default_runs_without_identity(self) -> None:
        for value in (None, "false"):
            if value is not None:
                os.environ["ORBITS_REQUIRE_IDENTITY"] = value
            gate = self.make_gate()
            tool = command_gate_tool(gate)
            command = self.command("id-demo", "agent")
            approval = gate.approvals.approve(command, "bob", now=FAKE_EPOCH)
            result = self.submit(tool, command, approval_json=json.dumps(approval.as_dict()))
            self.assertEqual(result["status"], "executed")

    def test_require_identity_with_service_still_checks_token(self) -> None:
        os.environ["ORBITS_REQUIRE_IDENTITY"] = "true"
        command = self.command("id-flag-on", "alice")
        approval = self.gate.approvals.approve(command, "bob", now=FAKE_EPOCH)

        missing = self.submit(self.tool, command, approval_json=json.dumps(approval.as_dict()))
        ok = self.submit(self.tool, command, token=self.token("alice"), approval_json=json.dumps(approval.as_dict()))

        self.assertEqual(missing["status"], "denied")
        self.assertEqual(ok["status"], "executed")

    def test_estop_stays_available_without_token(self) -> None:
        os.environ["ORBITS_REQUIRE_IDENTITY"] = "true"
        for tool in (self.tool, command_gate_tool(self.gate)):
            self.assertTrue(tool(action="estop", reason="drill")["estop_active"])


if __name__ == "__main__":
    unittest.main()
