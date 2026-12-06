### Added

- Simulated light-time, processing delay, contact windows, seeded drops, and delivery queues.
- Queue expiry at command expiry, link-loss handling, and delivery records.
- Local eval status document mapping A-F cases to tests and deployment gaps.

### Security

- Unverified contact windows are not used. Commands that would arrive after expiry are dropped.
- Simulated delivery still has no real-satellite path.
