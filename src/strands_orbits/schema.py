"""Aurora-compatible schema skill for tagged satellite data.

The skill emits SQL for a DBA to review and run. It never connects to a
database itself. The agent role gets a view only: blocked and ITAR-tagged
columns stay out of that view, ITAR rows stay out, and tag writes stay with
the DBA role.
"""

from __future__ import annotations

import keyword
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_CATEGORY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_RESERVED = frozenset(keyword.kwlist) | frozenset(
    {
        "column",
        "current_user",
        "from",
        "grant",
        "group",
        "into",
        "join",
        "limit",
        "offset",
        "order",
        "public",
        "revoke",
        "role",
        "schema",
        "select",
        "set",
        "table",
        "user",
        "values",
        "where",
    }
)
_ALLOWED_TYPES = frozenset(
    {
        "bigint",
        "boolean",
        "double precision",
        "integer",
        "numeric",
        "text",
        "timestamptz",
    }
)


class NameLintError(ValueError):
    """A table, column, or category name is not safe to emit."""


class DataTag(StrEnum):
    """Data tags. Missing or unknown tags fail closed to ITAR."""

    PUBLIC = "PUBLIC"
    INTERNAL = "INTERNAL"
    ITAR = "ITAR"

    @classmethod
    def parse(cls, value: object) -> DataTag:
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value.upper())
            except ValueError:
                return cls.ITAR
        return cls.ITAR

    @classmethod
    def derive(cls, tags: Iterable[DataTag | str | None]) -> DataTag:
        values = tuple(tags)
        if not values:
            return cls.ITAR
        parsed = [cls.parse(tag) for tag in values]
        if cls.ITAR in parsed:
            return cls.ITAR
        if cls.INTERNAL in parsed:
            return cls.INTERNAL
        return cls.PUBLIC


class NameLinter:
    """Allow lower-case SQL identifiers and general category names only."""

    def validate_identifier(self, name: object, *, kind: str = "identifier") -> str:
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            raise NameLintError(f"{kind} name must match ^[a-z][a-z0-9_]{{0,62}}$")
        if name in _RESERVED:
            raise NameLintError(f"{kind} name is a reserved word")
        return name

    def validate_table(self, name: object) -> str:
        return self.validate_identifier(name, kind="table")

    def validate_column(self, name: object) -> str:
        return self.validate_identifier(name, kind="column")

    def validate_category(self, name: object) -> str:
        if not isinstance(name, str) or not _CATEGORY.fullmatch(name):
            raise NameLintError("category must match ^[a-z][a-z0-9_]{0,31}$")
        if name in _RESERVED:
            raise NameLintError("category is a reserved word")
        return name


@dataclass(frozen=True)
class ColumnSpec:
    """One column. ITAR-tagged or blocked columns never reach the agent view."""

    name: str
    sql_type: str = "text"
    category: str = "general"
    tag: DataTag = DataTag.ITAR
    masked: bool = False
    blocked: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "tag", DataTag.parse(self.tag))

    @property
    def visible_to_agent(self) -> bool:
        return not self.blocked and self.tag is not DataTag.ITAR

    def validate(self, linter: NameLinter | None = None) -> ColumnSpec:
        checker = linter or NameLinter()
        checker.validate_column(self.name)
        checker.validate_category(self.category)
        if self.sql_type not in _ALLOWED_TYPES:
            raise NameLintError(f"column {self.name!r} uses an unsupported SQL type")
        return self


@dataclass(frozen=True)
class TableSpec:
    """A category-based table with a DBA-owned tag column."""

    name: str
    columns: tuple[ColumnSpec, ...] = ()
    tag_column: str = "data_tag"
    linter: NameLinter | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))

    @property
    def view_name(self) -> str:
        return f"agent_{self.name}"

    def validate(self) -> TableSpec:
        checker = self.linter or NameLinter()
        checker.validate_table(self.name)
        checker.validate_column(self.tag_column)
        if len(self.name) > 57:
            raise NameLintError("table name leaves no room for the agent view prefix")
        if not self.columns:
            raise NameLintError("table must define at least one column")
        seen: set[str] = set()
        for column in self.columns:
            column.validate(checker)
            if column.name == self.tag_column:
                raise NameLintError("tag column must not also be a data column")
            if column.name in seen:
                raise NameLintError(f"duplicate column name {column.name!r}")
            seen.add(column.name)
        return self

    def agent_visible_columns(self) -> tuple[str, ...]:
        visible = [column.name for column in self.columns if column.visible_to_agent]
        visible.append(self.tag_column)
        return tuple(visible)

    def blocked_columns(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns if not column.visible_to_agent)

    def categories(self) -> Mapping[str, tuple[str, ...]]:
        categories: dict[str, list[str]] = {}
        for column in self.columns:
            if column.visible_to_agent:
                categories.setdefault(column.category, []).append(column.name)
        return {category: tuple(columns) for category, columns in sorted(categories.items())}


