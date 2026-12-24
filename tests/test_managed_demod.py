"""The managed demod receiver template and deployment defaults."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from strands_orbits import awssetup, managed_demod


class TemplateTest(unittest.TestCase):
    def test_template_is_generic_and_has_outputs(self) -> None:
        text = managed_demod.template_path().read_text(encoding="utf-8")
        self.assertNotRegex(text, r"subnet-[0-9a-f]{17}")
        self.assertNotRegex(text, r"vpc-[0-9a-f]{17}")
        self.assertNotRegex(text, r"aws-gs-managed-demod-[a-z0-9-]*-\d{12}")
        self.assertIn("ReceiverInstanceId:", text)
        self.assertIn("SnppJpssMissionProfileArn:", text)
        self.assertIn("InstanceType: !Ref ReceiverInstanceType", text)


class _Missing(Exception):
    response = {"Error": {"Code": "404"}}


class FakeS3:
    def __init__(self) -> None:
        self.created: list[str] = []
        self.encrypted: list[str] = []
        self.objects: list[str] = []

    def put_object(self, **kwargs: object) -> None:
        self.objects.append(str(kwargs["Key"]))

    def head_bucket(self, Bucket: str) -> None:
        if Bucket not in self.created:
            raise _Missing()

    def create_bucket(self, **kwargs: object) -> None:
        self.created.append(str(kwargs["Bucket"]))

    def put_public_access_block(self, **kwargs: object) -> None:
        pass

    def put_bucket_encryption(self, **kwargs: object) -> None:
        self.encrypted.append(str(kwargs["Bucket"]))

    def put_bucket_versioning(self, **kwargs: object) -> None:
        pass


class FakeEc2:
    def describe_vpcs(self, **kwargs: object) -> dict[str, object]:
        return {"Vpcs": [{"VpcId": "vpc-test"}]}

    def describe_subnets(self, **kwargs: object) -> dict[str, object]:
        return {
            "Subnets": [
                {"SubnetId": "subnet-private", "MapPublicIpOnLaunch": False, "AvailabilityZone": "us-east-2a"},
                {"SubnetId": "subnet-public", "MapPublicIpOnLaunch": True, "AvailabilityZone": "us-east-2b"},
            ]
        }

    def describe_route_tables(self, **kwargs: object) -> dict[str, object]:
        return {"RouteTables": [{"RouteTableId": "rtb-test"}]}


class FakeSts:
    def get_caller_identity(self) -> dict[str, str]:
        return {"Account": "111122223333"}


class FakeCloudFormation:
    def __init__(self, *, exists: bool = False, with_outputs: bool = True) -> None:
        self.created = exists
        self.with_outputs = with_outputs
        self.parameters: list[dict[str, str]] = []

    def describe_stacks(self, StackName: str) -> dict[str, object]:
        if not self.created:
            raise RuntimeError("stack does not exist")
        if not self.with_outputs:
            return {"Stacks": [{}]}
        return {
            "Stacks": [
                {
                    "Outputs": [
                        {
                            "OutputKey": "SnppJpssMissionProfileArn",
                            "OutputValue": "arn:aws:groundstation:us-east-2:111122223333:mission-profile/abc",
                        },
                        {"OutputKey": "ReceiverInstanceId", "OutputValue": "i-0123456789abcdef0"},
                        {"OutputKey": "DataflowEndpointGroupId", "OutputValue": "dg-1"},
                        {"OutputKey": "ReceiverAddress", "OutputValue": "10.0.0.10"},
                    ]
                }
            ]
        }

    def create_stack(self, **kwargs: object) -> None:
        self.created = True
        self.parameters = list(kwargs["Parameters"])  # type: ignore[arg-type]

    def get_waiter(self, name: str) -> FakeCloudFormation:
        return self

    def wait(self, **kwargs: object) -> None:
        pass

    def describe_stack_resource(self, StackName: str, LogicalResourceId: str) -> dict[str, object]:
        ids = {
            "SnppJpssMissionProfile": (
                "e8fd268a-0552-47de-9b66-2ad4ca4eac17|"
                "arn:aws:groundstation:us-east-2:111122223333:mission-profile/"
                "e8fd268a-0552-47de-9b66-2ad4ca4eac17"
            ),
            "ReceiverInstance": "i-0a2c7805a3546d96d",
            "DataflowEndpointGroup": "a1349be6-d3ad-46fa-ba99-e2f780e73ccb",
        }
        return {"StackResourceDetail": {"PhysicalResourceId": ids[LogicalResourceId]}}


class FakeSession:
    def __init__(self, *, cloudformation: FakeCloudFormation | None = None, **kwargs: object) -> None:
        self.s3 = FakeS3()
        self.cloudformation = cloudformation or FakeCloudFormation()

    def client(self, service: str, region_name: str | None = None) -> object:
        return {
            "s3": self.s3,
            "ec2": FakeEc2(),
            "sts": FakeSts(),
            "cloudformation": self.cloudformation,
        }[service]


class DeployTest(unittest.TestCase):
    def test_deploy_creates_bucket_stack_and_saves_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            env = {"ORBITS_CONFIG_DIR": folder, managed_demod.SKIP_ENV: "0"}
            with mock.patch.dict(os.environ, env, clear=False):
                settings = awssetup.AwsSettings(profile="test", region="us-east-2")
                config = managed_demod.deploy(
                    settings,
                    session_factory=lambda **kwargs: FakeSession(),
                    out=lambda message: None,
                )
                self.assertEqual(
                    config.mission_profile_arn, "arn:aws:groundstation:us-east-2:111122223333:mission-profile/abc"
                )
                self.assertEqual(config.receiver_instance_id, "i-0123456789abcdef0")
                self.assertEqual(config.bucket, "strands-orbits-managed-demod-111122223333-us-east-2")
                self.assertEqual(config.vpc_id, "vpc-test")
                self.assertEqual(config.subnet_id, "subnet-public")
                saved = managed_demod.load_config()
                self.assertEqual(saved.receiver_instance_id, "i-0123456789abcdef0")

    def test_deploy_can_be_skipped_for_tests(self) -> None:
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.dict(os.environ, {"ORBITS_CONFIG_DIR": folder, managed_demod.SKIP_ENV: "1"}),
        ):
            config = managed_demod.deploy(
                awssetup.AwsSettings(profile="test"),
                session_factory=lambda **kwargs: self.fail("must not call AWS"),
            )
            self.assertEqual(config, managed_demod.ManagedDemodConfig())

    def test_an_existing_stack_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            env = {"ORBITS_CONFIG_DIR": folder, managed_demod.SKIP_ENV: "0"}
            with mock.patch.dict(os.environ, env, clear=False):
                cloudformation = FakeCloudFormation(exists=True, with_outputs=False)
                config = managed_demod.deploy(
                    awssetup.AwsSettings(profile="test", region="us-east-2"),
                    session_factory=lambda **kwargs: FakeSession(cloudformation=cloudformation),
                )
                self.assertEqual(
                    config.mission_profile_arn,
                    "arn:aws:groundstation:us-east-2:111122223333:mission-profile/e8fd268a-0552-47de-9b66-2ad4ca4eac17",
                )
                self.assertEqual(config.receiver_instance_id, "i-0a2c7805a3546d96d")
                self.assertEqual(config.dataflow_endpoint_group_id, "a1349be6-d3ad-46fa-ba99-e2f780e73ccb")


if __name__ == "__main__":
    unittest.main()
