import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DECISIONS = ROOT / "DECISIONS.md"
TASK_REQUIREMENTS = ROOT / "docs" / "task-requirements.md"


class DecisionD51Test(unittest.TestCase):
    def test_d51_records_task_is_not_satellite(self) -> None:
        decisions = DECISIONS.read_text(encoding="utf-8")
        requirements = TASK_REQUIREMENTS.read_text(encoding="utf-8")
        self.assertIn("D51. `Task` is not a `Satellite` subclass.", decisions)
        self.assertIn(
            "`Satellite` is one digital twin; `Task` is one repeatable command description.",
            decisions,
        )
        self.assertIn("`Task` does not subclass `Satellite`. OD-050 is closed", requirements)


if __name__ == "__main__":
    unittest.main()
