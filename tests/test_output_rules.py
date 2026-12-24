"""The default agents must answer with actions, not narration."""

from __future__ import annotations

import unittest

from strands_orbits.chat import SYSTEM_PROMPT
from strands_orbits.output_rules import OUTPUT_RULES, with_output_rules
from strands_orbits.tui.session import SIM_PROMPT


class OutputRulesTest(unittest.TestCase):
    def test_live_prompt_carries_the_contract(self) -> None:
        self.assertIn(OUTPUT_RULES, SYSTEM_PROMPT)
        self.assertIn("tool: <tool name> <action>", SYSTEM_PROMPT)
        self.assertIn("approve: <action>?", SYSTEM_PROMPT)

    def test_simulation_prompt_carries_the_contract(self) -> None:
        self.assertIn(OUTPUT_RULES, SIM_PROMPT)

    def test_contract_is_appended_once(self) -> None:
        once = with_output_rules("Do the task.")
        self.assertEqual(once.count(OUTPUT_RULES), 1)
        self.assertTrue(once.startswith("Do the task."))


if __name__ == "__main__":
    unittest.main()
