"""Optional features: the choice file, defaults, dependencies and the setup command."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from strands_orbits import cli, features


class FeatureFileTest(unittest.TestCase):
    def test_no_file_means_the_free_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(features.load_enabled(Path(folder) / "none.toml"), {"basilisk", "aws"})

    def test_defaults_are_never_paid(self) -> None:
        self.assertFalse([f.id for f in features.FEATURES if f.default_on and f.paid])

    def test_an_empty_saved_choice_turns_the_defaults_off(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f.toml"
            features.save_enabled(set(), path)
            self.assertEqual(features.load_enabled(path), set())

    def test_round_trip_and_core_is_not_stored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f.toml"
            features.save_enabled({"geo", "simulation"}, path)
            self.assertEqual(features.load_enabled(path), {"geo"})

    def test_a_broken_or_hostile_file_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "f.toml"
            path.write_text("enabled = [\n", encoding="utf-8")
            self.assertEqual(features.load_enabled(path), {"basilisk", "aws"})
            path.write_text('enabled = ["nope", "greenlight", 5, "geo"]\n', encoding="utf-8")
            self.assertEqual(features.load_enabled(path), {"geo", "greenlight"})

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

    def test_greenlight_pulls_in_ground_station_and_aws(self) -> None:
        self.assertEqual(features.resolve({"greenlight"}), {"greenlight", "ground_station", "aws"})

    def test_unknown_feature_names_the_choices(self) -> None:
        with self.assertRaises(features.FeatureError) as caught:
            features.get("warp")
        self.assertIn("ground_station", str(caught.exception))

    def test_install_hint_lists_only_missing_extras(self) -> None:
        with mock.patch.object(features, "missing_packages", side_effect=lambda f: f.id == "geo"):
            self.assertEqual(features.install_hint({"geo", "aws"}), "pip install 'strands-orbits[geo]'")
        with mock.patch.object(features, "missing_packages", return_value=False):
            self.assertEqual(features.install_hint({"geo"}), "")

    def test_only_paid_features_are_marked_paid(self) -> None:
        paid = {f.id for f in features.FEATURES if f.paid}
        self.assertEqual(paid, {"ground_station", "greenlight"})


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

    def test_defaults_enable_basilisk_but_never_live_tasking(self) -> None:
        env: dict[str, str] = {}
        with tempfile.TemporaryDirectory() as folder:
            features.apply_environment(env, Path(folder) / "missing.toml")
        self.assertEqual(env, {"ORBITS_ENABLE_BASILISK": "true"})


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

    def test_default_answers_keep_the_free_defaults_and_no_paid_feature(self) -> None:
        code, text = self.run_cli(["setup"], answers=[""] * 10)
        self.assertEqual(code, 0)
        self.assertIn('enabled = ["aws", "basilisk"]', text)
        self.assertIn("No cloud resource was created.", text)

    def test_choosing_ground_station_adds_aws_and_warns_about_cost(self) -> None:
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            features.save_enabled(set(), Path(folder) / "features.toml")
            with mock.patch.dict("os.environ", {"ORBITS_CONFIG_DIR": folder}), mock.patch("sys.stdout", out):
                code = cli.main(["setup", "--enable", "ground_station", "--yes"])
            saved = (Path(folder) / "features.toml").read_text()
        self.assertEqual(code, 0)
        self.assertIn('"aws", "ground_station"', saved)
        self.assertIn("Also turning on aws", out.getvalue())
        self.assertIn("can cost money", out.getvalue())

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


if __name__ == "__main__":
    unittest.main()
