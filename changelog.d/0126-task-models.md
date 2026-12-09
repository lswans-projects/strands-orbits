### Added

- Add the `Task` base class and `ChargeSat` example: frozen, validated parameters, a stable digest, and a manifest check.
- Add `SatelliteStatus` and `SatelliteStatusStore`: unknown until confirmed, with `apply_confirmed` as the only versioned write path.
- Add an optional timezone-aware `Task.expires_at`, normalized to UTC and included in the stable digest.
