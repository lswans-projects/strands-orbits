# Choosing features

A fresh install is free and local. It simulates satellites and runs the Strands tools on your computer.
It creates no cloud resource and makes no AWS call.

```
pip install strands-orbits
strands-orbits features      # what is on, what each costs, what is missing
strands-orbits setup         # choose what to turn on (asks one question per feature)
```

| Feature | Default | Cost | Extra to install |
|---|---|---|---|
| Simulation | on, always | free | none |
| Basilisk simulator | off | free | `basilisk` |
| Highway buffers | off | free (calls the public Overpass service) | `geo` |
| AWS access | off | free (your credentials, creates nothing) | `aws` |
| Live Ground Station tasking | off | AWS bills each reserved contact | `aws` |
| Greenlight guard (preview) | not shipped yet | AgentCore Gateway, Lambda, CloudWatch while deployed | `aws` |

## Rules

- `setup` writes one small file (`~/.config/strands-orbits/features.toml`, or `$ORBITS_CONFIG_DIR`). It installs nothing and calls no cloud API. It prints the `pip install` line for any missing extra.
- Turning a feature on sets a switch only. Anything that deploys cloud resources is a separate command you run on purpose, and it is documented next to its cost.
- A feature that needs another one turns it on and tells you.
- Environment variables always win over the file. `ORBITS_GS_LIVE=false` turns live tasking off for one run.
- Real reservations still need the one-time code you type on the terminal.
- Non-interactive: `strands-orbits setup --enable geo --disable basilisk --yes`.
