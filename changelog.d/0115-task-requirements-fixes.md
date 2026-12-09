# Task requirements fixes

### Changed

- Track `docs/task-requirements.md` in git.
- Renumber the task-requirements open decisions from OD-016 to OD-021 to OD-050 to OD-055 so they do not
  collide with `OPEN-DECISIONS.md`.
- Add `queued` to the task results.
- Replace the `TaskingAPI.submit` step with an adapter over `SimulatedCommandService`.

### Added

- `tests/test_open_decisions.py` checks that OD IDs are unique.