@dataclass(frozen=True)
class SchemaPlan:
    """Reviewable SQL. Running it is a separate DBA action."""

    statements: tuple[str, ...]
    tables: tuple[TableSpec, ...]
    agent_role: str
    dba_role: str
    agent_login_role: str | None = None

    @property
    def sql(self) -> str:
        return "\n\n".join(f"{statement};" for statement in self.statements)

    @property
    def agent_columns(self) -> Mapping[str, tuple[str, ...]]:
        return {table.name: table.agent_visible_columns() for table in self.tables}

    @property
    def blocked_columns(self) -> Mapping[str, tuple[str, ...]]:
        return {table.name: table.blocked_columns() for table in self.tables}

    @property
    def categories(self) -> Mapping[str, Mapping[str, tuple[str, ...]]]:
        return {table.name: table.categories() for table in self.tables}


class AuroraSchemaSkill:
    """Build a tagged schema plan for Aurora PostgreSQL or local PostgreSQL."""

    def __init__(
        self,
        tables: Sequence[TableSpec],
        *,
        agent_role: str = "orbits_agent",
        dba_role: str = "orbits_dba",
        linter: NameLinter | None = None,
        masking: str | None = None,
        agent_login_role: str | None = None,
    ) -> None:
        if not tables:
            raise NameLintError("schema must contain at least one table")
        self.linter = linter or NameLinter()
        self.agent_role = self.linter.validate_table(agent_role)
        self.dba_role = self.linter.validate_table(dba_role)
        if self.agent_role == self.dba_role:
            raise NameLintError("agent and DBA roles must differ")
        self.agent_login_role = (
            None if agent_login_role is None else self.linter.validate_identifier(agent_login_role, kind="role")
        )
        if self.agent_login_role in {self.agent_role, self.dba_role, "rds_iam"}:
            raise NameLintError("agent login role must differ from the agent, DBA, and rds_iam roles")
        requested_masking = masking or os.environ.get("ORBITS_AURORA_MASKING", "views")
        if requested_masking != "views":
            raise NameLintError("only view-based masking is implemented; native masking is not assumed")
        self.masking = requested_masking
        validated = tuple(table.validate() for table in tables)
        names = [table.name for table in validated]
        if len(set(names)) != len(names):
            raise NameLintError("schema contains duplicate table names")
        view_names = {table.view_name for table in validated}
        if view_names & set(names):
            raise NameLintError("agent view name collides with a table name")
        self.tables = validated

    @classmethod
    def default(cls) -> AuroraSchemaSkill:
        return cls(
            tables=(
                TableSpec(
                    name="component_telemetry",
                    columns=(
                        ColumnSpec("component_id", "text", "component", DataTag.INTERNAL),
                        ColumnSpec("category", "text", "component", DataTag.PUBLIC),
                        ColumnSpec("power_watts", "numeric", "power", DataTag.INTERNAL),
                        ColumnSpec("masked_serial", "text", "component", DataTag.INTERNAL, masked=True),
                        ColumnSpec("itar_payload", "text", "payload", DataTag.ITAR, blocked=True),
                        ColumnSpec("secret_part_name", "text", "component", DataTag.ITAR, blocked=True),
                    ),
                ),
            )
        )

    @staticmethod
    def _ident(name: str) -> str:
        return f'"{name}"'

    def _role_statements(self) -> list[str]:
        return [
            f"""DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{self.agent_role}') THEN
        CREATE ROLE {self._ident(self.agent_role)} NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{self.dba_role}') THEN
        CREATE ROLE {self._ident(self.dba_role)} NOLOGIN;
    END IF;
END
$$""",
            "CREATE SCHEMA IF NOT EXISTS orbits",
            f"CREATE SCHEMA IF NOT EXISTS agent_work AUTHORIZATION {self._ident(self.agent_role)}",
            "REVOKE ALL ON SCHEMA orbits FROM PUBLIC",
            f"GRANT USAGE ON SCHEMA orbits TO {self._ident(self.dba_role)}, {self._ident(self.agent_role)}",
            *self._login_role_statements(),
        ]

    def _login_role_statements(self) -> list[str]:
        """IAM-auth login user that holds only the agent role. No password is ever set here."""
        login = self.agent_login_role
        if login is None:
            return []
        return [
            f"""DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{login}') THEN
        CREATE ROLE {self._ident(login)} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT;
    ELSIF EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = '{login}' AND (
            rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
            OR NOT rolcanlogin OR NOT rolinherit
        )
    ) OR EXISTS (
        SELECT 1 FROM pg_auth_members m
        JOIN pg_roles r ON r.oid = m.roleid
        JOIN pg_roles u ON u.oid = m.member
        WHERE u.rolname = '{login}'
            AND (m.admin_option OR r.rolname NOT IN ('{self.agent_role}', 'rds_iam'))
    ) OR EXISTS (
        SELECT 1 FROM pg_class c
        JOIN pg_roles u ON u.oid = c.relowner
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE u.rolname = '{login}' AND n.nspname = 'orbits'
    ) OR EXISTS (
        SELECT 1 FROM pg_namespace n JOIN pg_roles u ON u.oid = n.nspowner WHERE u.rolname = '{login}'
    ) THEN
        RAISE EXCEPTION 'existing role {login} has attributes, memberships, or objects beyond the agent role';
    END IF;
END
$$""",
            f"GRANT {self._ident(self.agent_role)} TO {self._ident(login)}",
            f"""DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rds_iam') THEN
        GRANT rds_iam TO {self._ident(login)};
    END IF;
END
$$""",
        ]

    def _table_statements(self, table: TableSpec) -> list[str]:
        qualified = f"orbits.{self._ident(table.name)}"
        revoke_from = ", ".join(
            ["PUBLIC", *(self._ident(role) for role in (self.agent_role, self.agent_login_role) if role is not None)]
        )
        view = f"orbits.{self._ident(table.view_name)}"
        definitions = [f"{self._ident(column.name)} {column.sql_type}" for column in table.columns]
        definitions.append(
            f"{self._ident(table.tag_column)} text NOT NULL DEFAULT 'ITAR' "
            f"CHECK ({self._ident(table.tag_column)} IN ('PUBLIC', 'INTERNAL', 'ITAR'))"
        )
        visible_columns = [column for column in table.columns if column.visible_to_agent]
        insert_columns = [column.name for column in visible_columns]
        view_expressions = [
            (
                f"CASE WHEN {self._ident(column.name)} IS NULL THEN NULL "
                f"ELSE '[MASKED]' END AS {self._ident(column.name)}"
                if column.masked
                else self._ident(column.name)
            )
            for column in visible_columns
        ]
        view_expressions.append(self._ident(table.tag_column))
        statements = [
            f"CREATE TABLE IF NOT EXISTS {qualified} ({', '.join(definitions)})",
            f"ALTER TABLE {qualified} OWNER TO {self._ident(self.dba_role)}",
            f"REVOKE ALL ON {qualified} FROM {revoke_from}",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {qualified} TO {self._ident(self.dba_role)}",
        ]
        if insert_columns:
            grants = ", ".join(self._ident(name) for name in insert_columns)
            statements.append(f"GRANT INSERT ({grants}) ON {qualified} TO {self._ident(self.agent_role)}")
        statements.extend(
            [
                f"CREATE OR REPLACE VIEW {view} WITH (security_barrier = true) AS "
                f"SELECT {', '.join(view_expressions)} FROM {qualified} "
                f"WHERE {self._ident(table.tag_column)} IN ('PUBLIC', 'INTERNAL')",
                f"ALTER VIEW {view} OWNER TO {self._ident(self.dba_role)}",
                f"REVOKE ALL ON {view} FROM {revoke_from}",
                f"GRANT SELECT ON {view} TO {self._ident(self.agent_role)}",
            ]
        )
        return statements

    def plan(self) -> SchemaPlan:
        statements = self._role_statements()
        for table in self.tables:
            statements.extend(self._table_statements(table))
        return SchemaPlan(
            statements=tuple(statements),
            tables=self.tables,
            agent_role=self.agent_role,
            dba_role=self.dba_role,
            agent_login_role=self.agent_login_role,
        )

    def agent_visible_columns(self, table_name: str) -> tuple[str, ...]:
        return self._table(table_name).agent_visible_columns()

    def blocked_columns(self, table_name: str) -> tuple[str, ...]:
        return self._table(table_name).blocked_columns()

    def categories(self, table_name: str) -> Mapping[str, tuple[str, ...]]:
        return self._table(table_name).categories()

    def _table(self, table_name: str) -> TableSpec:
        for table in self.tables:
            if table.name == table_name:
                return table
        raise KeyError(f"unknown table {table_name!r}")
