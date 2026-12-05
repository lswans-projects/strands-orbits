### Added

- `Simulation`, `Satellite`, `Policy`, `TLE`, and backend interfaces for simulated satellite tasking.
- sgp4 and Skyfield backends, plus an optional Basilisk point-mass backend.
- TLE age refusal, model/age/error metadata on every position answer, cross-model anomaly checks, and elevation-masked pass search with short-pass protection.

### Security

- Position and planning calls fail closed on stale TLEs. No real-satellite command path exists.
