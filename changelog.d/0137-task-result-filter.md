### Added

- Add `TaskResult.as_dict()`, which includes `failure_report` only through its own `as_dict()` and never copies raw report attributes.
- Add `ToolOutputFilter.filter_task_results()`, `TaskResultRow`, and `TaskResultBatch`: metadata-only task results under the existing group-size and query-budget limits. Failure codes outside the new `failure_codes` allowlist become `"unknown"`; failure messages, task parameters, and raw objects are never copied.
