"""Local validation for the Aurora production-profile template and its dev sibling.

These tests never deploy or call AWS.
"""

from __future__ import annotations

import unittest

from tests.test_templates import TEMPLATE_DIR, _lint, _template

DEV = "aurora-serverless.yaml"
PROD = "aurora-serverless-prod.yaml"

# Owner-confirmed (Q4) default pair. AWS support for this pair is NOT verified here; see
# https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-serverless-v2.requirements.html
SUPPORTED_ENGINE_PAIRS = {("16.4", "aurora-postgresql16")}

SHARED_CLUSTER_PROPERTIES = (
    "Engine",
    "EngineVersion",
    "DatabaseName",
    "MasterUsername",
    "ManageMasterUserPassword",
    "MasterUserSecret",
    "DBClusterParameterGroupName",
    "StorageEncrypted",
    "KmsKeyId",
    "DBSubnetGroupName",
    "VpcSecurityGroupIds",
    "DeletionProtection",
    "CopyTagsToSnapshot",
    "EnableIAMDatabaseAuthentication",
    "EnableCloudwatchLogsExports",
)
SHARED_PARAMETERS = (
    "VpcId",
    "PrivateSubnetIds",
    "ClientSecurityGroupId",
    "DatabaseName",
    "MasterUsername",
    "EngineVersion",
    "ParameterGroupFamily",
)
SHARED_INSTANCE_PROPERTIES = (
    "Engine",
    "DBInstanceClass",
    "DBClusterIdentifier",
    "PubliclyAccessible",
    "AutoMinorVersionUpgrade",
)


def _resources(name: str) -> dict[str, dict]:
    return _template(name)["Resources"]


def _instances(name: str) -> list[dict]:
    return [r for r in _resources(name).values() if r["Type"] == "AWS::RDS::DBInstance"]


class AuroraProdTemplateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.resources = _resources(PROD)
        self.cluster = self.resources["DatabaseCluster"]
        self.props = self.cluster["Properties"]

    def test_cfn_lint_clean_on_both(self) -> None:
        _lint(DEV)
        _lint(PROD)

    def test_capacity_never_pauses_to_zero(self) -> None:
        scaling = self.props["ServerlessV2ScalingConfiguration"]
        self.assertGreater(scaling["MinCapacity"], 0)
        self.assertNotIn("SecondsUntilAutoPause", scaling)
        self.assertEqual(scaling["MaxCapacity"], {"Ref": "MaxCapacity"})
        self.assertEqual(_template(PROD)["Parameters"]["MaxCapacity"]["Default"], 4)

    def test_two_private_instances_in_different_azs(self) -> None:
        instances = _instances(PROD)
        self.assertEqual(len(instances), 2)
        writer = self.resources["WriterInstance"]
        reader = self.resources["ReaderInstance"]
        self.assertEqual(writer["Properties"]["PromotionTier"], 0)
        self.assertEqual(writer["Properties"]["AvailabilityZone"], {"Ref": "WriterAvailabilityZone"})
        self.assertEqual(reader["Properties"]["PromotionTier"], 1)
        self.assertEqual(reader["Properties"]["AvailabilityZone"], {"Ref": "ReaderAvailabilityZone"})
        self.assertEqual(reader["DependsOn"], "WriterInstance")
        rule = _template(PROD)["Rules"]["InstancesInDifferentAvailabilityZones"]
        self.assertEqual(
            rule["Assertions"][0]["Assert"],
            {"Fn::Not": [{"Fn::Equals": [{"Ref": "WriterAvailabilityZone"}, {"Ref": "ReaderAvailabilityZone"}]}]},
        )
        for instance in instances:
            self.assertEqual(instance["Properties"]["DBInstanceClass"], "db.serverless")
            self.assertIs(instance["Properties"]["PubliclyAccessible"], False)

    def test_backups_and_deletion_policies(self) -> None:
        self.assertGreaterEqual(self.props["BackupRetentionPeriod"], 35)
        self.assertIs(self.props["DeletionProtection"], True)
        self.assertEqual(self.cluster["DeletionPolicy"], "Snapshot")
        self.assertEqual(self.cluster["UpdateReplacePolicy"], "Snapshot")
        key = self.resources["DatabaseKey"]
        self.assertEqual(key["DeletionPolicy"], "Retain")
        self.assertEqual(key["UpdateReplacePolicy"], "Retain")

    def test_encrypted_with_customer_key_and_tls(self) -> None:
        self.assertEqual(self.resources["DatabaseKey"]["Type"], "AWS::KMS::Key")
        self.assertTrue(self.resources["DatabaseKey"]["Properties"]["EnableKeyRotation"])
        self.assertIs(self.props["StorageEncrypted"], True)
        self.assertEqual(self.props["KmsKeyId"], {"Ref": "DatabaseKey"})
        parameters = self.resources["DatabaseParameterGroup"]["Properties"]["Parameters"]
        self.assertEqual(parameters["rds.force_ssl"], "1")
        self.assertIn("pgaudit", parameters["shared_preload_libraries"].split(","))
        self.assertEqual(parameters["pgaudit.log"], "ddl,role,write")

    def test_log_group_retention_and_key(self) -> None:
        log_group = self.resources["DatabaseLogGroup"]
        self.assertEqual(log_group["Type"], "AWS::Logs::LogGroup")
        self.assertEqual(log_group["Properties"]["RetentionInDays"], 2557)
        self.assertEqual(log_group["Properties"]["KmsKeyId"], {"Fn::GetAtt": ["DatabaseKey", "Arn"]})
        self.assertEqual(
            log_group["Properties"]["LogGroupName"],
            {"Fn::Sub": "/aws/rds/cluster/${ClusterIdentifier}/postgresql"},
        )
        self.assertEqual(self.props["DBClusterIdentifier"], {"Ref": "ClusterIdentifier"})
        self.assertEqual(self.cluster["DependsOn"], "DatabaseLogGroup")
        self.assertEqual(log_group["DeletionPolicy"], "RetainExceptOnCreate")
        self.assertEqual(log_group["UpdateReplacePolicy"], "Retain")

    def test_key_policy_lets_logs_use_key_for_cluster_log_group_only(self) -> None:
        statements = self.resources["DatabaseKey"]["Properties"]["KeyPolicy"]["Statement"]
        logs = [
            s for s in statements if s["Principal"].get("Service") == {"Fn::Sub": "logs.${AWS::Region}.amazonaws.com"}
        ]
        self.assertEqual(len(logs), 1)
        self.assertIn("kms:Encrypt", logs[0]["Action"])
        self.assertIn("kms:GenerateDataKey*", logs[0]["Action"])
        log_group_name = self.resources["DatabaseLogGroup"]["Properties"]["LogGroupName"]["Fn::Sub"]
        self.assertEqual(
            logs[0]["Condition"]["ArnEquals"]["kms:EncryptionContext:aws:logs:arn"],
            {"Fn::Sub": "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:" + log_group_name},
        )
        self.assertEqual(self.props["EnableCloudwatchLogsExports"], ["postgresql"])

    def test_data_classification_only_fake_only(self) -> None:
        parameter = _template(PROD)["Parameters"]["DataClassification"]
        self.assertEqual(parameter["Default"], "fake-only")
        self.assertEqual(parameter["AllowedValues"], ["fake-only"])
        text = (TEMPLATE_DIR / PROD).read_text(encoding="utf-8")
        self.assertNotIn("Value: fake-only", text)

    def test_no_public_ingress_or_password(self) -> None:
        for rule in self.resources["DatabaseSecurityGroup"]["Properties"]["SecurityGroupIngress"]:
            self.assertNotIn("CidrIp", rule)
            self.assertNotIn("CidrIpv6", rule)
            self.assertIn("SourceSecurityGroupId", rule)
        text = (TEMPLATE_DIR / PROD).read_text(encoding="utf-8")
        self.assertNotIn("0.0.0.0/0", text)
        self.assertNotIn("::/0", text)
        self.assertNotRegex(text, r"(?m)^\s*MasterUserPassword:")
        self.assertNotIn("MasterUserPassword", self.props)


