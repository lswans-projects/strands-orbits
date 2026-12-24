from __future__ import annotations

import unittest
from typing import Any

from strands_orbits.grants import MemoryGrants
from strands_orbits.readiness import check_proof, proof_key, toggle_test

INSTANCE = "i-0123456789abcdef0"


class Ec2:
    def __init__(self) -> None:
        self.state = "stopped"
        self.calls: list[str] = []

    def describe_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        return {"Reservations": [{"Instances": [{"State": {"Name": self.state}}]}]}

    def start_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        self.calls.append("start")
        self.state = "running"
        return {}

    def stop_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        self.calls.append("stop")
        self.state = "stopped"
        return {}


class Ssm:
    def __init__(self, online: bool = True, service: str = "active") -> None:
        self.online, self.service = online, service

    def describe_instance_information(self, Filters: list[Any]) -> dict[str, Any]:
        return {"InstanceInformationList": [{"PingStatus": "Online"}] if self.online else []}

    def send_command(self, **kw: Any) -> dict[str, Any]:
        return {"Command": {"CommandId": "c1"}}

    def get_command_invocation(self, **kw: Any) -> dict[str, Any]:
        return {"Status": "Success", "StandardOutputContent": self.service + "\n"}


def run(ssm: Ssm) -> tuple[Any, MemoryGrants, Ec2]:
    store, ec2 = MemoryGrants(), Ec2()
    result = toggle_test(
        ec2, ssm, store, INSTANCE, "alex", online_timeout=20, sleep=lambda _s: None, clock=lambda: 1000
    )
    return result, store, ec2


class ToggleTest(unittest.TestCase):
    def test_a_full_pass_starts_stops_and_writes_a_proof(self) -> None:
        result, store, ec2 = run(Ssm())
        self.assertTrue(result.ready)
        self.assertEqual(ec2.calls, ["start", "stop"])
        self.assertTrue(check_proof(store, INSTANCE, 1001).ready)
        self.assertFalse(check_proof(store, INSTANCE, 1000 + 25 * 3600).ready)

    def test_a_receiver_that_never_comes_online_writes_no_proof_and_is_stopped(self) -> None:
        result, store, ec2 = run(Ssm(online=False))
        self.assertFalse(result.ready)
        self.assertEqual(ec2.calls, ["start", "stop"])
        self.assertIsNone(store.get(proof_key(INSTANCE)))

    def test_an_inactive_capture_service_writes_no_proof(self) -> None:
        result, store, _ec2 = run(Ssm(service="inactive"))
        self.assertFalse(result.ready)
        self.assertIsNone(store.get(proof_key(INSTANCE)))

    def test_no_receiver_means_not_ready(self) -> None:
        self.assertFalse(check_proof(MemoryGrants(), "", 0).ready)
