"""Optional features: the choice file, defaults, dependencies and the setup command."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from strands_orbits import cli, features


class FeatureFileTest(unittest.TestCase):
    def test_no_file_means_the_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(features.load_enabled(Path(folder) / "none.toml"), {"basilisk", "aws", "managed_demod"})

    def test_only_managed_demod_is_a_paid_default(self) -> None:
        self.assertEqual([f.id for f in features.FEATURES if f.default_on and f.paid], ["managed_demod"])

    def test_an_empty_saved_choice_turns_the_defaults_off(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f.toml"
            features.save_enabled(set(), path)
            self.assertEqual(features.load_enabled(path), set())

    def test_round_trip_and_core_is_not_stored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f.toml"
            features.save_enabled({"ground_station", "simulation"}, path)
            self.assertEqual(features.load_enabled(path), {"ground_station"})

    def test_a_broken_or_hostile_file_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f.toml"
            path.write_text("enabled = [\n", encoding="utf-8")
            self.assertEqual(features.load_enabled(path), {"basilisk", "aws", "managed_demod"})
            path.write_text('enabled = ["nope", "greenlight", 5, "geo"]\n', encoding="utf-8")
            self.assertEqual(features.load_enabled(path), {"greenlight"})

    def test_config_dir_override(self) -> None:
        self.assertEqual(features.config_path({"ORBITS_CONFIG_DIR": "/x/y"}), Path("/x/y/features.toml"))
        self.assertEqual(features.config_path({"XDG_CONFIG_HOME": "/c"}), Path("/c/strands-orbits/features.toml"))


class DependencyTest(unittest.TestCase):
    def test_ground_station_pulls_in_aws(self) -> None:
        self.assertEqual(features.resolve({"ground_station"}), {"ground_station", "aws"})

    def test_a_feature_that_is_not_shipped_cannot_be_turned_on(self) -> None:
        planned = features.Feature(id="later", title="Later", summary="", cost="free", available=False)
        with mock.patch.dict(features._BY_ID, {"later": planned}), self.assertRaises(features.FeatureError):
            features.resolve({"later"})

    def test_managed_demod_pulls_in_aws_only(self) -> None:
        self.assertEqual(features.resolve({"managed_demod"}), {"managed_demod", "aws"})

    def test_greenlight_pulls_in_ground_station_and_aws(self) -> None:
        self.assertEqual(features.resolve({"greenlight"}), {"greenlight", "ground_station", "aws"})

    def test_unknown_feature_names_the_choices(self) -> None:
        with self.assertRaises(features.FeatureError) as caught:
            features.get("warp")
        self.assertIn("ground_station", str(caught.exception))

    def test_install_hint_lists_only_missing_extras(self) -> None:
        with mock.patch.object(features, "missing_packages", side_effect=lambda f: f.id == "aws"):
            self.assertEqual(features.install_hint({"aws", "basilisk"}), "pip install 'strands-orbits[aws]'")
        with mock.patch.object(features, "missing_packages", return_value=False):
            self.assertEqual(features.install_hint({"aws"}), "")

    def test_only_paid_features_are_marked_paid(self) -> None:
        paid = {f.id for f in features.FEATURES if f.paid}
        self.assertEqual(paid, {"ground_station", "greenlight", "managed_demod"})


class EnvironmentTest(unittest.TestCase):
    def test_enabled_feature_sets_defaults_but_never_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f.toml"
            features.save_enabled({"ground_station", "aws"}, path)
            env: dict[str, str] = {}
            features.apply_environment(env, path)
            self.assertEqual(env["ORBITS_GS_LIVE"], "true")
            chosen = {"ORBITS_GS_LIVE": "false"}
            features.apply_environment(chosen, path)
            self.assertEqual(chosen["ORBITS_GS_LIVE"], "false")

    def test_defaults_enable_managed_demod_but_not_live_tasking(self) -> None:
        env: dict[str, str] = {}
        with tempfile.TemporaryDirectory() as folder:
            features.apply_environment(env, Path(folder) / "missing.toml")
        self.assertEqual(env, {"ORBITS_ENABLE_BASILISK": "true", "ORBITS_GS_MANAGED_DEMOD": "true"})


class SetupCommandTest(unittest.TestCase):
    def run_cli(self, argv: list[str], answers: list[str] | None = None) -> tuple[int, str]:
        out = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
            mock.patch("builtins.input", side_effect=answers or []),
            mock.patch("sys.stdout", out),
        ):
            code = cli.main(argv)
            saved = (Path(folder) / "features.toml").read_text() if (Path(folder) / "features.toml").exists() else ""
        return code, out.getvalue() + "\n--SAVED--\n" + saved

    def test_default_answers_show_managed_demod(self) -> None:
        code, text = self.run_cli(["setup"], answers=[""] * 10)
        self.assertEqual(code, 0)
        self.assertIn("EC2 managed demodulation", text)
        self.assertIn("Setup finished", text)

    def test_choosing_ground_station_adds_aws_and_warns_about_cost(self) -> None:
        out = io.StringIO()
        profile = "arn:aws:groundstation:us-east-2:111122223333:mission-profile/0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
        with tempfile.TemporaryDirectory() as folder:
            features.save_enabled(set(), Path(folder) / "features.toml")
            with (
                mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
                mock.patch(
                    "strands_orbits.awssetup.check_profile", return_value={"Arn": "arn:aws:iam::111122223333:user/test"}
                ),
                mock.patch("sys.stdout", out),
            ):
                code = cli.main(
                    [
                        "setup",
                        "--enable",
                        "ground_station",
                        "--yes",
                        "--aws-profile",
                        "test-profile",
                        "--mission-profile-arn",
                        profile,
                    ]
                )
            saved = (Path(folder) / "features.toml").read_text()
            self.assertTrue((Path(folder) / "aws.toml").is_file())
        self.assertEqual(code, 0)
        self.assertIn('"aws", "ground_station"', saved)
        self.assertIn("Also turning on aws", out.getvalue())
        self.assertIn("can cost money", out.getvalue())
        self.assertIn("AWS settings saved", out.getvalue())

    def test_turning_off_a_needed_feature_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            features.save_enabled({"ground_station", "aws"}, Path(folder) / "features.toml")
            out = io.StringIO()
            err = io.StringIO()
            with (
                mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}),
                mock.patch("sys.stdout", out),
                mock.patch("sys.stderr", err),
            ):
                code = cli.main(["setup", "--disable", "aws"])
        self.assertEqual(code, 2)
        self.assertIn("needed by ground_station", err.getvalue())

    def test_features_lists_every_feature_with_cost(self) -> None:
        code, text = self.run_cli(["features"])
        self.assertEqual(code, 0)
        for feature in features.FEATURES:
            self.assertIn(feature.id, text)


class FirstRunTest(unittest.TestCase):
    """The wizard appears once, in a real terminal, and never in scripts."""

    def run_main(
        self, argv: list[str], *, tty: bool, saved: bool = False, answers: list[str] | None = None, **env: str
    ):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            if saved:
                features.save_enabled(set(), Path(folder) / "features.toml")
            stdin, stdout = mock.MagicMock(), mock.MagicMock()
            stdin.isatty.return_value = tty
            stdout.isatty.return_value = tty
            stdout.write.side_effect = out.write
            with (
                mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder, **env}),
                mock.patch("sys.stdin", stdin),
                mock.patch("sys.stdout", stdout),
                mock.patch("builtins.input", side_effect=answers or [""] * 10) as ask,
            ):
                if "ORBITS_NO_PROMPT" not in env:
                    os.environ.pop("ORBITS_NO_PROMPT", None)  # the suite switches the prompt off; these tests want it
                code = cli.main(argv)
            wrote = (Path(folder) / "features.toml").exists()
        return code, out.getvalue(), ask.call_count, wrote

    def test_a_first_command_in_a_terminal_runs_the_wizard_and_saves(self) -> None:
        code, text, asked, wrote = self.run_main(["features"], tty=True)
        self.assertEqual(code, 0)
        self.assertIn("Welcome to Strands Orbits", text)
        self.assertGreater(asked, 0)
        self.assertTrue(wrote)

    def test_it_does_not_ask_twice(self) -> None:
        _c, text, asked, _w = self.run_main(["features"], tty=True, saved=True)
        self.assertEqual(asked, 0)
        self.assertNotIn("Welcome", text)

    def test_scripts_and_pipes_are_never_asked(self) -> None:
        _c, text, asked, wrote = self.run_main(["features"], tty=False)
        self.assertEqual(asked, 0)
        self.assertFalse(wrote)
        self.assertNotIn("Welcome", text)

    def test_the_prompt_can_be_switched_off(self) -> None:
        _c, _t, asked, _w = self.run_main(["features"], tty=True, ORBITS_NO_PROMPT="1")
        self.assertEqual(asked, 0)

    def test_json_output_is_never_mixed_with_the_wizard(self) -> None:
        _c, text, asked, _w = self.run_main(["features", "--json"], tty=True)
        self.assertEqual(asked, 0)
        self.assertNotIn("Welcome", text)

    def test_ctrl_d_skips_the_wizard_without_saving_and_the_command_still_runs(self) -> None:
        code, text, _a, wrote = self.run_main(["features"], tty=True, answers=[EOFError()])
        self.assertEqual(code, 0)
        self.assertIn("Setup skipped", text)
        self.assertFalse(wrote)

    def test_a_bare_command_runs_the_wizard_then_the_session_in_a_terminal_and_shows_help_otherwise(self) -> None:
        with mock.patch.object(cli, "_cmd_chat", return_value=0) as chat:
            _c, _text, asked, _w = self.run_main([], tty=True)
            self.assertGreater(asked, 0)
            chat.assert_called_once()
        with mock.patch.object(cli, "_cmd_chat", return_value=0) as chat:
            _c, text, asked, _w = self.run_main([], tty=False)
            self.assertEqual(asked, 0)
            chat.assert_not_called()
            self.assertIn("usage:", text)


if __name__ == "__main__":
    unittest.main()