class AuroraSharedPropertiesTest(unittest.TestCase):
    def test_master_secret_uses_customer_key_in_both(self) -> None:
        for name in (DEV, PROD):
            with self.subTest(template=name):
                props = _resources(name)["DatabaseCluster"]["Properties"]
                self.assertEqual(props["MasterUserSecret"], {"KmsKeyId": {"Ref": "DatabaseKey"}})
                self.assertNotIn("MasterUserPassword", props)

    def test_engine_pair_in_allowlist(self) -> None:
        for name in (DEV, PROD):
            with self.subTest(template=name):
                parameters = _template(name)["Parameters"]
                pair = (parameters["EngineVersion"]["Default"], parameters["ParameterGroupFamily"]["Default"])
                self.assertIn(pair, SUPPORTED_ENGINE_PAIRS)

    def test_dev_and_prod_do_not_drift(self) -> None:
        dev, prod = _template(DEV), _template(PROD)
        for key in SHARED_PARAMETERS:
            with self.subTest(parameter=key):
                dev_parameter = {k: v for k, v in dev["Parameters"][key].items() if k != "Description"}
                prod_parameter = {k: v for k, v in prod["Parameters"][key].items() if k != "Description"}
                self.assertEqual(dev_parameter, prod_parameter)
        dev_res, prod_res = dev["Resources"], prod["Resources"]
        for key in SHARED_CLUSTER_PROPERTIES:
            with self.subTest(cluster_property=key):
                self.assertEqual(
                    dev_res["DatabaseCluster"]["Properties"][key], prod_res["DatabaseCluster"]["Properties"][key]
                )
        self.assertEqual(
            dev_res["DatabaseSecurityGroup"]["Properties"], prod_res["DatabaseSecurityGroup"]["Properties"]
        )
        self.assertEqual(
            dev_res["DatabaseSubnetGroup"]["Properties"]["SubnetIds"],
            prod_res["DatabaseSubnetGroup"]["Properties"]["SubnetIds"],
        )
        self.assertEqual(
            dev_res["DatabaseParameterGroup"]["Properties"]["Family"],
            prod_res["DatabaseParameterGroup"]["Properties"]["Family"],
        )
        self.assertEqual(
            dev_res["DatabaseParameterGroup"]["Properties"]["Parameters"]["rds.force_ssl"],
            prod_res["DatabaseParameterGroup"]["Properties"]["Parameters"]["rds.force_ssl"],
        )
        self.assertEqual(
            dev_res["DatabaseKey"]["Properties"]["EnableKeyRotation"],
            prod_res["DatabaseKey"]["Properties"]["EnableKeyRotation"],
        )
        dev_instance = _instances(DEV)[0]["Properties"]
        for instance in _instances(PROD):
            for key in SHARED_INSTANCE_PROPERTIES:
                with self.subTest(instance_property=key):
                    self.assertEqual(dev_instance[key], instance["Properties"][key])


if __name__ == "__main__":
    unittest.main()
