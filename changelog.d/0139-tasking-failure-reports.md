### Added

- Add `FailureReport` with a demo `FAILURE_CODES` list (the spacecraft operator owns the real list, D56) and `FAILURE_STAGES`. Messages pass `sanitize_failure_text`, which strips control characters, redacts instruction-like text, and caps length at 200 characters.
- Add `Confirmed` and `Failed` outcomes and `SimulatedTaskingAPI.outcome()`, plus an injectable `clock`. `Confirmed` requires the simulated service to have run the command (D52).

### Changed

- `SimulatedTaskingAPI.adapt` now maps service `stale` to `expired`, `dropped` to `failed` with a retryable `uplink` failure report, `no_contact` to `held`, and `duplicate` to `denied`. Gate `executed` without the service execution flag now raises `UnmappedGateResult`. Unmapped-status errors no longer echo the status or reason. The adapter still sends nothing.
