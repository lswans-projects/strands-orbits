import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASK_REQUIREMENTS = ROOT / "docs" / "task-requirements.md"
IST_ADAPTER_REQUIREMENTS = ROOT / "docs" / "ist-adapter-requirements.md"


class TaskIdentityDocsTest(unittest.TestCase):
    def test_task_digest_excludes_runtime_identity(self) -> None:
        text = TASK_REQUIREMENTS.read_text(encoding="utf-8")
        self.assertIn("The digest covers task kind, typed parameters, and task-declared expiry.", text)
        self.assertIn("It excludes runtime `command_id`, `issued_at`, `requested_by`, and approval fields.", text)

    def test_adapter_first_run_command_id_is_single_use(self) -> None:
        text = IST_ADAPTER_REQUIREMENTS.read_text(encoding="utf-8")
        self.assertIn("The adapter shall give each row a stable `task_digest` and a first-run `command_id`.", text)
        self.assertIn("The first-run `command_id` is single use.", text)


if __name__ == "__main__":
    unittest.main()
