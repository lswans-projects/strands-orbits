import json
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "ist_capella_activity_rows.json"
REQUIRED_KEYS = {
    "spacecraft_id",
    "simulation_id",
    "activity_type",
    "activity_start",
    "activity_end",
    "target_id",
    "data_volume_gb",
    "power_delta_wh",
    "battery_after_wh",
    "storage_after_gb",
}


def _load() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _walk(value):
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


class IstCapellaFixtureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.data = _load()
        self.rows = self.data["rows"]

    def test_capella_fixture_provenance(self) -> None:
        source = self.data["source"]
        self.assertTrue(source["scenario"].endswith("scenarios/capella.json"))
        self.assertIn("Fake", source["note"])

    def test_activity_shape(self) -> None:
        self.assertEqual(set(self.data), {"source", "rows"})
        self.assertEqual(len(self.rows), 3)
        self.assertEqual([r["activity_type"] for r in self.rows], ["COLLECTION", "DOWNLINK", "CHARGING"])
        for row in self.rows:
            self.assertLessEqual(REQUIRED_KEYS, set(row))

    def test_rows_are_plain_dicts(self) -> None:
        for value in _walk(self.data):
            self.assertIsInstance(value, dict | list | str | int | float | type(None))
            self.assertNotIsInstance(value, Decimal | set | bytes)

    def test_times_are_timezone_aware(self) -> None:
        for row in self.rows:
            for key in ("activity_start", "activity_end"):
                self.assertIsNotNone(datetime.fromisoformat(row[key]).utcoffset())

    def test_collection_and_downlink_linkage(self) -> None:
        collection, downlink, charging = self.rows
        self.assertEqual(collection["collection_id"], "col-fake-001")
        self.assertEqual(downlink["linked_collection_ids"], ["col-fake-001"])
        self.assertIsNone(charging.get("collection_id"))

    def test_capella_names_are_used(self) -> None:
        collection, downlink, _ = self.rows
        self.assertEqual(collection["target_id"], "Target_00")
        self.assertEqual(downlink["target_id"], "AWS_Alaska_1")


if __name__ == "__main__":
    unittest.main()
