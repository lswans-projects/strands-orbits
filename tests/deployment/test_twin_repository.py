"""Tests for the deployment-only Postgres twin repository.

Local runs use embedded PostgreSQL (pgserver). Set ORBITS_TEST_POSTGRES_DSN to
a superuser DSN to run the database checks against another PostgreSQL server.
"""

import ast
import importlib
import os
import re
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import platformdirs

from deployment.twin_repository import TwinCommandReused, TwinConflictError, TwinRepository, TwinRepositoryError
from deployment.twin_schema import TwinSchema
from strands_orbits.tasking import SatelliteStatus

_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_DIR = tempfile.TemporaryDirectory(prefix=".runtime-", dir=_ROOT / "tests")
platformdirs.user_runtime_path = lambda appname: Path(_RUNTIME_DIR.name)

psycopg = importlib.import_module("psycopg")
_EXTERNAL_DSN = os.environ.get("ORBITS_TEST_POSTGRES_DSN")
try:
    pgserver: Any = importlib.import_module("pgserver")
    _NO_DB_REASON = ""
except ImportError as exc:
    pgserver = None
    _NO_DB_REASON = f"pgserver is not installable/importable here ({exc}); set ORBITS_TEST_POSTGRES_DSN to run"

_FIXED_NOW = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
_BASE_TABLES = ('twin."satellite_status"', 'twin."applied_commands"')


