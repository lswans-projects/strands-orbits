"""Database-backed tests for the IAM-auth agent login role.

Local runs use embedded PostgreSQL via pgserver. Set ORBITS_TEST_POSTGRES_DSN to use another local
server instead. Plain PostgreSQL has no rds_iam role, so a stand-in role is created where needed;
real Aurora IAM authentication is not exercised here.
"""

import importlib
import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

import platformdirs

from strands_orbits import AuroraSchemaSkill, ColumnSpec, DataTag, NameLintError, TableSpec

psycopg = importlib.import_module("psycopg")

AGENT = "orbits_iam_agent"
DBA = "orbits_iam_dba"
LOGIN = "orbits_iam_login"


def _skill(login: str | None = LOGIN) -> AuroraSchemaSkill:
    table = TableSpec(
        name="iam_telemetry",
        columns=(
            ColumnSpec("component_id", "text", "component", DataTag.INTERNAL),
            ColumnSpec("itar_payload", "text", "payload", DataTag.ITAR, blocked=True),
        ),
    )
    return AuroraSchemaSkill([table], agent_role=AGENT, dba_role=DBA, agent_login_role=login)


class SchemaIamTest(unittest.TestCase):
    pg: Any = None
    uri: str = ""
    tempdir: tempfile.TemporaryDirectory[str] | None = None
    runtime: tempfile.TemporaryDirectory[str] | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls.plan = _skill().plan()
        external = os.environ.get("ORBITS_TEST_POSTGRES_DSN")
        if external:
            cls.uri = external
        else:
            try:
                pgserver = importlib.import_module("pgserver")
            except ImportError as error:
                raise unittest.SkipTest("pgserver is not installed and ORBITS_TEST_POSTGRES_DSN is unset") from error
            cls.runtime = tempfile.TemporaryDirectory(prefix=".runtime-", dir=Path(__file__).resolve().parents[1])
            runtime_dir = Path(cls.runtime.name)
            platformdirs.user_runtime_path = lambda appname: runtime_dir
            cls.tempdir = tempfile.TemporaryDirectory(prefix="strands-orbits-pg-")
            cls.pg = pgserver.get_server(cls.tempdir.name, cleanup_mode="stop")
            cls.uri = cls.pg.get_uri()
        with psycopg.connect(cls.uri, autocommit=True) as conn:
            cls.rds_iam_preexisting = cls.role_exists(conn, "rds_iam")
            for statement in cls.plan.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO orbits.iam_telemetry (component_id, itar_payload, data_tag) "
                "VALUES ('FAKE-1', 'FAKE-ITAR', 'PUBLIC')"
            )

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.pg is not None:
            cls.pg.cleanup()
        for directory in (cls.tempdir, cls.runtime):
            if directory is not None:
                directory.cleanup()

    @staticmethod
    def role_exists(conn: Any, role: str) -> bool:
        return conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is not None

    def admin(self, sql: str, params: tuple[object, ...] | None = None) -> list[tuple]:
        with psycopg.connect(self.uri, autocommit=True) as conn:
            cursor = conn.execute(sql, params)
            return cursor.fetchall() if cursor.description else []

    def as_login(self, sql: str) -> list[tuple]:
        with psycopg.connect(self.uri, user=LOGIN, autocommit=True) as conn:
            cursor = conn.execute(sql)
            return cursor.fetchall() if cursor.description else []

    def assert_login_denied(self, sql: str) -> None:
        with self.assertRaises(psycopg.Error) as caught:
            self.as_login(sql)
        self.assertEqual(getattr(caught.exception, "sqlstate", None), "42501")

    def is_member(self, member: str, role: str) -> bool:
        return bool(self.admin("SELECT pg_has_role(%s, %s, 'MEMBER')", (member, role))[0][0])

    def test_login_role_is_login_without_admin_attributes(self) -> None:
        rows = self.admin(
            "SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls "
            "FROM pg_roles WHERE rolname = %s",
            (LOGIN,),
        )
        self.assertEqual(rows, [(True, False, False, False, False, False)])
        self.assertEqual(self.admin("SELECT rolcanlogin FROM pg_roles WHERE rolname = %s", (AGENT,)), [(False,)])

    def test_login_role_holds_only_the_agent_role(self) -> None:
        rows = self.admin(
            "SELECT r.rolname, m.admin_option FROM pg_auth_members m "
            "JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member "
            "WHERE u.rolname = %s AND r.rolname <> 'rds_iam'",
            (LOGIN,),
        )
        self.assertEqual(rows, [(AGENT, False)])
        self.assertFalse(self.is_member(LOGIN, DBA))

    def test_login_role_reads_view_but_not_base_table(self) -> None:
        self.assertEqual(self.as_login("SELECT current_user"), [(LOGIN,)])
        self.assertEqual(self.as_login("SELECT component_id FROM orbits.agent_iam_telemetry"), [("FAKE-1",)])
        self.assert_login_denied("SELECT component_id FROM orbits.iam_telemetry")
        self.assert_login_denied("SELECT itar_payload FROM orbits.iam_telemetry")
        privileges = self.admin(
            "SELECT has_table_privilege(%s, %s, 'SELECT'), has_table_privilege(%s, %s, 'SELECT')",
            (LOGIN, "orbits.iam_telemetry", AGENT, "orbits.iam_telemetry"),
        )
        self.assertEqual(privileges, [(False, False)])

    def test_login_role_cannot_write_tags_escalate_or_create_roles(self) -> None:
        self.assert_login_denied("UPDATE orbits.iam_telemetry SET data_tag = 'ITAR'")
        self.assert_login_denied(f"SET ROLE {DBA}")
        self.assert_login_denied("CREATE ROLE orbits_iam_probe")

    def test_rds_iam_grant_skipped_when_role_absent(self) -> None:
        if self.rds_iam_preexisting:
            self.skipTest("server already has an rds_iam role")
        self.assertEqual(self.admin("SELECT 1 FROM pg_roles WHERE rolname = 'rds_iam'"), [])
        self.assertTrue(self.is_member(LOGIN, AGENT))

    def test_rds_iam_granted_when_role_exists(self) -> None:
        created = not self.admin("SELECT 1 FROM pg_roles WHERE rolname = 'rds_iam'")
        if created:
            self.admin("CREATE ROLE rds_iam NOLOGIN")
        try:
            self.assertFalse(self.is_member(LOGIN, "rds_iam"))
            for _ in range(2):
                for statement in self.plan.statements:
                    self.admin(statement)
            self.assertTrue(self.is_member(LOGIN, "rds_iam"))
            self.assertTrue(self.is_member(LOGIN, AGENT))
        finally:
            if created:
                self.admin(f"REVOKE rds_iam FROM {LOGIN}")
                self.admin("DROP ROLE rds_iam")

    def test_reapply_revokes_direct_grants_on_login_role(self) -> None:
        self.admin(f"GRANT SELECT ON orbits.iam_telemetry TO {LOGIN}")
        for statement in self.plan.statements:
            self.admin(statement)
        self.assert_login_denied("SELECT component_id FROM orbits.iam_telemetry")

    def test_agent_scratch_tables_do_not_block_reapply(self) -> None:
        with psycopg.connect(self.uri, user=LOGIN, autocommit=True) as conn:
            conn.execute("CREATE TABLE agent_work.orbits_iam_scratch (x integer)")
        try:
            for statement in self.plan.statements:
                self.admin(statement)
        finally:
            self.admin("DROP TABLE agent_work.orbits_iam_scratch")

    def test_existing_login_role_with_extra_rights_is_rejected(self) -> None:
        cases = {
            "orbits_iam_creator": ["CREATE ROLE orbits_iam_creator LOGIN CREATEROLE"],
            "orbits_iam_super": ["CREATE ROLE orbits_iam_super LOGIN SUPERUSER"],
            "orbits_iam_noinherit": ["CREATE ROLE orbits_iam_noinherit LOGIN NOINHERIT"],
            "orbits_iam_nologin": ["CREATE ROLE orbits_iam_nologin NOLOGIN"],
            "orbits_iam_dbamember": [f"CREATE ROLE orbits_iam_dbamember LOGIN IN ROLE {DBA}"],
            "orbits_iam_readall": ["CREATE ROLE orbits_iam_readall LOGIN IN ROLE pg_read_all_data"],
            "orbits_iam_admin": [
                "CREATE ROLE orbits_iam_admin LOGIN",
                f"GRANT {AGENT} TO orbits_iam_admin WITH ADMIN OPTION",
            ],
            "orbits_iam_owner": [
                "CREATE ROLE orbits_iam_owner LOGIN",
                "CREATE TABLE orbits.orbits_iam_owned (x integer)",
                "ALTER TABLE orbits.orbits_iam_owned OWNER TO orbits_iam_owner",
            ],
        }
        for role, setup in cases.items():
            with self.subTest(role=role):
                for statement in setup:
                    self.admin(statement)
                try:
                    with self.assertRaises(psycopg.Error) as caught, psycopg.connect(self.uri) as conn:
                        for statement in _skill(role).plan().statements:
                            conn.execute(statement)
                    self.assertEqual(getattr(caught.exception, "sqlstate", None), "P0001")
                finally:
                    self.admin(f"DROP OWNED BY {role}")
                    self.admin(f"DROP ROLE {role}")

    def test_plan_sql_sets_no_password_or_admin_attributes(self) -> None:
        sql = self.plan.sql.upper()
        self.assertNotIn("PASSWORD", sql)
        for attribute in ("SUPERUSER", "CREATEROLE", "CREATEDB", "REPLICATION", "BYPASSRLS"):
            for match in re.finditer(rf"\b\w*{attribute}\b", sql):
                self.assertIn(match.group(0), {f"NO{attribute}", f"ROL{attribute}"})
        self.assertNotIn(f'GRANT "{DBA}" TO', self.plan.sql)
        self.assertNotIn("WITH ADMIN", sql)

    def test_login_role_name_passes_name_linter(self) -> None:
        for bad in ("Orbits-Login", "public", "user", "1login", "x" * 64, 7, AGENT, DBA, "rds_iam"):
            with self.subTest(name=bad), self.assertRaises(NameLintError):
                _skill(bad)  # type: ignore[arg-type]
        self.assertEqual(self.plan.agent_login_role, LOGIN)

    def test_no_login_role_by_default(self) -> None:
        plan = AuroraSchemaSkill.default().plan()
        self.assertIsNone(plan.agent_login_role)
        self.assertNotIn("rds_iam", plan.sql)
        self.assertIsNone(re.search(r"(?<!NO)LOGIN\b", plan.sql))


if __name__ == "__main__":
    unittest.main()
