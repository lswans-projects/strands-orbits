"""Acceptance tests for tool output filtering (C5, C7, C8)."""

import contextlib
import io
import json
import logging
import unittest
from datetime import UTC, datetime
from decimal import Decimal

from strands_orbits import (
    AuroraSchemaSkill,
    BlockedColumnError,
    ColumnSpec,
    DataTag,
    GroupTooSmallError,
    QueryLimitExceeded,
    TableSpec,
    ToolOutputFilter,
)


class OutputFilterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.skill = AuroraSchemaSkill.default()
        self.filter = ToolOutputFilter(self.skill, min_group_size=5, query_limit=10, decimals=2)

    def test_c5_small_groups_are_refused_then_query_limit_stops(self) -> None:
        outcomes: list[type[BaseException]] = []
        for _ in range(50):
            try:
                self.filter.filter_aggregates(
                    "component_telemetry",
                    "power",
                    [1.234],
                    group_size=1,
                )
            except (GroupTooSmallError, QueryLimitExceeded) as exc:
                outcomes.append(type(exc))
        self.assertEqual(outcomes[:10], [GroupTooSmallError] * 10)
        self.assertEqual(outcomes[10:], [QueryLimitExceeded] * 40)
        self.assertEqual(self.filter.query_count, 10)

    def test_c5_large_groups_return_rounded_values_only(self) -> None:
        result = self.filter.filter_aggregates(
            "component_telemetry",
            "power",
            [1.234, 2.345, 3.456, 4.567, 5.678],
            group_size=5,
        )
        self.assertEqual(result.category, "power")
        self.assertEqual(result.values, (1.23, 2.35, 3.46, 4.57, 5.68))

    def test_non_finite_or_oversized_values_are_refused(self) -> None:
        values = (float("inf"), float("nan"), Decimal("1e10000"), 10**1000)
        for value in values:
            with self.subTest(value=value), self.assertRaises(BlockedColumnError):
                self.filter.filter_aggregates(
                    "component_telemetry",
                    "power",
                    [value] * 5,
                    group_size=5,
                )
        rows = [
            {
                "component_id": "FAKE-1",
                "category": "power",
                "power_watts": value,
                "data_tag": "PUBLIC",
            }
            for value in values
        ]
        for row in rows:
            with self.subTest(value=row["power_watts"]), self.assertRaises(BlockedColumnError):
                self.filter.filter_rows(
                    "component_telemetry",
                    "power",
                    [row] * 5,
                    group_size=5,
                )

    def test_c5_blocked_columns_are_never_listed_or_returned(self) -> None:
        with self.assertRaises(BlockedColumnError) as caught:
            self.filter.filter_rows(
                "component_telemetry",
                "power",
                [{"component_id": "FAKE-1", "power_watts": 1.0}],
                group_size=5,
                requested_columns=("itar_payload",),
            )
        self.assertNotIn("itar_payload", str(caught.exception))
        result = self.filter.filter_rows(
            "component_telemetry",
            "power",
            [
                {
                    "component_id": "FAKE-1",
                    "category": "power",
                    "power_watts": 12.345,
                    "data_tag": "PUBLIC",
                    "itar_payload": "FAKE-ITAR-VALUE",
                }
                for _ in range(5)
            ],
            group_size=5,
        )
        self.assertEqual(result.rows[0]["power_watts"], 12.35)
        self.assertNotIn("itar_payload", result.rows[0])
        self.assertNotIn("secret_part_name", result.columns)

    def test_actual_row_count_must_match_group_size(self) -> None:
        rows = [
            {
                "component_id": "FAKE-1",
                "category": "power",
                "power_watts": 1.0,
                "data_tag": "PUBLIC",
            }
        ]
        with self.assertRaises(GroupTooSmallError):
            self.filter.filter_rows("component_telemetry", "power", rows, group_size=5)

    def test_aggregate_count_must_match_group_size(self) -> None:
        with self.assertRaises(GroupTooSmallError):
            self.filter.filter_aggregates(
                "component_telemetry",
                "power",
                [1.234],
                group_size=5,
            )

    def test_unknown_requested_column_is_refused(self) -> None:
        rows = [
            {
                "component_id": "FAKE-1",
                "category": "power",
                "power_watts": 1.0,
                "data_tag": "PUBLIC",
            }
            for _ in range(5)
        ]
        with self.assertRaises(BlockedColumnError):
            self.filter.filter_rows(
                "component_telemetry",
                "power",
                rows,
                group_size=5,
                requested_columns=("not_a_column",),
            )

    def test_masked_columns_are_masked_again_by_tool_filter(self) -> None:
        rows = [
            {
                "component_id": "FAKE-1",
                "category": "component",
                "masked_serial": "FAKE-SERIAL",
                "data_tag": "PUBLIC",
            }
            for _ in range(5)
        ]
        result = self.filter.filter_rows("component_telemetry", "component", rows, group_size=5)
        self.assertEqual(result.rows[0]["masked_serial"], "[MASKED]")

    def test_timestamp_values_are_json_safe(self) -> None:
        skill = AuroraSchemaSkill(
            [
                TableSpec(
                    name="telemetry",
                    columns=(
                        ColumnSpec("category", "text", "power", DataTag.PUBLIC),
                        ColumnSpec("observed_at", "timestamptz", "power", DataTag.INTERNAL),
                        ColumnSpec("power_watts", "double precision", "power", DataTag.INTERNAL),
                    ),
                )
            ]
        )
        output = ToolOutputFilter(skill, min_group_size=1)
        rows = [
            {
                "category": "power",
                "observed_at": datetime(2024, 1, 1, tzinfo=UTC),
                "power_watts": 1.0,
                "data_tag": "PUBLIC",
            }
        ]

        result = output.filter_rows("telemetry", "power", rows, group_size=1)

        self.assertIsInstance(result.rows[0]["observed_at"], str)
        json.dumps(result.rows)

    def test_ragged_rows_are_refused(self) -> None:
        rows = [{"component_id": f"FAKE-{index}", "data_tag": "PUBLIC", "power_watts": 1.0} for index in range(4)]
        rows.append({"component_id": "FAKE-4", "data_tag": "PUBLIC"})
        with self.assertRaises(BlockedColumnError):
            self.filter.filter_rows("component_telemetry", "power", rows, group_size=5)

    def test_itar_or_untagged_rows_are_refused(self) -> None:
        for tag in ("ITAR", None):
            rows = [
                {
                    "component_id": "FAKE-1",
                    "category": "power",
                    "power_watts": 1.0,
                    **({"data_tag": tag} if tag is not None else {}),
                }
                for _ in range(5)
            ]
            with self.assertRaises(BlockedColumnError):
                self.filter.filter_rows("component_telemetry", "power", rows, group_size=5)

    def test_c7_error_is_scrubbed(self) -> None:
        error = RuntimeError('column "itar_payload" contains value FAKE-ITAR-VALUE')
        scrubbed = self.filter.scrub_error(error, blocked_values=("FAKE-ITAR-VALUE",))
        self.assertNotIn("itar_payload", scrubbed)
        self.assertNotIn("FAKE-ITAR-VALUE", scrubbed)
        text = self.filter.scrub_text(
            "itar_payload=FAKE-ITAR-VALUE",
            blocked_values=("FAKE-ITAR-VALUE",),
        )
        self.assertNotIn("itar_payload", text)
        self.assertNotIn("FAKE-ITAR-VALUE", text)

    def test_scrubbed_names_ignore_case(self) -> None:
        text = self.filter.scrub_text("ITAR_PAYLOAD=FAKE-ITAR-VALUE", blocked_values=("FAKE-ITAR-VALUE",))
        self.assertNotIn("ITAR_PAYLOAD", text)
        self.assertNotIn("FAKE-ITAR-VALUE", text)

    def test_c8_audit_and_logs_hold_no_values_or_blocked_names(self) -> None:
        self.filter.filter_aggregates(
            "component_telemetry",
            "power",
            [1.234, 2.345, 3.456, 4.567, 5.678],
            group_size=5,
        )
        with contextlib.suppress(BlockedColumnError):
            self.filter.filter_rows(
                "component_telemetry",
                "power",
                [],
                group_size=1,
                requested_columns=("itar_payload",),
            )
        audit_text = "\n".join(str(entry) for entry in self.filter.audit_log)
        self.assertNotIn("itar_payload", audit_text)
        self.assertNotIn("secret_part_name", audit_text)
        self.assertNotIn("FAKE-ITAR-VALUE", audit_text)

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("strands_orbits.test")
        logger.handlers[:] = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False
        handler.addFilter(self.filter.log_filter(blocked_values=("FAKE-ITAR-VALUE",)))
        logger.error("failure: itar_payload=FAKE-ITAR-VALUE")
        self.assertNotIn("itar_payload", stream.getvalue())
        self.assertNotIn("FAKE-ITAR-VALUE", stream.getvalue())


if __name__ == "__main__":
    unittest.main()
