# Choosing features

A fresh install starts with local simulation. Basilisk and AWS access are on by default. They are free, and
"on" only means the switch is set: install their packages with `pip install 'strands-orbits[basilisk,aws]'`.

**EC2 managed demodulation is also on by default and deploys during setup.** It creates a billable EC2 receiver,
Elastic IP, S3 bucket, Lambda functions, and Ground Station configuration. Turn it off before setup if you do not
want that. Other paid features stay off until you turn them on.

```
pip install strands-orbits
strands-orbits features      # what is on, what each costs, what is missing
strands-orbits setup         # choose what to turn on (asks one question per feature)
```

| Feature | Default | Cost | Extra to install |
|---|---|---|---|
| Simulation | on, always | free | none |
| Basilisk simulator | on | free | `basilisk` |
| AWS access | on | free (your credentials, creates nothing) | `aws` |
| Live Ground Station tasking | off | AWS bills each reserved contact | `aws` |
| EC2 managed demodulation | **on; deploys in setup** | EC2, Elastic IP, S3, Lambda and Ground Station while deployed | `aws` |
| Greenlight guard (preview) | off | AgentCore Gateway, Lambda, DynamoDB, CloudWatch while deployed | `aws` |

## Set up AWS once

`strands-orbits setup` asks for your AWS profile and checks it with STS. It then saves the Region, mission
profile, receiver and any Greenlight settings. No credential is saved. When EC2 managed demodulation is on, setup
also creates or reuses its CloudFormation stack and S3 bucket, then saves the new mission profile ARN.

- Settings: `~/.config/strands-orbits/aws.toml` (mode 0600). Feature choices: `features.toml` beside it.
- Managed demod deployment: `~/.config/strands-orbits/managed-demod.toml` records its stack and outputs.
- Live Ground Station tasking stays off until that profile works and a mission profile is set. A command that
  needs it stops with `Run: strands-orbits setup` instead of an AWS error.
- Greenlight is fail-closed. If you turn it on, setup also needs a Gateway URL and grants table, and it checks the
  Gateway: status `READY`, a policy engine, and mode `ENFORCE`. If any of that is missing, both Greenlight and live
  Ground Station tasking stay off. It never falls back to an unguarded downlink. Run setup again after you deploy
  the Gateway (`docs/greenlight-setup.md`).
- Simulation and the other free features need no AWS profile.
- Variables you set in your shell win over the saved settings. Use `ORBITS_CONFIG_DIR` to keep a separate set.
- Scripted setup: `strands-orbits setup --enable ground_station --yes --aws-profile NAME --mission-profile-arn ARN`.
  This also deploys managed demod because it is on by default. Add `--no-deploy-managed-demod` to skip it.
  Without a working profile this returns 2 and leaves live tasking off.
- An agent can follow the bundled `setup` skill: `strands-orbits skill show setup`.

## The first-run wizard

`pip install` cannot ask questions, so the choice happens the first time you run any command in a terminal.
Type `strands-orbits` and answer one yes/no question per feature. Press Enter to keep the default.

- It asks once. Your answers are saved, and `strands-orbits setup` changes them later.
- It never asks in scripts, pipes or CI, or for `--json` output. Set `ORBITS_NO_PROMPT=1` to switch it off.
- Press Ctrl-D to skip it. Nothing is saved, and it asks again next time.

## Rules

- `setup` writes the feature choices (`features.toml`) and, for live tasking, `aws.toml` beside it. It installs nothing.
- EC2 managed demodulation is on by default and deploys during setup. Use `--no-deploy-managed-demod` to skip it,
  or run `strands-orbits managed-demod deploy` later. An existing stack is reused unless you pass `--update`.
- Other paid features are off by default. Turning one on sets a switch only. Anything that deploys cloud resources
  is a separate command you run on purpose, and it is documented next to its cost.
- A feature that needs another one turns it on and tells you.
- Environment variables always win over the file. `ORBITS_GS_LIVE=false` turns live tasking off for one run.
- Real reservations still need the one-time code you type on the terminal.
- Non-interactive: `strands-orbits setup --enable geo --disable basilisk --yes`.

## Greenlight guard

Turning it on only sets a switch. Until you deploy the Gateway yourself ([docs/greenlight-setup.md](greenlight-setup.md)),
the agent refuses to start. It never falls back to a direct reserve. The deploy is plain AWS CLI commands plus one
CloudFormation template, and the doc ends with the matching clean-up.
