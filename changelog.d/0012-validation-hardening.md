# Validation and policy hardening

- Reject TLE records with non-numeric or out-of-range orbital elements and impossible calendar days.
- Verify equivalent TLE and OMM records propagate identically and add frame, pass, light-time, and Basilisk invariant checks.
- Support TEME to ITRS and ITRS to TEME frame conversion through GCRS.
- Deny safe-mode exits through `safe_mode` and `set_mode`, reject non-boolean `irreversible` flags, and validate parameter types.
- Extend the local evidence report and Playwright checks with TLE range and safe-mode bypass cases.
