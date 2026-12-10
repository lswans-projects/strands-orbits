import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DECISIONS = ROOT / "DECISIONS.md"
OPEN_DECISIONS = ROOT / "OPEN-DECISIONS.md"
TASK_REQUIREMENTS = ROOT / "docs" / "task-requirements.md"
IST_ADAPTER = ROOT / "docs" / "ist-adapter-requirements.md"
GOVCLOUD = ROOT / "docs" / "govcloud-verification.md"


def _rows(path: Path, prefixes: list[str]) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.startswith(tuple(prefixes))]


class OwnerRulingsTest(unittest.TestCase):
    def test_decisions_record_d52_to_d64(self) -> None:
        text = DECISIONS.read_text(encoding="utf-8")
        for n in range(52, 65):
            self.assertIn(f"- D{n}. ", text)

    def test_task_requirement_decisions_are_closed(self) -> None:
        rows = _rows(TASK_REQUIREMENTS, [f"| OD-{n:03d} " for n in range(50, 56)])
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertTrue(row.endswith("| closed |"), row)

    def test_ist_adapter_decisions_are_closed(self) -> None:
        rows = _rows(IST_ADAPTER, [f"| OD-IST-{n} " for n in range(1, 7)])
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertTrue(row.endswith("| closed | 2026-12-10 |"), row)

    def test_tracker_points_to_closed_decisions(self) -> None:
        text = OPEN_DECISIONS.read_text(encoding="utf-8")
        for needle in ("D51 to D56", "D57 to D62", "Last reviewed: 2026-12-10."):
            self.assertIn(needle, text)
        rows = _rows(OPEN_DECISIONS, ["| OD-021 ", "| OD-027 ", "| OD-031 "])
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertIn("| open |", row)

    def test_govcloud_doc_records_region_and_ground_station_rulings(self) -> None:
        text = GOVCLOUD.read_text(encoding="utf-8")
        for needle in ("D63", "D64", "us-gov-west-1", "commercial-only"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
