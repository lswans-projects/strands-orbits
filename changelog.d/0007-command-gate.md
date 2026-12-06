### Added

- Simulated command gate with per-satellite manifests, parameter limits, human approvals, command IDs, expiry, conflict holds, and a second service-side receipt check.
- Always-banned command policy, keep-out checks, power and payload checks, link-loss handling, and e-stop with named-human clearance.
- Local Greenlight process hook that kills an owned process and logs `AGENT ACTION TERMINATED` plus observable decisions.
- Acceptance tests for E1-E11.

### Security

- No real-satellite command path exists. Direct command-service access is denied.
- Banned commands are denied before send. Greenlight is the local backstop.
- Human approvals are HMAC-signed and invalidated on link loss or e-stop.
