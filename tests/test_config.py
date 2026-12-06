"""Configuration checks for open integration choices."""

from __future__ import annotations

import unittest

from strands_orbits import ConfigError, OrbitsConfig


class ConfigTest(unittest.TestCase):
    def test_ground_station_mode_defaults_to_sim(self) -> None:
        self.assertEqual(OrbitsConfig.from_env({}).ground_station_mode, "sim")

    def test_non_simulated_ground_station_mode_fails_closed(self) -> None:
        with self.assertRaises(ConfigError):
            OrbitsConfig.from_env({"ORBITS_GROUND_STATION_MODE": "live"})

    def test_itar_model_endpoint_fails_closed(self) -> None:
        with self.assertRaises(ConfigError):
            OrbitsConfig.from_env({"ORBITS_ITAR_MODEL_ENDPOINT": "https://example.com"})


if __name__ == "__main__":
    unittest.main()
