"""SQL migration for the Postgres digital twin, for DBA review.

Like `AuroraSchemaSkill`, this never connects to a database. Base tables are
DBA-only; the agent role reads non-ITAR rows through security-barrier views.
"""

from __future__ import annotations

from strands_orbits.schema import NameLinter, NameLintError

_TAG_CHECK = "CHECK (\"data_tag\" IN ('PUBLIC', 'INTERNAL', 'ITAR'))"
_TAG_COLUMN = f"\"data_tag\" text NOT NULL DEFAULT 'ITAR' {_TAG_CHECK}"
_STATUS_COLUMNS = (
    ("satellite_id", "text PRIMARY KEY"),
    ("version", 'bigint NOT NULL CHECK ("version" >= 0)'),
    ("mode", "text"),
    ("battery_percent", "double precision"),
    ("storage_gb", "double precision"),
    ("image_count", 'bigint CHECK ("image_count" >= 0)'),
    ("last_confirmed_command_id", "text"),
    ("status_updated_at", "timestamptz"),
    ("model", "text"),
    ("tle_epoch", "timestamptz"),
    ("tle_age_hours", "double precision"),
    ("error_range_low_km", "double precision"),
    ("error_range_high_km", "double precision"),
    ("source", "text NOT NULL"),
    ("uncertain", "boolean NOT NULL DEFAULT false"),
)
_COMMAND_COLUMNS = (
    ("command_id", "text PRIMARY KEY"),
    ("satellite_id", "text NOT NULL"),
    ("applied_at", "timestamptz NOT NULL"),
)


class TwinSchema:
    """Build the `twin` schema migration: status and applied-command tables plus agent views."""

    def __init__(self, *, agent_role: str = "orbits_agent", dba_role: str = "orbits_dba") -> None:
        linter = NameLinter()
        self.agent_role = linter.validate_table(agent_role)
        self.dba_role = linter.validate_table(dba_role)
        if self.agent_role == self.dba_role:
            raise NameLintError("agent and DBA roles must differ")

    @staticmethod
    def _ident(name: str) -> str:
        return f'"{name}"'

    @property
    def statements(self) -> tuple[str, ...]:
        agent, dba = self._ident(self.agent_role), self._ident(self.dba_role)
        return (
            "CREATE SCHEMA IF NOT EXISTS twin",
            "REVOKE ALL ON SCHEMA twin FROM PUBLIC",
            f"GRANT USAGE ON SCHEMA twin TO {dba}, {agent}",
            *self._table_statements("satellite_status", _STATUS_COLUMNS),
            *self._table_statements("applied_commands", _COMMAND_COLUMNS),
        )

    @property
    def sql(self) -> str:
        return "\n\n".join(f"{statement};" for statement in self.statements)

    def _table_statements(self, name: str, columns: tuple[tuple[str, str], ...]) -> list[str]:
        agent, dba = self._ident(self.agent_role), self._ident(self.dba_role)
        table = f"twin.{self._ident(name)}"
        view = f"twin.{self._ident(name + '_agent')}"
        definitions = [f"{self._ident(column)} {sql_type}" for column, sql_type in columns]
        visible = ", ".join(self._ident(column) for column, _ in columns)
        # Identifiers are fixed here or NameLinter-validated; no values are interpolated.
        select = f"SELECT {visible} FROM {table} WHERE \"data_tag\" IN ('PUBLIC', 'INTERNAL')"  # noqa: S608
        return [
            f"CREATE TABLE IF NOT EXISTS {table} ({', '.join([*definitions, _TAG_COLUMN])})",
            f"ALTER TABLE {table} OWNER TO {dba}",
            f"REVOKE ALL ON {table} FROM PUBLIC, {agent}",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {dba}",
            f"CREATE OR REPLACE VIEW {view} WITH (security_barrier = true) AS {select}",
            f"ALTER VIEW {view} OWNER TO {dba}",
            f"REVOKE ALL ON {view} FROM PUBLIC, {agent}",
            f"GRANT SELECT ON {view} TO {agent}",
        ]
