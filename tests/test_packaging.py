"""A fresh `pip install strands-orbits` must be able to import what the package imports."""

from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DependencyTest(unittest.TestCase):
    def test_every_top_level_import_is_declared(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        declared = {re.split(r"[<>=\[ ]", d, maxsplit=1)[0].lower().replace("_", "-") for d in project["dependencies"]}
        # import name -> distribution that provides it
        provided_by = {"strands": "strands-agents", "sgp4": "sgp4", "skyfield": "skyfield"}
        used: set[str] = set()
        for path in (ROOT / "src" / "strands_orbits").rglob("*.py"):
            for line in path.read_text().splitlines():
                match = re.match(r"^(?:from|import) (strands|sgp4|skyfield)\b", line)
                if match:  # top-level (not indented) imports run on every install
                    used.add(match.group(1))
        missing = {provided_by[name] for name in used} - declared
        self.assertEqual(missing, set(), "imported at module level but not in [project].dependencies")


if __name__ == "__main__":
    unittest.main()
