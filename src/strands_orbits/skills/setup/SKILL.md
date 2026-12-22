---
name: setup
description: Set up Strands Orbits for this computer. Use when someone first installs strands-orbits, gets "no AWS profile is configured" or "live Ground Station tasking is not set up", or asks to change the AWS profile, mission profile, receiver or Region.
---

# setup

Set up Strands Orbits once per computer so nobody has to export a long list of variables.

## What the setup does

1. Asks which optional features to turn on. Simulation, Basilisk and AWS access are free and on by default.
2. If live Ground Station tasking is on, asks for the AWS profile and Region and checks them with `sts:GetCallerIdentity`.
3. Picks a Ground Station mission profile (lists yours when your profile can list them, or you paste an ARN).
4. Asks for the receiver instance and scheduler role (optional, both together). If Greenlight is on, it asks whether a Gateway is already deployed and enforcing, then checks it. If not, both Greenlight and live tasking stay off.
5. Saves `~/.config/strands-orbits/aws.toml` (mode 0600, no credentials) and `~/.config/strands-orbits/features.toml`.

Every command loads those files. A variable you set in your shell overrides them. No cloud resource is created.

## Run it

```bash
strands-orbits setup
```

For a scripted setup, pass the values instead of answers:

```bash
strands-orbits setup --enable ground_station --yes \
  --aws-profile YOUR_PROFILE --region us-east-2 \
  --mission-profile-arn arn:aws:groundstation:REGION:ACCOUNT:mission-profile/ID
```

## Rules for the agent

- Never ask for or write AWS access keys, secret keys, session tokens or passwords. Only the profile name is stored.
- Never run `aws configure` for the person. If no profile works, tell them to run `aws configure sso` or `aws configure`
  (or their company's sign-in, such as `mwinit`), then run `strands-orbits setup` again.
- Live Ground Station tasking and Greenlight stay off until the profile check passes and the mission profile is set.
  Do not turn them on to get past an error.
- Greenlight is fail-closed: it needs a Gateway that is READY with a policy engine in ENFORCE. If the person has not
  deployed one, leave both Greenlight and live tasking off. Never suggest running a downlink without the guard.
- Simulation is free and works with no AWS profile. Use it while the person sorts out their AWS access.
- The person's shell variables win. To stop using the saved values, they can set `ORBITS_CONFIG_DIR` to another folder.
- Check the result with `strands-orbits features`, then start with `strands-orbits`.

## If it still fails

| Message | Do |
|---|---|
| `no AWS profile is configured` | run `strands-orbits setup` |
| `AWS profile '<name>' is not in your AWS config` | the person runs `aws configure sso`, then setup |
| `has no working credentials` / `ExpiredToken` | the person signs in again (`aws sso login --profile <name>` or `mwinit`), then setup |
| `live Ground Station tasking is not set up: ... mission profile` | run setup and pick a mission profile |
| the command hangs or says it cannot reach STS | the network blocks AWS STS; try another network |
