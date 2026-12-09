### Added

- Add tasking security evals S1-S7 (`tests/test_tasking_security_evals.py`) and map them into the Strands Evals harness, which now runs 44 cases. S7 runs a failure report through `ToolOutputFilter.filter_task_results` and checks that only `failure_code` survives.
- Fix the unique eval ID count assertion in `tests/test_strands_evals_mapping.py` from 37 to 44 to account for S1-S7.
