### Added

- `ToolOutputFilter` with category-scoped results, rounded values, minimum group size, and per-session query limits.
- Fixed-shape audit entries and a logging filter that scrubs blocked column names and values.
- Acceptance tests for C5, C7, and C8.

### Security

- Small groups and repeated narrow queries are refused.
- Blocked columns are never listed or returned. Tool errors return fixed redacted text.
