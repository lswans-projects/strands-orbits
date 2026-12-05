### Added

- Strict TLE and OMM feed parsing with record, byte, name, and field limits.
- Recognized-source registry, no-redirect fetch, DNS private-address blocking, and pinned-address HTTPS transport.
- Validated local feed store, local egress drop log, and IMDSv2-only metadata client.

### Security

- Feed text is data, never instructions. Rejected feeds produce no records and invoke no sink or tool.
- A1-A5 and B1-B5 have local acceptance tests. The local egress guard is not a substitute for a deployed firewall and flow logs.
