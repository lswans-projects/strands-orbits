# Choosing features

A fresh install is free and local. It simulates satellites and runs the Strands tools on your computer.
It creates no cloud resource and makes no AWS call.
Basilisk and AWS access are on by default. They are free, and "on" only means the switch is set: install their packages with `pip install 'strands-orbits[basilisk,aws]'`. A paid feature is never on by default.

```
pip install strands-orbits
strands-orbits features      # what is on, what each costs, what is missing
strands-orbits setup         # choose what to turn on (asks one question per feature)
```

| Feature | Default | Cost | Extra to install |
|---|---|---|---|
| Simulation | on, always | free | none |
| Basilisk simulator | on | free | `basilisk` |
| Highway buffers | off | free (calls the public Overpass service) | `geo` |
| AWS access | on | free (your credentials, creates nothing) | `aws` |
| Live Ground Station tasking | off | AWS bills each reserved contact | `aws` |
| Greenlight guard (preview) | off | AgentCore Gateway, Lambda, DynamoDB, CloudWatch while deployed | `aws` |

## The first-run wizard

`pip install` cannot ask questions, so the choice happens the first time you run any command in a terminal.
Type `strands-orbits` and answer one yes/no question per feature. Press Enter to keep the default.

- It asks once. Your answers are saved, and `strands-orbits setup` changes them later.
- It never asks in scripts, pipes or CI, or for `--json` output. Set `ORBITS_NO_PROMPT=1` to switch it off.
- Press Ctrl-D to skip it. Nothing is saved, and it asks again next time.

## Rules

- `setup` writes one small file (`~/.config/strands-orbits/features.toml`, or `$ORBITS_CONFIG_DIR`). It installs nothing and calls no cloud API. It prints the `pip install` line for any missing extra.
- Turning a feature on sets a switch only. Anything that deploys cloud resources is a separate command you run on purpose, and it is documented next to its cost.
- A feature that needs another one turns it on and tells you.
- Environment variables always win over the file. `ORBITS_GS_LIVE=false` turns live tasking off for one run.
- Real reservations still need the one-time code you type on the terminal.
- Non-interactive: `strands-orbits setup --enable geo --disable basilisk --yes`.

## Greenlight guard

Turning it on only sets a switch. Until you deploy the Gateway yourself ([docs/greenlight-setup.md](greenlight-setup.md)),
the agent refuses to start. It never falls back to a direct reserve. The deploy is plain AWS CLI commands plus one
CloudFormation template, and the doc ends with the matching clean-up.
