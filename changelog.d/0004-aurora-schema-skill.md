### Added

- Aurora-compatible schema skill with category-based tables, DBA-owned tag columns, masked views, and agent-only view access.
- Name linter for table, column, role, and category identifiers.
- `DataTag` inheritance where missing or unknown tags fail closed to `ITAR`.
- Embedded PostgreSQL tests for C1-C4 and C6, plus an optional Aurora branch test path.

### Security

- The agent role cannot read blocked or ITAR-tagged columns, write tag columns, or read ITAR rows.
- Untagged inserts default to `ITAR`. ITAR and blocked columns are absent from the agent view.
