import ast
import copy
import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from strands_orbits.ist_adapter import (
    IstRowAdapter,
    IstRowError,
    PlanMetadata,
    ValidatedRow,
)
from strands_orbits.tasking.task import Task

FIXTURE = Path(__file__).parent / "fixtures" / "ist_capella_activity_rows.json"
ADAPTER_SOURCE = Path(__file__).parent.parent / "src" / "strands_orbits" / "ist_adapter.py"
NOW = datetime(2026, 1, 18, 0, 0, tzinfo=UTC)
REQUIRED_FIELDS = (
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
)


class DummyTask(Task):
    kind = "dummy"


def _factory(validated: ValidatedRow, plan: PlanMetadata) -> Task:
    return DummyTask(expires_at=validated.activity_end)


def _rows() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["rows"]
    return rows


def _plan(**overrides: object) -> PlanMetadata:
    values: dict[str, object] = {
        "simulation_id": "sim-capella-fake",
        "data_tag": "UNCLASSIFIED-SIM",
        "tle_epoch": NOW - timedelta(hours=1),
        "spacecraft_to_satellite": {"CAPELLA-1": "sat-1"},
    }
    values.update(overrides)
    return PlanMetadata(**values)  # type: ignore[arg-type]


class IstAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.collection, self.downlink, self.charging = _rows()
        self.adapter = IstRowAdapter(task_factory=_factory)

    def assertRejected(self, row: dict[str, object], plan: PlanMetadata, code: str) -> None:
        with self.assertRaises(IstRowError) as caught:
            self.adapter.to_task(row, plan, now=NOW)
        self.assertEqual(caught.exception.code, code)
        report = self.adapter.adapt_plan([row], plan, now=NOW)
        self.assertEqual(report.tasks, ())
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(report.rows[0].result, "rejected")
        self.assertEqual(report.rows[0].code, code)
        self.assertEqual(report.rows[0].command_id, "")
        self.assertEqual(report.rows[0].task_kind, "")

    def test_missing_field_rejected(self) -> None:
        for name in REQUIRED_FIELDS:
            with self.subTest(field=name):
                row = copy.deepcopy(self.collection)
                del row[name]
                self.assertRejected(row, _plan(), "missing_field")

    def test_naive_time_rejected(self) -> None:
        row = dict(self.collection, activity_start="2026-01-18T00:05:00")
        self.assertRejected(row, _plan(), "naive_time")

    def test_plan_metadata_fails_closed(self) -> None:
        self.assertRejected(self.collection, _plan(data_tag=""), "untagged_plan")
        with self.assertRaises(ValueError):
            _plan(spacecraft_to_satellite={"CAPELLA-1": "sat-1", "CAPELLA-2": "sat-1"})
        with self.assertRaises(ValueError):
            _plan(tle_epoch=datetime(2026, 1, 17, 23, 0))

    def test_stale_tle_plan_refused(self) -> None:
        self.assertRejected(self.collection, _plan(tle_epoch=NOW - timedelta(hours=25)), "stale_tle")

    def test_expired_collection_rejected(self) -> None:
        end = datetime.fromisoformat(str(self.collection["activity_end"]))
        for now in (end, end + timedelta(seconds=1)):
            with self.subTest(now=now):
                plan = _plan(tle_epoch=now)
                with self.assertRaises(IstRowError) as caught:
                    self.adapter.to_task(self.collection, plan, now=now)
                self.assertEqual(caught.exception.code, "expired")
                report = self.adapter.adapt_plan([self.collection], plan, now=now)
                self.assertEqual(report.tasks, ())
                self.assertEqual((report.rows[0].result, report.rows[0].code), ("rejected", "expired"))

    def test_charging_row_skipped(self) -> None:
        self.assertIsNone(self.adapter.to_task(self.charging, _plan(), now=NOW))
        report = self.adapter.adapt_plan([self.charging], _plan(), now=NOW)
        self.assertEqual(report.tasks, ())
        row = report.rows[0]
        self.assertEqual((row.result, row.code, row.task_kind), ("skipped", "skipped_not_a_command", ""))
        self.assertEqual(row.ist_key, ("CAPELLA-1", "2026-01-18T00:20:00+00:00"))

    def test_valid_row_uses_configured_factory(self) -> None:
        report = self.adapter.adapt_plan([self.collection, self.downlink, self.charging], _plan(), now=NOW)
        self.assertEqual([row.result for row in report.rows], ["built", "built", "skipped"])
        self.assertEqual(len(report.tasks), 2)
        task = report.tasks[0]
        self.assertIsInstance(task, DummyTask)
        self.assertEqual(task.expires_at, datetime(2026, 1, 18, 0, 5, 30, tzinfo=UTC))
        built = report.rows[0]
        self.assertEqual(built.command_id, task.command_id)
        self.assertEqual(built.task_digest, task.digest())
        self.assertEqual(built.task_kind, "dummy")
        self.assertEqual(built.code, "ok")
        self.assertEqual(built.ist_key, ("CAPELLA-1", "2026-01-18T00:05:00+00:00"))
        unconfigured = IstRowAdapter()
        with self.assertRaises(IstRowError) as caught:
            unconfigured.to_task(self.collection, _plan(), now=NOW)
        self.assertEqual(caught.exception.code, "mapping_not_configured")

    def test_report_contains_metadata_only(self) -> None:
        report = self.adapter.adapt_plan([self.collection, self.charging], _plan(), now=NOW).as_dict()
        self.assertEqual(set(report), {"simulation_id", "rows"})
        rows = report["rows"]
        self.assertIsInstance(rows, list)
        for row in rows:
            self.assertEqual(set(row), {"command_id", "task_digest", "ist_key", "task_kind", "result", "code"})
        text = json.dumps(report)
        for secret in ("Target", "spotlight", "col-fake-001", "797.5", "1.25", "-2.5"):
            self.assertNotIn(secret, text)

    def test_adapter_imports_no_boto3_or_network_clients(self) -> None:
        banned = {"boto3", "botocore", "socket", "requests", "subprocess"}
        tree = ast.parse(ADAPTER_SOURCE.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertEqual(imported & banned, set())


if __name__ == "__main__":
    unittest.main()
