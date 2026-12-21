### Added

- `strands-orbits setup` now sets up AWS for the live features. It asks for an AWS profile, checks it with STS, picks a Ground Station mission profile (it lists yours), then saves the Region, receiver, scheduler role and Greenlight settings to `~/.config/strands-orbits/aws.toml` (mode 0600, no credentials). No more exported environment variables. Shell variables still win.
- Live Ground Station tasking is blocked, with a clear message, until the profile works and the settings are complete. Simulation and the free features keep working without AWS. A new `setup` skill (`strands-orbits skill show setup`) guides agents through the same steps.
- New flags for scripted setup: `--aws-profile`, `--region`, `--mission-profile-arn`, `--receiver-instance-id`, `--scheduler-role-arn`, `--gateway-url`, `--grants-table`, and others.
