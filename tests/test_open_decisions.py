import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPEN_DECISIONS = ROOT / "OPEN-DECISIONS.md"
TASK_REQUIREMENTS = ROOT / "docs" / "task-requirements.md"
ROW_ID = re.compile(r"^\|\s*(OD-\d{3})\s*\|", re.MULTILINE)


def _row_ids(path: Path) -> list[str]:
    return ROW_ID.findall(path.read_text(encoding="utf-8"))


class OpenDecisionIdsTest(unittest.TestCase):
    def test_ids_are_unique_across_both_files(self) -> None:
        ids = _row_ids(OPEN_DECISIONS) + _row_ids(TASK_REQUIREMENTS)
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        self.assertEqual(duplicates, [])

    def test_task_requirements_uses_renumbered_ids(self) -> None:
        self.assertEqual(_row_ids(TASK_REQUIREMENTS), [f"OD-{n:03d}" for n in range(50, 56)])


class TaskRequirementsDocTest(unittest.TestCase):
    def test_results_include_queued(self) -> None:
        self.assertIn("- `queued`:", TASK_REQUIREMENTS.read_text(encoding="utf-8"))

    def test_no_second_send_path(self) -> None:
        text = TASK_REQUIREMENTS.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"taskingapi\.submit", text, re.IGNORECASE)), 1)
        self.assertIn("must not add a second send step such as `TaskingAPI.submit`", text)
        self.assertIn("adapter over `SimulatedCommandService`", text)


if __name__ == "__main__":
    unittest.main()
