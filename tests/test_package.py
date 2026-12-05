import unittest

import strands_orbits


class PackageTest(unittest.TestCase):
    def test_version_is_set(self) -> None:
        self.assertRegex(strands_orbits.__version__, r"^\d+\.\d+\.\d+")

    def test_package_is_simulation_only(self) -> None:
        self.assertIs(strands_orbits.SIMULATION_ONLY, True)
        self.assertEqual(strands_orbits.REAL_COMMAND_PATHS, ())


if __name__ == "__main__":
    unittest.main()
