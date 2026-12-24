"""AWS setup: the saved settings, the profile gate, and the setup wizard."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from strands_orbits import awssetup, cli, features

ACCOUNT = "111122223333"
PROFILE = f"arn:aws:groundstation:us-east-2:{ACCOUNT}:mission-profile/0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/orbits-scheduler"
INSTANCE = "i-0123456789abcdef0"
IDENTITY = {"Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/Test/me", "Account": ACCOUNT}


def full(**changes: object) -> awssetup.AwsSettings:
    base = {
        "profile": "test-profile",
        "region": "us-east-2",
        "mission_profile_arn": PROFILE,
        "receiver_instance_id": INSTANCE,
        "scheduler_role_arn": ROLE,
    }
    base.update(changes)
    return awssetup.AwsSettings(**base)  # type: ignore[arg-type]


class SettingsFileTest(unittest.TestCase):
    def test_round_trip_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "aws.toml"
            awssetup.save_settings(
                full(gateway_url="https://abc.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp"), path
            )
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            loaded = awssetup.load_settings(path)
            self.assertEqual(
                loaded, full(gateway_url="https://abc.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp")
            )
            self.assertNotIn("token", path.read_text().lower())

    def test_a_missing_file_is_not_set_up_and_a_broken_file_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(awssetup.load_settings(Path(folder) / "none.toml"))
            bad = Path(folder) / "bad.toml"
            bad.write_text("profile = [\n")
            with self.assertRaises(awssetup.AwsSetupError):
                awssetup.load_settings(bad)

    def test_the_environment_is_never_overwritten(self) -> None:
        env = {"ORBITS_CONFIG_DIR": "/x/does-not-matter", "AWS_PROFILE": "mine", "ORBITS_GS_REGION": ""}
        with mock.patch.object(awssetup, "load_settings", return_value=full()):
            saved = awssetup.apply_environment(env)
        self.assertEqual(saved, full())
        self.assertEqual(env["AWS_PROFILE"], "mine")
        self.assertEqual(env["ORBITS_GS_REGION"], "")  # an explicit empty value is respected
        self.assertEqual(env["ORBITS_GS_MISSION_PROFILE_ARN"], PROFILE)
        self.assertEqual(env["AWS_REGION"], "us-east-2")

    def test_values_come_from_the_environment_first(self) -> None:
        env = {"AWS_PROFILE": "env-profile", "ORBITS_GS_REGION": "eu-west-1", "ORBITS_GS_MISSION_PROFILE_ARN": PROFILE}
        settings = awssetup.from_environment(env, full())
        self.assertEqual(
            (settings.profile, settings.region, settings.mission_profile_arn), ("env-profile", "eu-west-1", PROFILE)
        )


class ValidationTest(unittest.TestCase):
    def test_a_complete_setup_has_no_problems(self) -> None:
        self.assertEqual(awssetup.validate(full()), [])

    def test_missing_and_bad_values_are_named(self) -> None:
        problems = " ".join(awssetup.validate(awssetup.AwsSettings(region="")))
        for word in ("AWS profile", "Ground Station mission profile", "Region"):
            self.assertIn(word, problems)
        self.assertIn("must be set together", " ".join(awssetup.validate(full(scheduler_role_arn=""))))
        self.assertIn("mission profile", " ".join(awssetup.validate(full(mission_profile_arn="arn:aws:s3:::x"))))
        self.assertIn("receiver", " ".join(awssetup.validate(full(receiver_instance_id="not-an-instance"))))
        self.assertIn("loopback", " ".join(awssetup.validate(full(geonemo_url="https://example.com"))))
        self.assertIn("bucket", " ".join(awssetup.validate(full(pipeline_bucket="NOT_A_BUCKET"))))

    def test_greenlight_needs_a_gateway_and_table(self) -> None:
        self.assertEqual(
            awssetup.validate(full(), need_gateway=True),
            [
                "Greenlight needs the Gateway URL (https://<id>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp)",
                "Greenlight needs the grants table name",
            ],
        )


class FakeSts:
    def __init__(self, identity: object = None, error: Exception | None = None) -> None:
        self.identity, self.error = identity, error

    def get_caller_identity(self) -> object:
        if self.error:
            raise self.error
        return self.identity


class FakeSession:
    def __init__(self, identity: object = None, error: Exception | None = None) -> None:
        self.identity, self.error = identity, error

    def __call__(self, profile_name: str) -> object:
        return self

    def client(self, service: str, region_name: str | None = None) -> FakeSts:
        return FakeSts(self.identity, self.error)


class ProfileTest(unittest.TestCase):
    def test_a_working_profile_returns_its_identity(self) -> None:
        identity = awssetup.check_profile("p", "r", session_factory=FakeSession(IDENTITY))
        self.assertEqual(identity["Account"], ACCOUNT)

    def test_a_missing_profile_says_how_to_configure_one(self) -> None:
        with self.assertRaises(awssetup.AwsSetupError) as caught:
            awssetup.check_profile("", "us-east-2")
        self.assertIn("aws configure", str(caught.exception))

    def test_an_unknown_profile_is_named(self) -> None:
        class ProfileNotFound(Exception):
            pass

        ProfileNotFound.__name__ = "ProfileNotFound"
        with self.assertRaises(awssetup.AwsSetupError) as caught:
            awssetup.check_profile("ghost", "r", session_factory=FakeSession(error=ProfileNotFound()))
        self.assertIn("ghost", str(caught.exception))
        self.assertIn("aws configure", str(caught.exception))

    def test_expired_credentials_say_to_sign_in(self) -> None:
        class ExpiredToken(Exception):
            pass

        ExpiredToken.__name__ = "ExpiredToken"
        with self.assertRaises(awssetup.AwsSetupError) as caught:
            awssetup.check_profile("p", "r", session_factory=FakeSession(error=ExpiredToken()))
        self.assertIn("Sign in", str(caught.exception))

    def test_an_empty_identity_is_refused(self) -> None:
        with self.assertRaises(awssetup.AwsSetupError):
            awssetup.check_profile("p", "r", session_factory=FakeSession(identity={}))

    def test_no_profile_is_blocked_even_with_a_mission(self) -> None:
        env = {"ORBITS_GS_MISSION_PROFILE_ARN": PROFILE}
        with self.assertRaises(awssetup.AwsSetupError) as caught:
            awssetup.require_profile(env)
        self.assertIn("strands-orbits setup", str(caught.exception))

    def test_require_ready_needs_the_mission_profile(self) -> None:
        env = {"AWS_PROFILE": "p", "ORBITS_GS_REGION": "us-east-2"}
        with (
            mock.patch.object(awssetup, "check_profile", return_value=IDENTITY),
            self.assertRaises(awssetup.AwsSetupError) as caught,
        ):
            awssetup.require_ready(env)
        self.assertIn("mission profile", str(caught.exception))


class GreenlightGatewayTest(unittest.TestCase):
    def settings(self, **changes: object) -> awssetup.AwsSettings:
        base = {
            "profile": "p",
            "region": "us-east-2",
            "mission_profile_arn": PROFILE,
            "gateway_url": "https://abc.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp",
            "grants_table": "orbits-grants",
        }
        base.update(changes)
        return awssetup.AwsSettings(**base)  # type: ignore[arg-type]

    class FakeSession:
        def __init__(self, gateway: object = None, error: Exception | None = None) -> None:
            self.gateway, self.error = gateway, error

        def __call__(self, profile_name: str) -> object:
            return self

        def client(self, service: str, region_name: str | None = None) -> object:
            session = self

            class Client:
                def get_gateway(self, gatewayIdentifier: str) -> object:
                    if session.error:
                        raise session.error
                    return session.gateway

            return Client()

    def test_a_ready_gateway_with_an_enforcing_policy_engine_passes(self) -> None:
        gateway = {"status": "READY", "policyEngineConfiguration": {"arn": "arn:x", "mode": "ENFORCE"}}
        self.assertEqual(
            awssetup.verify_greenlight(self.settings(), session_factory=self.FakeSession(gateway)), gateway
        )

    def test_a_gateway_that_is_not_ready_is_refused(self) -> None:
        for gateway, word in (
            ({"status": "CREATING"}, "CREATING"),
            ({"status": "READY"}, "no policy engine"),
            ({"status": "READY", "policyEngineConfiguration": {"arn": "x", "mode": "LOG_ONLY"}}, "LOG_ONLY"),
        ):
            with self.assertRaises(awssetup.AwsSetupError) as caught:
                awssetup.verify_greenlight(self.settings(), session_factory=self.FakeSession(gateway))
            self.assertIn(word, str(caught.exception))

    def test_a_gateway_that_cannot_be_read_is_refused(self) -> None:
        with self.assertRaises(awssetup.AwsSetupError) as caught:
            awssetup.verify_greenlight(self.settings(), session_factory=self.FakeSession(error=RuntimeError("denied")))
        self.assertIn("could not check", str(caught.exception))

    def test_a_missing_gateway_is_refused_before_any_call(self) -> None:
        with self.assertRaises(awssetup.AwsSetupError):
            awssetup.verify_greenlight(self.settings(gateway_url=""))

    def test_live_start_needs_a_gateway_when_greenlight_is_on(self) -> None:
        env = {
            "ORBITS_CONFIG_DIR": tempfile.mkdtemp(),
            "ORBITS_GS_LIVE": "true",
            "ORBITS_GREENLIGHT": "true",
            "AWS_PROFILE": "p",
            "ORBITS_GS_REGION": "us-east-2",
            "ORBITS_GS_MISSION_PROFILE_ARN": PROFILE,
        }
        with self.assertRaises(awssetup.AwsSetupError) as caught:
            awssetup.require_ready(env, verify=False)
        self.assertIn("Greenlight needs the Gateway URL", str(caught.exception))


class WizardTest(unittest.TestCase):
    def run_setup(self, argv: list[str], answers: list[str] | None = None) -> tuple[int, str, Path]:
        folder = tempfile.mkdtemp()
        out = io.StringIO()
        with (
            mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
            mock.patch("strands_orbits.awssetup.check_profile", return_value=IDENTITY),
            mock.patch("strands_orbits.awssetup.mission_profiles", return_value=[]),
            mock.patch("strands_orbits.awssetup.available_profiles", return_value=["test-profile"]),
            mock.patch("builtins.input", side_effect=answers or []),
            mock.patch("sys.stdout", out),
        ):
            code = cli.main(argv)
        return code, out.getvalue(), Path(folder)

    def test_non_interactive_blocks_and_turns_the_feature_off(self) -> None:
        folder = tempfile.mkdtemp()
        with (
            mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
            mock.patch("strands_orbits.awssetup.check_profile", side_effect=awssetup.AwsSetupError("no AWS profile")),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            code = cli.main(
                [
                    "setup",
                    "--enable",
                    "ground_station",
                    "--yes",
                    "--aws-profile",
                    "ghost",
                    "--mission-profile-arn",
                    PROFILE,
                ]
            )
        self.assertEqual(code, 2)
        self.assertEqual(features.load_enabled(Path(folder) / "features.toml"), {"aws", "basilisk"})

    def test_non_interactive_saves_settings_so_nothing_is_exported(self) -> None:
        code, text, folder = self.run_setup(
            [
                "setup",
                "--enable",
                "ground_station",
                "--yes",
                "--aws-profile",
                "test-profile",
                "--region",
                "us-east-2",
                "--mission-profile-arn",
                PROFILE,
                "--receiver-instance-id",
                INSTANCE,
                "--scheduler-role-arn",
                ROLE,
            ]
        )
        self.assertEqual(code, 0)
        self.assertIn("AWS settings saved", text)
        env: dict[str, str] = {"ORBITS_CONFIG_DIR": str(folder)}
        features.apply_environment(env)
        self.assertEqual(env["AWS_PROFILE"], "test-profile")
        self.assertEqual(env["ORBITS_GS_LIVE"], "true")
        self.assertEqual(env["ORBITS_GS_MISSION_PROFILE_ARN"], PROFILE)
        self.assertEqual(env["ORBITS_GS_RECEIVER_INSTANCE_ID"], INSTANCE)
        self.assertEqual(env["ORBITS_GS_SCHEDULER_ROLE_ARN"], ROLE)
        self.assertEqual(env["AWS_REGION"], "us-east-2")
        with mock.patch.dict("os.environ", env):
            self.assertEqual(cli._settings().mission_profile_arn, PROFILE)

    def test_live_start_is_blocked_without_an_aws_profile(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            env = {"ORBITS_CONFIG_DIR": folder, "ORBITS_GS_LIVE": "true"}
            with mock.patch.dict("os.environ", env, clear=True), self.assertRaises(awssetup.AwsSetupError) as caught:
                cli._settings()
        self.assertIn("no AWS profile is configured", str(caught.exception))
        self.assertIn("strands-orbits setup", str(caught.exception))

    def test_interactive_setup_asks_for_a_profile_and_mission(self) -> None:
        answers = ["", "", "y", "", "", "test-profile", "us-east-2", PROFILE, "", ""]
        code, text, folder = self.run_setup(["setup"], answers)
        self.assertEqual(code, 0)
        self.assertIn("Live Ground Station tasking needs an AWS profile", text)
        self.assertIn("works.", text)
        self.assertIn("AWS settings saved", text)
        saved = awssetup.load_settings(Path(folder) / "aws.toml")
        self.assertEqual(saved.profile, "test-profile")
        self.assertEqual(saved.mission_profile_arn, PROFILE)
        self.assertEqual(saved.approver_profile, "test-profile")
        self.assertEqual(
            features.load_enabled(Path(folder) / "features.toml"),
            {"aws", "basilisk", "ground_station", "managed_demod"},
        )

    def test_a_bad_profile_leaves_live_tasking_off_in_interactive_setup(self) -> None:
        answers = ["", "", "y", "", "", "ghost", "us-east-2"]
        folder = tempfile.mkdtemp()
        with (
            mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
            mock.patch(
                "strands_orbits.awssetup.check_profile",
                side_effect=awssetup.AwsSetupError("AWS profile 'ghost' was not found"),
            ),
            mock.patch("builtins.input", side_effect=answers),
            mock.patch("sys.stdout", io.StringIO()) as out,
        ):
            code = cli.main(["setup"])
        self.assertEqual(code, 0)
        self.assertIn("Live features stay off", out.getvalue())
        self.assertEqual(features.load_enabled(Path(folder) / "features.toml"), {"aws", "basilisk"})
        self.assertFalse((Path(folder) / "aws.toml").exists())

    def test_interactive_greenlight_without_a_gateway_turns_live_tasking_off(self) -> None:
        answers = ["", "", "y", "y", "y", "test-profile", "us-east-2", PROFILE, "", "", "n"]
        code, text, folder = self.run_setup(["setup"], answers)
        self.assertEqual(code, 0)
        self.assertIn("Greenlight needs an AgentCore Gateway", text)
        self.assertIn("live Ground Station tasking stays off too", text)
        self.assertEqual(features.load_enabled(Path(folder) / "features.toml"), {"aws", "basilisk"})

    def test_greenlight_stays_off_until_its_gateway_is_set(self) -> None:
        folder = tempfile.mkdtemp()
        with (
            mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
            mock.patch("strands_orbits.awssetup.check_profile", return_value=IDENTITY),
            mock.patch("sys.stdout", io.StringIO()) as out,
        ):
            code = cli.main(
                [
                    "setup",
                    "--enable",
                    "greenlight",
                    "--yes",
                    "--aws-profile",
                    "p",
                    "--mission-profile-arn",
                    PROFILE,
                ]
            )
        self.assertEqual(code, 2)
        self.assertIn("Greenlight is not ready", out.getvalue())
        self.assertIn("live Ground Station tasking stays off too", out.getvalue())
        self.assertEqual(features.load_enabled(Path(folder) / "features.toml"), {"aws", "basilisk"})

    def test_greenlight_turns_on_only_when_the_gateway_is_verified(self) -> None:
        folder = tempfile.mkdtemp()
        with (
            mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
            mock.patch("strands_orbits.awssetup.check_profile", return_value=IDENTITY),
            mock.patch("strands_orbits.awssetup.verify_greenlight", return_value={"status": "READY"}) as verified,
            mock.patch("sys.stdout", io.StringIO()),
        ):
            code = cli.main(
                [
                    "setup",
                    "--enable",
                    "greenlight",
                    "--yes",
                    "--aws-profile",
                    "p",
                    "--mission-profile-arn",
                    PROFILE,
                    "--gateway-url",
                    "https://abc.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp",
                    "--grants-table",
                    "orbits-grants",
                ]
            )
        self.assertEqual(code, 0)
        verified.assert_called_once()
        self.assertEqual(
            features.load_enabled(Path(folder) / "features.toml"),
            {"aws", "basilisk", "ground_station", "greenlight", "managed_demod"},
        )


if __name__ == "__main__":
    unittest.main()