class TwinSchemaStaticTest(unittest.TestCase):
    def test_schema_sql_has_no_literal_values_or_public_grants(self) -> None:
        sql = TwinSchema().sql
        self.assertNotIn("0.0.0.0", sql)  # noqa: S104
        self.assertNotIn("password", sql.lower())
        self.assertNotIn("arn:aws", sql)
        self.assertIsNone(re.search(r"GRANT[^;]*\bTO\s+PUBLIC\b", sql, re.IGNORECASE))
        for statement in sql.split(";"):
            if statement.strip().upper().startswith("GRANT") and any(table in statement for table in _BASE_TABLES):
                self.assertNotIn("orbits_agent", statement)

    def test_roles_must_differ(self) -> None:
        with self.assertRaises(ValueError):
            TwinSchema(agent_role="orbits_dba", dba_role="orbits_dba")
        with self.assertRaises(ValueError):
            TwinSchema(agent_role="Robert'); DROP")

    def test_core_package_does_not_import_deployment(self) -> None:
        forbidden = {"deployment", "psycopg", "boto3", "botocore"}
        package = _ROOT / "src" / "strands_orbits"
        paths = sorted([*package.glob("*.py"), *(package / "tasking").glob("*.py")])
        self.assertTrue(paths)
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots = {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    roots = {node.module.split(".")[0]}
                else:
                    continue
                self.assertFalse(roots & forbidden, f"{path} imports {roots & forbidden}")

    def test_migration_file_matches_generated_sql(self) -> None:
        migration = _ROOT / "deployment" / "twin_migrations" / "001_twin_status.sql"
        self.assertEqual(migration.read_text(encoding="utf-8"), TwinSchema().sql + "\n")


@unittest.skipUnless(_EXTERNAL_DSN or pgserver is not None, _NO_DB_REASON)
class TwinRepositoryDatabaseTest(unittest.TestCase):
    pg: Any = None
    uri: str = ""
    tempdir: tempfile.TemporaryDirectory[str] | None = None

    @classmethod
    def setUpClass(cls) -> None:
        if _EXTERNAL_DSN:
            cls.uri = _EXTERNAL_DSN
        else:
            cls.tempdir = tempfile.TemporaryDirectory(prefix="strands-orbits-twin-pg-")
            cls.pg = pgserver.get_server(cls.tempdir.name, cleanup_mode="stop")
            cls.uri = cls.pg.get_uri()
        with psycopg.connect(cls.uri, autocommit=True) as conn:
            for role in ("orbits_agent", "orbits_dba"):
                exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
                if not exists:
                    conn.execute(f"CREATE ROLE {role} NOLOGIN")
            conn.execute("DROP SCHEMA IF EXISTS twin CASCADE")
            database = conn.execute("SELECT current_database()").fetchone()[0]
            conn.execute(f'GRANT CREATE ON DATABASE "{database}" TO orbits_dba')
            conn.execute("SET ROLE orbits_dba")
            conn.execute(TwinSchema().sql)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.pg is not None:
            cls.pg.cleanup()
        if cls.tempdir is not None:
            cls.tempdir.cleanup()

    def setUp(self) -> None:
        self.conn = psycopg.connect(self.uri)
        self.conn.execute("SET ROLE orbits_dba")
        self.conn.commit()
        self.repo = TwinRepository(self.conn, clock=lambda: _FIXED_NOW)

    def tearDown(self) -> None:
        self.conn.close()

    def query(self, role: str, sql: str, params: tuple[object, ...] | None = None) -> tuple[list[str], list[tuple]]:
        with psycopg.connect(self.uri, autocommit=True) as conn:
            conn.execute(f"SET ROLE {role}")
            cursor = conn.execute(sql, params)
            names = [column.name for column in cursor.description] if cursor.description else []
            rows = cursor.fetchall() if cursor.description else []
            return names, rows

    def assert_denied(self, role: str, sql: str) -> None:
        with self.assertRaises(psycopg.Error) as caught:
            self.query(role, sql)
        self.assertEqual(getattr(caught.exception, "sqlstate", None), "42501")

    def test_agent_has_no_base_table_privileges(self) -> None:
        for table in ("twin.satellite_status", "twin.applied_commands"):
            _, rows = self.query("orbits_dba", "SELECT has_table_privilege('orbits_agent', %s, 'SELECT')", (table,))
            self.assertIs(rows[0][0], False)
            self.assert_denied("orbits_agent", f"SELECT * FROM {table}")  # noqa: S608
            self.assert_denied("orbits_agent", f"DELETE FROM {table}")  # noqa: S608

    def test_agent_view_excludes_itar_rows_and_tags(self) -> None:
        for satellite_id, tag in (("FAKE-VIEW-INT", "INTERNAL"), ("FAKE-VIEW-ITAR", "ITAR")):
            self.query(
                "orbits_dba",
                "INSERT INTO twin.satellite_status (satellite_id, version, source, data_tag) VALUES (%s, 0, %s, %s)",
                (satellite_id, "unknown", tag),
            )
        names, rows = self.query(
            "orbits_agent",
            "SELECT * FROM twin.satellite_status_agent WHERE satellite_id LIKE 'FAKE-VIEW-%' ORDER BY satellite_id",
        )
        self.assertNotIn("data_tag", names)
        self.assertEqual([row[names.index("satellite_id")] for row in rows], ["FAKE-VIEW-INT"])

        for command_id, tag in (("FAKE-CMD-VIEW-INT", "INTERNAL"), ("FAKE-CMD-VIEW-ITAR", "ITAR")):
            self.query(
                "orbits_dba",
                "INSERT INTO twin.applied_commands (command_id, satellite_id, applied_at, data_tag) "
                "VALUES (%s, %s, now(), %s)",
                (command_id, "FAKE-VIEW-INT", tag),
            )
        names, rows = self.query(
            "orbits_agent", "SELECT * FROM twin.applied_commands_agent WHERE command_id LIKE 'FAKE-CMD-VIEW-%'"
        )
        self.assertEqual(names, ["command_id", "satellite_id", "applied_at"])
        self.assertEqual([row[0] for row in rows], ["FAKE-CMD-VIEW-INT"])

    def test_register_unknown_status(self) -> None:
        status = self.repo.register("FAKE-1")
        self.assertEqual(status.version, 0)
        self.assertIs(status.known, False)
        self.assertEqual(self.repo.get("FAKE-1"), status)
        _, rows = self.query("orbits_dba", "SELECT data_tag FROM twin.satellite_status WHERE satellite_id = 'FAKE-1'")
        self.assertEqual(rows, [("ITAR",)])
        with self.assertRaises(KeyError):
            self.repo.get("FAKE-MISSING")

    def test_register_duplicate_raises(self) -> None:
        self.repo.register("FAKE-DUP")
        with self.assertRaises(TwinRepositoryError):
            self.repo.register("FAKE-DUP")

    def test_apply_confirmed_bumps_version_atomically(self) -> None:
        self.repo.register("FAKE-2")
        result = self.repo.apply_confirmed(
            "FAKE-2",
            command_id="FAKE-CMD-2",
            expected_version=0,
            apply=lambda current: replace(current, mode="imaging"),
        )
        self.assertEqual(result.version, 1)
        self.assertEqual(result.mode, "imaging")
        self.assertEqual(result.last_confirmed_command_id, "FAKE-CMD-2")
        self.assertEqual(result.status_updated_at, _FIXED_NOW)
        self.assertIs(result.known, True)
        self.assertEqual(self.repo.get("FAKE-2"), result)
        _, rows = self.query(
            "orbits_dba", "SELECT satellite_id FROM twin.applied_commands WHERE command_id = 'FAKE-CMD-2'"
        )
        self.assertEqual(rows, [("FAKE-2",)])

    def test_round_trips_error_range_and_utc_datetimes(self) -> None:
        self.repo.register("FAKE-RANGE")
        epoch = datetime(2030, 1, 1, tzinfo=UTC)
        result = self.repo.apply_confirmed(
            "FAKE-RANGE",
            command_id="FAKE-CMD-RANGE",
            expected_version=0,
            apply=lambda current: replace(current, error_range_km=(0.5, 2.5), tle_epoch=epoch, source="sim"),
        )
        stored = self.repo.get("FAKE-RANGE")
        self.assertEqual(stored, result)
        self.assertEqual(stored.error_range_km, (0.5, 2.5))
        self.assertEqual(stored.tle_epoch, epoch)
        self.assertEqual(stored.tle_epoch.utcoffset() if stored.tle_epoch else None, UTC.utcoffset(None))

    def test_stale_version_rolls_back(self) -> None:
        before = self.repo.register("FAKE-3")
        with self.assertRaises(TwinConflictError):
            self.repo.apply_confirmed(
                "FAKE-3",
                command_id="FAKE-CMD-3",
                expected_version=99,
                apply=lambda current: replace(current, mode="imaging"),
            )
        self.assertEqual(self.repo.get("FAKE-3"), before)
        self.assert_command_unused("FAKE-CMD-3")

    def test_apply_raising_rolls_back(self) -> None:
        before = self.repo.register("FAKE-4")

        def boom(current: SatelliteStatus) -> SatelliteStatus:
            raise ValueError("callback failed")

        with self.assertRaises(ValueError):
            self.repo.apply_confirmed("FAKE-4", command_id="FAKE-CMD-4", expected_version=0, apply=boom)
        self.assertEqual(self.repo.get("FAKE-4"), before)
        self.assert_command_unused("FAKE-CMD-4")
        later = self.repo.apply_confirmed(
            "FAKE-4",
            command_id="FAKE-CMD-4",
            expected_version=0,
            apply=lambda current: replace(current, mode="safe"),
        )
        self.assertEqual(later.version, 1)

    def test_candidate_changing_identity_rolls_back(self) -> None:
        before = self.repo.register("FAKE-6")
        for bad in (
            lambda current: replace(current, satellite_id="FAKE-OTHER"),
            lambda current: replace(current, version=5),
        ):
            with self.assertRaises(TwinRepositoryError):
                self.repo.apply_confirmed("FAKE-6", command_id="FAKE-CMD-6", expected_version=0, apply=bad)
        self.assertEqual(self.repo.get("FAKE-6"), before)
        self.assert_command_unused("FAKE-CMD-6")

    def test_reused_command_id_rolls_back(self) -> None:
        self.repo.register("FAKE-5")
        first = self.repo.apply_confirmed(
            "FAKE-5",
            command_id="FAKE-CMD-5",
            expected_version=0,
            apply=lambda current: replace(current, mode="imaging"),
        )
        with self.assertRaises(TwinCommandReused):
            self.repo.apply_confirmed(
                "FAKE-5",
                command_id="FAKE-CMD-5",
                expected_version=1,
                apply=lambda current: replace(current, mode="safe"),
            )
        self.assertEqual(self.repo.get("FAKE-5"), first)

    def test_failure_after_update_leaves_no_partial_write(self) -> None:
        before = self.repo.register("FAKE-7")
        conn = self.conn

        class FailingCursor:
            def __init__(self) -> None:
                self.inner = conn.cursor()
                self.rowcount = -1

            def execute(self, sql: str, params: tuple[object, ...]) -> None:
                if sql.startswith("INSERT INTO twin.applied_commands"):
                    raise RuntimeError("simulated failure after UPDATE")
                self.inner.execute(sql, params)
                self.rowcount = self.inner.rowcount

            def fetchone(self) -> Any:
                return self.inner.fetchone()

            def close(self) -> None:
                self.inner.close()

        class FailingConnection:
            cursor = FailingCursor
            commit = conn.commit
            rollback = conn.rollback

        repo = TwinRepository(FailingConnection(), clock=lambda: _FIXED_NOW)
        with self.assertRaises(RuntimeError):
            repo.apply_confirmed(
                "FAKE-7",
                command_id="FAKE-CMD-7",
                expected_version=0,
                apply=lambda current: replace(current, mode="imaging"),
            )
        self.assertEqual(self.repo.get("FAKE-7"), before)
        self.assert_command_unused("FAKE-CMD-7")

    def test_reentrant_callback_is_rejected_and_rolls_back(self) -> None:
        before = self.repo.register("FAKE-8")

        def reenter(current: SatelliteStatus) -> SatelliteStatus:
            self.repo.get("FAKE-8")
            return current

        with self.assertRaises(TwinRepositoryError):
            self.repo.apply_confirmed("FAKE-8", command_id="FAKE-CMD-8", expected_version=0, apply=reenter)
        self.assertEqual(self.repo.get("FAKE-8"), before)
        self.assert_command_unused("FAKE-CMD-8")

    def test_command_applied_concurrently_raises_command_reused(self) -> None:
        self.repo.register("FAKE-9A")
        before = self.repo.register("FAKE-9B")
        other = TwinRepository(self.conn, clock=lambda: _FIXED_NOW)

        def race(current: SatelliteStatus) -> SatelliteStatus:
            with psycopg.connect(self.uri) as second:
                second.execute("SET ROLE orbits_dba")
                TwinRepository(second, clock=lambda: _FIXED_NOW).apply_confirmed(
                    "FAKE-9A", command_id="FAKE-CMD-9", expected_version=0, apply=lambda status: status
                )
            return replace(current, mode="imaging")

        with self.assertRaises(TwinCommandReused):
            other.apply_confirmed("FAKE-9B", command_id="FAKE-CMD-9", expected_version=0, apply=race)
        self.assertEqual(self.repo.get("FAKE-9B"), before)
        self.assertEqual(self.repo.get("FAKE-9A").last_confirmed_command_id, "FAKE-CMD-9")

    def test_naive_datetimes_are_rejected_on_write(self) -> None:
        before = self.repo.register("FAKE-10")
        naive = datetime(2030, 1, 1)
        naive_clock = TwinRepository(self.conn, clock=lambda: naive)
        with self.assertRaises(TwinRepositoryError):
            naive_clock.apply_confirmed("FAKE-10", command_id="FAKE-CMD-10", expected_version=0, apply=lambda s: s)
        with self.assertRaises(TwinRepositoryError):
            self.repo.apply_confirmed(
                "FAKE-10",
                command_id="FAKE-CMD-10",
                expected_version=0,
                apply=lambda current: replace(current, tle_epoch=naive),
            )
        self.assertEqual(self.repo.get("FAKE-10"), before)
        self.assert_command_unused("FAKE-CMD-10")

    def assert_command_unused(self, command_id: str) -> None:
        _, rows = self.query("orbits_dba", "SELECT 1 FROM twin.applied_commands WHERE command_id = %s", (command_id,))
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
