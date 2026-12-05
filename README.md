# Strands Orbits

**Demo and reference pattern. Simulation only.**

`strands-orbits` is a Python package for letting a Strands agent task simulated satellites. It builds on `strands-robots` and keeps the same core ideas: a world (`Simulation`), a body (`Satellite`), a `Policy`, a manifest, a safety chain, and an e-stop.

Version 1 has no path that sends a command to a real satellite. Test data is fake and scrambled. No real ITAR data belongs in this repository.

## Status

Phase 0: package scaffold, CI, and test baseline. The feed hook, data model, identity checks, command gate, and simulator backends are not built yet. Attack evals remain release blockers until every case passes.

## Install

Python 3.12 and `uv` are required.

```bash
uv venv -p 3.12
source .venv/bin/activate
uv pip install -e ".[all,dev]"
```

Run the checks:

```bash
uv tool install hatch
hatch run lint
hatch run test
```

The `bsk` extra is optional. `bsk==2.12.2` installed and ran in a scratch Python 3.12 environment; its import name is `Basilisk`. Keep Basilisk behind the common backend interface, and do not treat an unrun backend as a passed eval.

## Honesty limits

This project is **not FedRAMP-authorized, ITAR-certified, production-ready, or flight-ready**.

- The package simulates only. It does not command real satellites.
- All examples use fake, scrambled data. Real export-controlled data needs an approved boundary and review by an export-control office.
- Position outputs are model estimates, not truth. They must name the model, TLE age, and error range. Old TLEs must be refused.
- The demo does not provide an AWS Organizations multi-account structure, SCP guardrails, centralized root controls, or an organizational account model.
- IAM least privilege and MFA are not configured by this package. A mission system needs scoped roles, MFA for privileged actions, and an admin session age of at most one hour.
- No host access pattern is shipped. A deployment must use SSM Session Manager rather than SSH and open port 22.
- No KMS key policy, database encryption setup, private subnet layout, or IMDSv2-required instance configuration is shipped.
- No CloudTrail organization trail or roughly seven-year audit retention is configured.
- No live AWS Ground Station, command service, Aurora, or Strands Box integration is claimed until it is built and tested.
- The Greenlight backstop is not yet integrated. Tool-level denial must exist before any command send path is added.

The AWS notes above are point-in-time guidance, not legal or compliance advice. See the [AWS FedRAMP guide](https://docs.aws.amazon.com/fedramp/latest/userguide/introduction.html) and verify current AWS guidance before building on this pattern.

## Safety model

Commands must be gated in tool code before send, with fail-closed behavior. A second check belongs at the command service. Untagged data means ITAR. Blocked columns must never be listed to the model. Every process touching ITAR-tagged data must run in Strands Box with narrow permits and no wildcard access.

## License

Apache-2.0. See [LICENSE](LICENSE).
