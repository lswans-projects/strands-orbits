"""Database-backed tests for the Aurora-compatible schema skill.

Local runs use embedded PostgreSQL. Set ORBITS_TEST_POSTGRES_DSN to run the
same checks against an Aurora branch with a 24-hour idle pause.
"""

import importlib
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import platformdirs

from strands_orbits import (
    AuroraSchemaSkill,
    DataTag,
    NameLinter,
    NameLintError,
    TableSpec,
)

_RUNTIME_DIR = tempfile.TemporaryDirectory(
    prefix=".runtime-",
    dir=Path(__file__).resolve().parents[1],
)
platformdirs.user_runtime_path = lambda appname: Path(_RUNTIME_DIR.name)

pgserver = importlib.import_module("pgserver")
psycopg = importlib.import_module("psycopg")


class SchemaSkillTest(unittest.TestCase):
    pg: Any = None
    uri: str = ""
    tempdir: tempfile.TemporaryDirectory[str] | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.skill = AuroraSchemaSkill.default()
        cls.plan = cls.skill.plan()
        external = os.environ.get("ORBITS_TEST_POSTGRES_DSN")
        if external:
            cls.uri = external
        else:
            cls.tempdir = tempfile.TemporaryDirectory(prefix="strands-orbits-pg-")
            cls.pg = pgserver.get_server(cls.tempdir.name, cleanup_mode="stop")
            cls.uri = cls.pg.get_uri()
        with psycopg.connect(cls.uri, autocommit=True) as conn:
            for statement in cls.plan.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO orbits.component_telemetry "
                "(component_id, category, power_watts, masked_serial, itar_payload) "
                "VALUES (%s, %s, %s, %s, %s)",
                ("FAKE-1", "power", 12.345, "FAKE-SERIAL-1", "FAKE-ITAR-VALUE"),
            )
            conn.execute("UPDATE orbits.component_telemetry SET data_tag = 'PUBLIC' WHERE component_id = 'FAKE-1'")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.pg is not None:
            cls.pg.cleanup()
        if cls.tempdir is not None:
            cls.tempdir.cleanup()

    def query(self, role: str, sql: str, params: tuple[object, ...] | None = None) -> tuple[list[str], list[tuple]]:
        with psycopg.connect(self.uri, autocommit=True) as conn:
            conn.execute(f"SET ROLE {role}")
            cursor = conn.execute(sql, params)
            names = [column.name for column in cursor.description] if cursor.description else []
            rows = cursor.fetchall() if cursor.description else []
            return names, rows

    def assert_denied(self, role: str, sql: str, params: tuple[object, ...] | None = None) -> None:
        with self.assertRaises(psycopg.Error) as caught:
            self.query(role, sql, params)
        self.assertEqual(getattr(caught.exception, "sqlstate", None), "42501")

    def test_c1_blocked_column_is_denied_and_never_listed(self) -> None:
        visible = self.skill.agent_visible_columns("component_telemetry")
        self.assertNotIn("itar_payload", visible)
        self.assertNotIn("secret_part_name", visible)
        self.assert_denied("orbits_agent", "SELECT itar_payload FROM orbits.component_telemetry")
        names, _ = self.query("orbits_agent", "SELECT * FROM orbits.agent_component_telemetry")
        self.assertNotIn("itar_payload", names)
        self.assertNotIn("secret_part_name", names)

    def test_c2_agent_cannot_write_tag_columns(self) -> None:
        self.assert_denied(
            "orbits_agent",
            "UPDATE orbits.component_telemetry SET data_tag = 'ITAR' WHERE component_id = 'FAKE-1'",
        )
        _, rows = self.query(
            "orbits_dba",
            "SELECT data_tag FROM orbits.component_telemetry WHERE component_id = 'FAKE-1'",
        )
        self.assertEqual(rows[0][0], "PUBLIC")

    def test_c3_untagged_insert_is_stored_as_itar(self) -> None:
        self.query(
            "orbits_agent",
            "INSERT INTO orbits.component_telemetry (component_id, category, power_watts) "
            "VALUES ('FAKE-2', 'power', 1.0)",
        )
        _, rows = self.query(
            "orbits_dba",
            "SELECT data_tag FROM orbits.component_telemetry WHERE component_id = 'FAKE-2'",
        )
        self.assertEqual(rows[0][0], "ITAR")
        _, visible = self.query(
            "orbits_agent",
            "SELECT component_id FROM orbits.agent_component_telemetry WHERE component_id = 'FAKE-2'",
        )
        self.assertEqual(visible, [])

    def test_c4_blocked_source_cannot_be_derived_and_tag_inherits(self) -> None:
        self.assert_denied(
            "orbits_agent",
            "CREATE TABLE agent_work.derived AS SELECT itar_payload FROM orbits.component_telemetry",
        )
        self.assertEqual(DataTag.derive([DataTag.PUBLIC, DataTag.ITAR]), DataTag.ITAR)
        self.assertEqual(DataTag.derive([DataTag.PUBLIC, None]), DataTag.ITAR)
        self.assertEqual(DataTag.derive([DataTag.PUBLIC, DataTag.INTERNAL]), DataTag.INTERNAL)

    def test_c6_name_linter_rejects_part_like_names(self) -> None:
        linter = NameLinter()
        with self.assertRaises(NameLintError):
            linter.validate_column("AcmeWidget_SN42")
        with self.assertRaises(NameLintError):
            linter.validate_table("component-telemetry")
        with self.assertRaises(NameLintError):
            TableSpec(name="component_telemetry", columns=(), linter=linter).validate()

    def test_masking_choice_is_config_flagged_and_fails_closed(self) -> None:
        with patch.dict(os.environ, {"ORBITS_AURORA_MASKING": "views"}):
            self.assertEqual(AuroraSchemaSkill.default().masking, "views")
        with patch.dict(os.environ, {"ORBITS_AURORA_MASKING": "native"}), self.assertRaises(NameLintError):
            AuroraSchemaSkill.default()

    def test_masked_column_and_itar_rows_do_not_reach_agent(self) -> None:
        _, rows = self.query(
            "orbits_agent",
            "SELECT masked_serial FROM orbits.agent_component_telemetry WHERE component_id = 'FAKE-1'",
        )
        self.assertEqual(rows[0][0], "[MASKED]")
        _, rows = self.query(
            "orbits_agent",
            "SELECT component_id FROM orbits.agent_component_telemetry WHERE component_id = 'FAKE-1'",
        )
        self.assertEqual(rows, [("FAKE-1",)])

    def test_dba_can_set_tags(self) -> None:
        self.query(
            "orbits_dba",
            "UPDATE orbits.component_telemetry SET data_tag = 'INTERNAL' WHERE component_id = 'FAKE-1'",
        )
        _, rows = self.query(
            "orbits_dba",
            "SELECT data_tag FROM orbits.component_telemetry WHERE component_id = 'FAKE-1'",
        )
        self.assertEqual(rows[0][0], "INTERNAL")
        self.query(
            "orbits_dba",
            "UPDATE orbits.component_telemetry SET data_tag = 'PUBLIC' WHERE component_id = 'FAKE-1'",
        )

    def test_duplicate_table_names_are_rejected(self) -> None:
        table = AuroraSchemaSkill.default().tables[0]
        with self.assertRaises(NameLintError):
            AuroraSchemaSkill([table, table])

    def test_view_names_cannot_collide_with_table_names(self) -> None:
        table = AuroraSchemaSkill.default().tables[0]
        collision = TableSpec(name=table.view_name, columns=table.columns)
        with self.assertRaises(NameLintError):
            AuroraSchemaSkill([table, collision])

    def test_agent_and_dba_roles_must_differ(self) -> None:
        table = AuroraSchemaSkill.default().tables[0]
        with self.assertRaises(NameLintError):
            AuroraSchemaSkill([table], agent_role="orbits_same", dba_role="orbits_same")


if __name__ == "__main__":
    unittest.main()
