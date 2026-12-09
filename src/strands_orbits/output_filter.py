"""Tool-side output filtering for tagged data.

The database denies blocked columns. This layer is the second barrier: it
returns categories and rounded values, refuses small groups, limits repeated
narrow queries, and keeps values and blocked names out of errors and logs.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from .schema import AuroraSchemaSkill, DataTag

if TYPE_CHECKING:
    from .tasking.task import TaskResult

DEFAULT_FAILURE_CODES = frozenset({"rejected", "uplink", "onboard", "timeout", "unknown"})


class DataToolError(Exception):
    """Base class for data-tool refusals."""


class BlockedColumnError(DataToolError):
    """A request tried to reach a column outside the agent view."""


class GroupTooSmallError(DataToolError):
    """A result group is below the configured minimum size."""


class QueryLimitExceeded(DataToolError):
    """A session exceeded its narrow-query budget."""


@dataclass(frozen=True)
class FilteredRows:
    table: str
    category: str
    columns: tuple[str, ...]
    rows: tuple[Mapping[str, object], ...]
    query_index: int


@dataclass(frozen=True)
class AggregateResult:
    category: str
    values: tuple[float, ...]
    group_size: int
    query_index: int


@dataclass(frozen=True)
class TaskResultRow:
    command_id: str
    task_kind: str
    satellite_id: str
    status: str
    version: int | None
    failure_code: str | None
    ist_key: tuple[str, str] | None
    simulation_id: str | None
    stale_plan: bool | None

    def as_dict(self) -> dict[str, object]:
        return {
            "command_id": self.command_id,
            "task_kind": self.task_kind,
            "satellite_id": self.satellite_id,
            "status": self.status,
            "version": self.version,
            "failure_code": self.failure_code,
            "ist_key": list(self.ist_key) if self.ist_key else None,
            "simulation_id": self.simulation_id,
            "stale_plan": self.stale_plan,
        }


@dataclass(frozen=True)
class TaskResultBatch:
    rows: tuple[TaskResultRow, ...]
    query_index: int

    def as_dict(self) -> dict[str, object]:
        return {"rows": [row.as_dict() for row in self.rows], "query_index": self.query_index}


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


@dataclass(frozen=True)
class AuditEntry:
    """Metadata only. Never store cell values or blocked column names."""

    timestamp: datetime
    event: str
    outcome: str
    category: str
    row_count: int
    query_index: int
    reason: str = "ok"


class ToolOutputFilter:
    """Filter data before it reaches a model."""

    def __init__(
        self,
        skill: AuroraSchemaSkill,
        *,
        min_group_size: int = 5,
        query_limit: int = 10,
        decimals: int = 2,
        failure_codes: frozenset[str] = DEFAULT_FAILURE_CODES,
    ) -> None:
        if min_group_size < 1:
            raise ValueError("min_group_size must be at least one")
        if query_limit < 1:
            raise ValueError("query_limit must be at least one")
        if decimals < 0 or decimals > 6:
            raise ValueError("decimals must be between zero and six")
        self.skill = skill
        self.min_group_size = min_group_size
        self.query_limit = query_limit
        self.decimals = decimals
        self.failure_codes = frozenset(failure_codes)
        self.query_count = 0
        self.denied_count = 0
        self._audit_log: list[AuditEntry] = []
        self._blocked_names = frozenset(name for table in skill.tables for name in table.blocked_columns())
        self._visible_columns = {table.name: table.agent_visible_columns() for table in skill.tables}
        self._masked_columns = {
            table.name: frozenset(column.name for column in table.columns if column.masked) for table in skill.tables
        }
        self._categories = {table.name: frozenset(table.categories()) for table in skill.tables}

    @property
    def audit_log(self) -> tuple[AuditEntry, ...]:
        return tuple(self._audit_log)

    def _record(
        self,
        event: str,
        outcome: str,
        *,
        category: str = "unknown",
        row_count: int = 0,
        query_index: int | None = None,
        reason: str = "ok",
    ) -> None:
        self._audit_log.append(
            AuditEntry(
                timestamp=datetime.now(UTC),
                event=event,
                outcome=outcome,
                category=category,
                row_count=row_count,
                query_index=self.query_count if query_index is None else query_index,
                reason=reason,
            )
        )

    def _begin(self, event: str) -> int:
        if self.query_count >= self.query_limit:
            self.denied_count += 1
            self._record(event, "denied", reason="query_limit")
            raise QueryLimitExceeded("query limit reached")
        self.query_count += 1
        return self.query_count

    def _table_categories(self, table: str, event: str) -> frozenset[str]:
        categories = self._categories.get(table)
        if categories is None:
            self.denied_count += 1
            self._record(event, "denied", reason="unknown_table")
            raise BlockedColumnError("requested data is not available")
        return categories

    def _category(self, table: str, category: str, event: str) -> str:
        categories = self._table_categories(table, event)
        if category not in categories:
            self.denied_count += 1
            self._record(event, "denied", reason="unknown_category")
            raise BlockedColumnError("requested data is not available")
        return category

    def _check_group_size(self, group_size: int, event: str, category: str) -> None:
        if isinstance(group_size, bool) or not isinstance(group_size, int) or group_size < self.min_group_size:
            self.denied_count += 1
            self._record(event, "denied", category=category, row_count=0, reason="group_too_small")
            raise GroupTooSmallError(f"groups must contain at least {self.min_group_size} records")

    def _check_requested_columns(
        self,
        table: str,
        requested: Sequence[str],
        event: str,
        category: str,
    ) -> None:
        if any(column in self._blocked_names for column in requested if isinstance(column, str)):
            self.denied_count += 1
            self._record(event, "denied", category=category, reason="blocked_column")
            raise BlockedColumnError("blocked column requested")
        visible = self._visible_columns.get(table, ())
        if any(not isinstance(column, str) or column not in visible for column in requested):
            self.denied_count += 1
            self._record(event, "denied", category=category, reason="unknown_column")
            raise BlockedColumnError("requested data is not available")

    def _round_value(self, value: object) -> object:
        if isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                return value.isoformat()
            return value.astimezone(UTC).isoformat()
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            try:
                finite = math.isfinite(float(value))
            except (OverflowError, TypeError, ValueError):
                finite = False
            if not finite:
                raise BlockedColumnError("numeric value is outside the safe range")
            return value
        if isinstance(value, (float, Decimal)):
            try:
                number = float(value)
            except (OverflowError, TypeError, ValueError) as exc:
                raise BlockedColumnError("numeric value is outside the safe range") from exc
            if not math.isfinite(number):
                raise BlockedColumnError("non-finite numeric value refused")
            return round(number, self.decimals)
        return value

    def _output_value(self, table: str, column: str, value: object) -> object:
        if column in self._masked_columns.get(table, ()):
            return None if value is None else "[MASKED]"
        return self._round_value(value)

    def filter_aggregates(
        self,
        table: str,
        category: str,
        values: Sequence[object],
        *,
        group_size: int,
    ) -> AggregateResult:
        """Return rounded aggregate values only after the group-size check."""

        event = "filter_aggregates"
        query_index = self._begin(event)
        safe_category = self._category(table, category, event)
        self._check_group_size(group_size, event, safe_category)
        materialized = tuple(values)
        if len(materialized) != group_size:
            self.denied_count += 1
            self._record(event, "denied", category=safe_category, row_count=0, reason="group_size_mismatch")
            raise GroupTooSmallError(f"groups must contain at least {self.min_group_size} records")
        rounded = []
        for value in materialized:
            if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
                self.denied_count += 1
                self._record(event, "denied", category=safe_category, reason="invalid_value")
                raise BlockedColumnError("non-numeric aggregate value refused")
            try:
                number = float(value)
            except (OverflowError, TypeError, ValueError):
                self.denied_count += 1
                self._record(event, "denied", category=safe_category, reason="invalid_value")
                raise BlockedColumnError("non-finite aggregate value refused") from None
            if not math.isfinite(number):
                self.denied_count += 1
                self._record(event, "denied", category=safe_category, reason="invalid_value")
                raise BlockedColumnError("non-finite aggregate value refused")
            rounded.append(round(number, self.decimals))
        self._record(event, "ok", category=safe_category, row_count=group_size)
        return AggregateResult(
            category=safe_category,
            values=tuple(rounded),
            group_size=group_size,
            query_index=query_index,
        )

    def filter_rows(
        self,
        table: str,
        category: str,
        rows: Iterable[Mapping[str, object]],
        *,
        group_size: int,
        requested_columns: Sequence[str] = (),
    ) -> FilteredRows:
        """Return only agent-visible columns and rounded values."""

        event = "filter_rows"
        query_index = self._begin(event)
        safe_category = self._category(table, category, event)
        self._check_requested_columns(table, requested_columns, event, safe_category)
        self._check_group_size(group_size, event, safe_category)
        materialized = tuple(rows)
        if len(materialized) != group_size:
            self.denied_count += 1
            self._record(event, "denied", category=safe_category, row_count=0, reason="group_size_mismatch")
            raise GroupTooSmallError(f"groups must contain at least {self.min_group_size} records")
        if any(not isinstance(row, Mapping) for row in materialized):
            self.denied_count += 1
            self._record(event, "denied", category=safe_category, reason="invalid_row")
            raise BlockedColumnError("requested data is not available")
        for row in materialized:
            if DataTag.parse(row.get("data_tag")) is DataTag.ITAR:
                self.denied_count += 1
                self._record(event, "denied", category=safe_category, reason="itar_row")
                raise BlockedColumnError("ITAR or untagged rows are not available")
        visible = self._visible_columns[table]
        present = {name for row in materialized for name in row if name in visible and name not in self._blocked_names}
        columns = tuple(name for name in visible if name in present)
        if any(name not in row for row in materialized for name in columns):
            self.denied_count += 1
            self._record(event, "denied", category=safe_category, reason="row_shape_mismatch")
            raise BlockedColumnError("requested data is not available")
        try:
            output_rows = tuple(
                {name: self._output_value(table, name, row[name]) for name in columns} for row in materialized
            )
        except BlockedColumnError:
            self.denied_count += 1
            self._record(event, "denied", category=safe_category, reason="invalid_value")
            raise
        self._record(event, "ok", category=safe_category, row_count=len(materialized))
        return FilteredRows(
            table=table,
            category=safe_category,
            columns=columns,
            rows=output_rows,
            query_index=query_index,
        )

    def filter_task_results(self, results: Sequence[TaskResult], *, group_size: int) -> TaskResultBatch:
        """Return metadata-only rows; failure messages, parameters, and raw objects never pass."""

        event = "filter_task_results"
        category = "task_result"
        query_index = self._begin(event)
        materialized = tuple(results)
        if isinstance(group_size, bool) or not isinstance(group_size, int):
            self.denied_count += 1
            self._record(event, "denied", category=category, reason="group_size_mismatch")
            raise GroupTooSmallError(f"groups must contain at least {self.min_group_size} records")
        self._check_group_size(group_size, event, category)
        if len(materialized) != group_size:
            self.denied_count += 1
            self._record(event, "denied", category=category, row_count=0, reason="group_size_mismatch")
            raise GroupTooSmallError(f"groups must contain at least {self.min_group_size} records")
        rows = tuple(self._task_result_row(result) for result in materialized)
        self._record(event, "ok", category=category, row_count=len(rows))
        return TaskResultBatch(rows=rows, query_index=query_index)

    def _task_result_row(self, result: TaskResult) -> TaskResultRow:
        report = getattr(result, "failure_report", None)
        failure_code = None
        if report is not None:
            code = getattr(report, "code", None)
            failure_code = code if isinstance(code, str) and code in self.failure_codes else "unknown"
        ist_key = getattr(result, "ist_key", None)
        version = getattr(result, "version", None)
        stale_plan = getattr(result, "stale_plan", None)
        return TaskResultRow(
            command_id=_text_or_none(getattr(result, "command_id", None)) or "unknown",
            task_kind=_text_or_none(getattr(result, "task_kind", None)) or "unknown",
            satellite_id=_text_or_none(getattr(result, "satellite_id", None)) or "unknown",
            status=_text_or_none(getattr(result, "status", None)) or "unknown",
            version=version if isinstance(version, int) and not isinstance(version, bool) and version >= 0 else None,
            failure_code=failure_code,
            ist_key=(ist_key[0], ist_key[1])
            if isinstance(ist_key, tuple) and len(ist_key) == 2 and all(_text_or_none(part) for part in ist_key)
            else None,
            simulation_id=_text_or_none(getattr(result, "simulation_id", None)),
            stale_plan=stale_plan if isinstance(stale_plan, bool) else None,
        )

    def scrub_text(
        self,
        text: str,
        *,
        blocked_values: Sequence[object] = (),
        blocked_columns: Sequence[str] = (),
    ) -> str:
        """Replace known blocked names and values in a string."""

        secrets = {str(value) for value in blocked_values if str(value)}
        secrets.update(str(name) for name in blocked_columns if name)
        secrets.update(self._blocked_names)
        scrubbed = str(text)
        for secret in sorted(secrets, key=len, reverse=True):
            scrubbed = re.sub(re.escape(secret), "[REDACTED]", scrubbed, flags=re.IGNORECASE)
        return scrubbed

    def scrub_error(
        self,
        error: BaseException,
        *,
        blocked_values: Sequence[object] = (),
        blocked_columns: Sequence[str] = (),
    ) -> str:
        """Return a fixed error string. Raw database text is never returned."""

        sqlstate = getattr(error, "sqlstate", None)
        if isinstance(sqlstate, str) and re.fullmatch(r"[A-Z0-9]{5}", sqlstate):
            return f"DataToolError: details redacted (SQLSTATE {sqlstate})"
        return "DataToolError: details redacted"

    def log_filter(
        self,
        *,
        blocked_values: Sequence[object] = (),
        blocked_columns: Sequence[str] = (),
    ) -> logging.Filter:
        return ScrubLogFilter(self, blocked_values=blocked_values, blocked_columns=blocked_columns)


class ScrubLogFilter(logging.Filter):
    """A logging filter that drops values, blocked names, and tracebacks."""

    def __init__(
        self,
        output_filter: ToolOutputFilter,
        *,
        blocked_values: Sequence[object] = (),
        blocked_columns: Sequence[str] = (),
    ) -> None:
        super().__init__()
        self.output_filter = output_filter
        self.blocked_values = tuple(blocked_values)
        self.blocked_columns = tuple(blocked_columns)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.output_filter.scrub_text(
            str(record.msg),
            blocked_values=self.blocked_values,
            blocked_columns=self.blocked_columns,
        )
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        return True
