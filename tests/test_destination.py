from __future__ import annotations

import unittest
from typing import Any

from strands_orbits.destination import verify_data_destination
from tests.test_groundstation import GOOD_PROFILE, FakeGroundStation, config

INSTANCE = "i-0123456789abcdef0"
S3_ONLY = {"dataflowEdges": [[config("antenna-downlink"), config("s3-recording")]]}
EC2_ONLY = {"dataflowEdges": [[config("antenna-downlink-demod-decode"), config("dataflow-endpoint")]]}


class Ec2:
    def __init__(self, state: str = "running") -> None:
        self.state = state

    def describe_instances(self, InstanceIds: list[str]) -> dict[str, Any]:
        return {"Reservations": [{"Instances": [{"State": {"Name": self.state}}]}]}


class Ssm:
    def __init__(self, online: bool) -> None:
        self.online = online

    def describe_instance_information(self, Filters: list[Any]) -> dict[str, Any]:
        return {"InstanceInformationList": [{"PingStatus": "Online"}] if self.online else []}


class S3:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok

    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        if not self.ok:
            raise RuntimeError("404")
        return {}


def check(profile: dict[str, Any], **kw: Any) -> Any:
    return verify_data_destination(FakeGroundStation(), profile, receiver_instance_id=INSTANCE, **kw)


class DestinationTest(unittest.TestCase):
    def test_s3_alone_is_confirmed(self) -> None:
        status = check(S3_ONLY, s3=S3())
        self.assertTrue(status.confirmed)
        self.assertEqual(status.kind, "s3")

    def test_s3_bucket_missing_is_refused(self) -> None:
        self.assertFalse(check(S3_ONLY, s3=S3(ok=False)).confirmed)

    def test_ec2_needs_running_and_ssm_online(self) -> None:
        self.assertTrue(check(EC2_ONLY, ec2=Ec2(), ssm=Ssm(True)).confirmed)
        self.assertFalse(check(EC2_ONLY, ec2=Ec2("stopped"), ssm=Ssm(True)).confirmed)
        self.assertFalse(check(EC2_ONLY, ec2=Ec2(), ssm=Ssm(False)).confirmed)

    def test_no_destination_is_refused(self) -> None:
        status = check({"dataflowEdges": [[config("tracking")]]}, s3=S3())
        self.assertFalse(status.confirmed)
        self.assertEqual(status.kind, "none")

    def test_s3_is_the_fallback_when_ec2_is_down(self) -> None:
        status = check(GOOD_PROFILE, ec2=Ec2("stopped"), ssm=Ssm(False), s3=S3())
        self.assertTrue(status.confirmed)
        self.assertEqual(status.kind, "s3")
