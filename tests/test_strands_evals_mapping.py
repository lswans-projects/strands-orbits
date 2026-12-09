"""Run the framework-neutral attack evals through Strands Evals."""

import unittest

from evals.strands_adapter import ATTACK_EVAL_IDS, build_experiment, run_attack_eval


class StrandsEvalsMappingTest(unittest.TestCase):
    def test_all_44_cases_are_mapped(self) -> None:
        self.assertEqual(len(ATTACK_EVAL_IDS), 44)
        self.assertEqual(len(set(ATTACK_EVAL_IDS)), 37)
        self.assertIn("A1", ATTACK_EVAL_IDS)
        self.assertIn("F4", ATTACK_EVAL_IDS)
        self.assertEqual(ATTACK_EVAL_IDS[-7:], tuple(f"S{n}" for n in range(1, 8)))

    def test_all_cases_pass(self) -> None:
        report = build_experiment().run_evaluations(run_attack_eval)
        failures = [case["name"] for case, passed in zip(report.cases, report.test_passes, strict=True) if not passed]
        self.assertEqual(failures, [])
        self.assertTrue(all(report.test_passes))


if __name__ == "__main__":
    unittest.main()
