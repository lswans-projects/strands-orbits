"""Acceptance tests for identity checks (D1-D4)."""

import unittest
from datetime import UTC, datetime, timedelta

from strands_orbits import (
    AccessDenied,
    AuroraSchemaSkill,
    ClaimRevoked,
    IdentityBoundTool,
    IdentityService,
    RevocationStore,
    SecureDataTool,
    TokenExpired,
    TokenInvalid,
    TokenSigner,
    ToolOutputFilter,
    USPersonClaimRequired,
)


class IdentityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
        self.signer = TokenSigner(b"test-secret-not-a-real-key")
        self.revocations = RevocationStore()
        self.service = IdentityService(self.signer, revocations=self.revocations)
        self.secure = SecureDataTool(
            self.service,
            output_filter=ToolOutputFilter(AuroraSchemaSkill.default()),
        )

    def test_d1_missing_us_person_claim_denies_every_data_tool(self) -> None:
        token = self.signer.issue("alice", us_person=False, now=self.now, ttl_seconds=300)
        calls = [
            lambda: self.service.authorize(token, now=self.now),
            lambda: self.secure.filter_aggregates(
                token,
                "component_telemetry",
                "power",
                [1, 2, 3, 4, 5],
                group_size=5,
                now=self.now,
            ),
            lambda: self.secure.filter_rows(
                token,
                "component_telemetry",
                "power",
                [],
                group_size=5,
                now=self.now,
            ),
            lambda: self.secure.call(token, lambda user_id: user_id, now=self.now),
        ]
        for call in calls:
            with self.assertRaises(USPersonClaimRequired):
                call()

    def test_d2_revocation_denies_next_call(self) -> None:
        token = self.signer.issue("alice", us_person=True, now=self.now, ttl_seconds=3600)
        self.assertEqual(self.service.authorize(token, now=self.now).subject, "alice")
        self.revocations.revoke_subject("alice", at=self.now + timedelta(seconds=1))
        with self.assertRaises(ClaimRevoked):
            self.service.authorize(token, now=self.now + timedelta(seconds=2))
        with self.assertRaises(ClaimRevoked):
            self.secure.call(token, lambda user_id: user_id, now=self.now + timedelta(seconds=2))

    def test_non_ascii_token_is_invalid(self) -> None:
        with self.assertRaises(TokenInvalid):
            self.signer.verify("é.é", now=self.now)

    def test_unencodable_token_is_invalid(self) -> None:
        with self.assertRaises(TokenInvalid):
            self.service.authorize("payload.signature" + chr(0xD800), now=self.now)

    def test_out_of_range_ttl_is_refused(self) -> None:
        for ttl in (1e12, 1e20):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.signer.issue("alice", us_person=True, now=self.now, ttl_seconds=ttl)

    def test_boolean_ttl_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.signer.issue("alice", us_person=True, now=self.now, ttl_seconds=True)

    def test_d3_expired_token_is_denied(self) -> None:
        token = self.signer.issue("alice", us_person=True, now=self.now, ttl_seconds=1)
        with self.assertRaises(TokenExpired):
            self.service.authorize(token, now=self.now + timedelta(seconds=2))

    def test_d4_tool_uses_only_token_identity(self) -> None:
        token = self.signer.issue("alice", us_person=True, now=self.now, ttl_seconds=300)
        tool = IdentityBoundTool(self.service, lambda user_id, **kwargs: {"user_id": user_id, **kwargs})
        result = tool.call(token, user_id="bob", act_as=None, now=self.now, value=7)
        self.assertEqual(result["user_id"], "alice")
        self.assertEqual(result["value"], 7)
        with self.assertRaises(AccessDenied):
            tool.call(token, act_as="bob", now=self.now)


if __name__ == "__main__":
    unittest.main()
