# Receiver readiness gate for Ground Station contacts

- `strands-orbits managed-demod verify` runs a toggle test with the approver's profile: start the receiver, wait for SSM-online, confirm the `groundstation-frame-capture` service is active, stop it. A full pass writes a 24-hour proof to the grants table. The agent profile cannot write it.
- `check_authorization` and `reserve_contact` refuse without a fresh proof (`receiver_ready: false`). `REQUIRE_MANAGED_DEMOD=false` turns this off.
- Contacts need 40 minutes of notice. The "start the receiver now" shortcut is gone.
- `reserve_contact` also schedules a health check 10 minutes before the contact. The scheduler runs the tool Lambda, which cancels the contact if the receiver is not running and SSM-online.
- The Greenlight template adds `HealthCheckSchedulerRole`, `ec2:DescribeInstances` and a scoped `iam:PassRole`.
