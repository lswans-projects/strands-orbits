"""Greenlight code-bucket creation: secure defaults and CLI wiring."""

from __future__ import annotations

import io
import unittest
from unittest import mock

from botocore.exceptions import ClientError

from strands_orbits import cli
from strands_orbits.awssetup import AwsSettings
from strands_orbits.greenlight_bucket import BucketError, create_code_bucket, validate_bucket_name


class FakeS3:
    def __init__(self, create_error=None):
        self.create_error = create_error
        self.calls = []
        self.waited = False

    def create_bucket(self, **kwargs):
        self.calls.append(("create_bucket", kwargs))
        if self.create_error:
            raise self.create_error

    def put_public_access_block(self, **kwargs):
        self.calls.append(("public_access", kwargs))

    def put_bucket_encryption(self, **kwargs):
        self.calls.append(("encryption", kwargs))

    def put_bucket_versioning(self, **kwargs):
        self.calls.append(("versioning", kwargs))

    def put_bucket_ownership_controls(self, **kwargs):
        self.calls.append(("ownership", kwargs))

    def get_waiter(self, _name):
        outer = self

        class Waiter:
            def wait(self, **kwargs):
                outer.waited = True

        return Waiter()


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "CreateBucket")


class BucketTest(unittest.TestCase):
    def test_create_secures_a_new_bucket(self):
        s3 = FakeS3()
        result = create_code_bucket("orbits-code-123", profile="approver", region="us-east-2", client=s3)
        self.assertTrue(result["created"])
        self.assertTrue(s3.waited)
        kinds = [name for name, _ in s3.calls]
        self.assertEqual(
            kinds,
            ["create_bucket", "public_access", "encryption", "versioning", "ownership"],
        )
        create = s3.calls[0][1]
        self.assertEqual(create["CreateBucketConfiguration"], {"LocationConstraint": "us-east-2"})
        public = s3.calls[1][1]["PublicAccessBlockConfiguration"]
        self.assertTrue(all(public.values()))
        encryption = s3.calls[2][1]["ServerSideEncryptionConfiguration"]
        self.assertEqual(
            encryption["Rules"][0]["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"],
            "AES256",
        )

    def test_us_east_1_needs_no_location_constraint(self):
        s3 = FakeS3()
        create_code_bucket("orbits-code-123", profile="approver", region="us-east-1", client=s3)
        self.assertNotIn("CreateBucketConfiguration", s3.calls[0][1])

    def test_an_owned_bucket_is_reused(self):
        s3 = FakeS3(client_error("BucketAlreadyOwnedByYou"))
        result = create_code_bucket("orbits-code-123", profile="approver", region="us-east-2", client=s3)
        self.assertFalse(result["created"])

    def test_a_bucket_owned_elsewhere_is_refused(self):
        s3 = FakeS3(client_error("BucketAlreadyExists"))
        with self.assertRaises(BucketError):
            create_code_bucket("orbits-code-123", profile="approver", region="us-east-2", client=s3)

    def test_bad_names_are_refused(self):
        for name in ("ab", "Has-Caps", "has..dots", "has.-dash"):
            with self.assertRaises(BucketError):
                validate_bucket_name(name)

    def test_cli_prints_the_upload_command(self):
        out = io.StringIO()
        with (
            mock.patch(
                "strands_orbits.awssetup.from_environment",
                return_value=AwsSettings(profile="agent", approver_profile="approver", region="us-east-2"),
            ),
            mock.patch(
                "strands_orbits.greenlight_bucket.create_code_bucket",
                return_value={
                    "bucket": "orbits-code-123",
                    "region": "us-east-2",
                    "created": True,
                },
            ) as create,
            mock.patch("sys.stdout", out),
        ):
            self.assertEqual(
                cli.main(
                    [
                        "greenlight",
                        "create-bucket",
                        "--bucket",
                        "orbits-code-123",
                    ]
                ),
                0,
            )
        create.assert_called_once_with("orbits-code-123", profile="approver", region="us-east-2")
        text = out.getvalue()
        self.assertIn("s3://orbits-code-123", text)
        self.assertIn("aws s3 cp orbits-gateway-tools.zip", text)


if __name__ == "__main__":
    unittest.main()
