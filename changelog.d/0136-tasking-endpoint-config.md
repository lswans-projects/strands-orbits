### Added

- Add `TaskingEndpointConfig` and `TaskingEndpointError` for validating a future tasking API endpoint: https only, no credentials, query, fragment, or non-default port, allowlisted host, globally routable addresses only (the same check the feed path uses), and a `us-` region when `us_only` is set. Nothing connects to it; `SimulatedTaskingAPI.adapt` does not use it.
- Add `ORBITS_TASKING_ENDPOINT_URL`, `ORBITS_TASKING_ENDPOINT_REGION`, `ORBITS_TASKING_ALLOWED_HOSTS`, and `ORBITS_TASKING_US_ONLY` to `OrbitsConfig`. Setting any of them requires the URL, region, and at least one allowed host. `ORBITS_GROUND_STATION_MODE` stays `sim`.
