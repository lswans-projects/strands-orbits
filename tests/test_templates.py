"""Local validation for native CloudFormation templates.

These tests never deploy or call AWS. They check syntax, resource shape,
and the demo's private-data and no-uplink boundaries.
"""

from __future__ import annotations

import ipaddress
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = ROOT / "templates"


def _template(name: str) -> dict[str, object]:
    path = TEMPLATE_DIR / name
    if not path.is_file():
        raise AssertionError(f"missing template: {path}")
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise AssertionError(f"template {name} must be a mapping")
    return loaded


def _resources(name: str) -> dict[str, dict[str, object]]:
    resources = _template(name).get("Resources")
    if not isinstance(resources, dict):
        raise AssertionError(f"template {name} has no resources")
    return resources


def _lint(name: str) -> None:
    path = TEMPLATE_DIR / name
    lint_binary = shutil.which("cfn-lint")
    if lint_binary is None:
        raise AssertionError("cfn-lint is required for template validation")
    result = subprocess.run(  # noqa: S603
        [lint_binary, str(path), "--format", "json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"cfn-lint failed for {name}:\n{result.stdout}\n{result.stderr}")
    matches = json.loads(result.stdout or "[]")
    if matches:
        raise AssertionError(f"cfn-lint findings for {name}: {matches}")


class AuroraTemplateTest(unittest.TestCase):
    def test_aurora_template_is_private_encrypted_and_serverless(self) -> None:
        _lint("aurora-serverless.yaml")
        resources = _resources("aurora-serverless.yaml")
        cluster = resources["DatabaseCluster"]
        instance = resources["DatabaseInstance"]
        subnet_group = resources["DatabaseSubnetGroup"]
        security_group = resources["DatabaseSecurityGroup"]
        key = resources["DatabaseKey"]

        self.assertEqual(cluster["Type"], "AWS::RDS::DBCluster")
        self.assertEqual(instance["Type"], "AWS::RDS::DBInstance")
        self.assertEqual(subnet_group["Type"], "AWS::RDS::DBSubnetGroup")
        self.assertEqual(security_group["Type"], "AWS::EC2::SecurityGroup")
        self.assertEqual(key["Type"], "AWS::KMS::Key")

        cluster_properties = cluster["Properties"]
        self.assertEqual(cluster_properties["Engine"], "aurora-postgresql")
        self.assertTrue(cluster_properties["StorageEncrypted"])
        self.assertTrue(cluster_properties["ManageMasterUserPassword"])
        self.assertNotIn("MasterUserPassword", cluster_properties)
        self.assertEqual(
            cluster_properties["ServerlessV2ScalingConfiguration"],
            {"MinCapacity": 0, "MaxCapacity": 1, "SecondsUntilAutoPause": 86400},
        )
        self.assertEqual(instance["Properties"]["DBInstanceClass"], "db.serverless")
        self.assertFalse(instance["Properties"]["PubliclyAccessible"])
        self.assertTrue(key["Properties"]["EnableKeyRotation"])

        ingress = security_group["Properties"]["SecurityGroupIngress"]
        self.assertTrue(ingress)
        for rule in ingress:
            self.assertNotIn("CidrIp", rule)
            self.assertNotIn("CidrIpv6", rule)
            self.assertIn("SourceSecurityGroupId", rule)

        text = (TEMPLATE_DIR / "aurora-serverless.yaml").read_text(encoding="utf-8")
        self.assertNotIn("0.0.0.0/0", text)
        self.assertNotIn("::/0", text)
        self.assertNotIn("\n      MasterUserPassword:", text)


class GroundStationTemplateTest(unittest.TestCase):
    def test_ground_station_template_is_downlink_only_and_private(self) -> None:
        _lint("ground-station-contact.yaml")
        resources = _resources("ground-station-contact.yaml")
        mission = resources["MissionProfile"]
        tracking = resources["TrackingConfig"]
        downlink = resources["AntennaDownlinkConfig"]
        endpoint_config = resources["DataflowEndpointConfig"]
        endpoint_group = resources["DataflowEndpointGroup"]

        self.assertEqual(mission["Type"], "AWS::GroundStation::MissionProfile")
        self.assertEqual(tracking["Type"], "AWS::GroundStation::Config")
        self.assertEqual(downlink["Type"], "AWS::GroundStation::Config")
        self.assertEqual(endpoint_config["Type"], "AWS::GroundStation::Config")
        self.assertEqual(endpoint_config["DependsOn"], "DataflowEndpointGroup")
        self.assertEqual(endpoint_group["Type"], "AWS::GroundStation::DataflowEndpointGroup")
        self.assertEqual(mission["Properties"]["TrackingConfigArn"], {"Ref": "TrackingConfig"})
        self.assertEqual(
            mission["Properties"]["DataflowEdges"],
            [{"Source": {"Ref": "AntennaDownlinkConfig"}, "Destination": {"Ref": "DataflowEndpointConfig"}}],
        )
        self.assertNotIn("AntennaUplinkConfig", json.dumps(resources))
        self.assertNotIn("UplinkEchoConfig", json.dumps(resources))

        details = endpoint_group["Properties"]["EndpointDetails"][0]
        address = details["Endpoint"]["Address"]["Name"]
        if isinstance(address, str):
            self.assertTrue(ipaddress.ip_address(address).is_private)
        self.assertEqual(details["Endpoint"]["Name"], "demo-downlink")
        self.assertEqual(
            endpoint_config["Properties"]["ConfigData"]["DataflowEndpointConfig"]["DataflowEndpointName"],
            "demo-downlink",
        )

        text = (TEMPLATE_DIR / "ground-station-contact.yaml").read_text(encoding="utf-8")
        self.assertNotIn("0.0.0.0/0", text)
        self.assertNotIn("::/0", text)
        self.assertNotIn("AntennaUplink", text)
        self.assertNotIn("UplinkEcho", text)

    def test_endpoint_address_pattern_rejects_invalid_octets(self) -> None:
        parameters = _template("ground-station-contact.yaml")["Parameters"]
        pattern = parameters["EndpointAddress"]["AllowedPattern"]
        self.assertIsNotNone(re.fullmatch(pattern, "10.0.0.10"))
        self.assertIsNone(re.fullmatch(pattern, "999.999.999.999"))
        self.assertIsNone(re.fullmatch(pattern, "192.168.1.256"))


class ManagedDemodTemplateTest(unittest.TestCase):
    def test_managed_demod_is_generic_and_lint_clean(self) -> None:
        _lint("managed-demod.yaml")
        text = (TEMPLATE_DIR / "managed-demod.yaml").read_text(encoding="utf-8")
        self.assertNotIn("0.0.0.0/0", text)
        self.assertNotIn("::/0", text)
        self.assertNotIn("aws-gs-managed-demod-lswans", text)
        self.assertNotIn("subnet-05caa783b6b78d9d6", text)
        self.assertNotIn("vpc-0f53697c6883cd4cc", text)
        self.assertIn("SnppJpssMissionProfileArn:", text)
        self.assertIn("ReceiverInstanceId:", text)


if __name__ == "__main__":
    unittest.main()
