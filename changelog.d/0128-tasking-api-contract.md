### Added

- Add `TaskResult` and `TASK_RESULT_STATUSES`: a validated, frozen result for a task attempt.
- Add the `TaskingAPI` protocol and `SimulatedTaskingAPI`, which map `executed`, `queued`, `held`, and `denied` gate results to `TaskResult` without calling the command service. Other gate statuses raise `UnmappedGateResult` until OD-055 decides them.
