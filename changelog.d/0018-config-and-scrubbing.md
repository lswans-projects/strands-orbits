# Configuration and scrubbing hardening

- Enforce `ORBITS_GROUND_STATION_MODE=sim`; non-simulated mode values fail closed.
- Scrub blocked names and values case-insensitively in tool output and logs.
- Add tests for Ground Station mode and case-insensitive scrubbing.
