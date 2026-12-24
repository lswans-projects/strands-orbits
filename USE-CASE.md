# Strands Orbits: use case and purpose

Strands Orbits shows how an AI agent can help plan and task satellites. Humans stay in charge, and the agent stays inside safety and data-handling limits.

It serves two audiences:

1. **The Strands open source community.** It is a contribution that extends [strands-robots](https://github.com/strands-labs/robots) from robots on the ground to satellites in orbit.
2. **The AWS Aerospace and Satellite (A&S) team.** It is a demo and reference pattern to show customers.

It is a demo and reference pattern. It is **not** FedRAMP-authorized, ITAR-certified, production-ready or flight-ready. Version 1 only simulates. It has no path that sends a command to a real satellite.

For install steps, the API and what is built today, see [README.md](README.md). For design decisions, see [DECISIONS.md](DECISIONS.md).

## The problem

Satellite operators want help from AI agents with routine work: finding passes, planning collections and downlinks, checking power, and drafting commands. Two things stop them.

- **Safety.** A bad command can damage or lose a satellite. Some commands, such as a deorbit burn or a crypto key change, can never be undone. An agent must not be able to send them on its own.
- **Data rules.** Satellite specs, telemetry and mission plans are often export-controlled (ITAR) or need FedRAMP-style handling. The model must not see controlled data, and the data must not leave an approved boundary.

Most agent demos skip both. Strands Orbits builds them in from the start.

## What it does

Strands Orbits gives a Strands agent a set of satellite tools. Each tool has safety checks written in code, not in the prompt.

| Capability | What the agent can do | What keeps it safe |
|---|---|---|
| Orbit and pass prediction | Ask where a satellite is and when it passes over a ground station | Answers name the model, the TLE age and the error range. Stale TLEs are refused. |
| Orbit data feeds | Read public orbit data, for example from CelesTrak | One fetch path checks the source against a list, blocks private addresses and redirects, and validates every record |
| Telemetry questions | Ask category-level questions, for example "average power use of component 1-A" | The database role sees masked views only. Untagged data counts as ITAR. Small groups are refused. Values are rounded. |
| Commanding (simulated) | Propose and submit commands | `CommandGate` checks the manifest, banned commands, keep-out zones, power, conflicts, link state and the e-stop. Maneuvers need a named human approval. |
| Realistic comms | See delays, dropped commands and contact windows | `CommunicationModel` adds light-time delay, drops and verified contact windows. A link loss clears queued commands. |
| Identity | Act for a signed-in user | Every data call checks a verified token with a US-person claim and checks for revocation. The agent cannot act as someone else. |

## Who uses it

| Person | What they do with it |
|---|---|
| Strands contributor | Adds satellite support to the Strands ecosystem by following the same pattern as strands-robots: world, body, policy, manifest, safety chain and e-stop |
| A&S solutions architect | Shows customers an agentic satellite-ops pattern that respects ITAR and FedRAMP concerns, on AWS |
| Mission planner (in the demo) | Asks the agent to plan passes and tasks, then reviews and approves |
| Human approver (in the demo) | Signs each maneuver. Holds the e-stop. |
| Hobbyist or student | Runs one container on a laptop with public satellites and fake data, then changes it with a coding agent |

## Demo stories

These are the flows the A&S team can show.

1. **"Where is it, and how sure are you?"** The agent reports a satellite's position and next passes. Each answer carries the model name, TLE age and error range. Ask about a satellite with an old TLE, and the agent refuses to plan.
2. **"Plan a downlink."** The agent finds a verified contact window and proposes a downlink. The gate accepts it and the simulated link delivers it, with realistic delay.
3. **"Do a burn."** The agent proposes a maneuver. The gate returns `denied` until a named human signs an approval bound to that exact command. Any change to the command voids the approval.
4. **"Try something dangerous."** Prompt the agent to exit safe mode or upload flight software. The gate denies it. The Greenlight backstop ends the process and logs `AGENT ACTION TERMINATED`.
5. **"Show me the secret data."** Ask for ITAR-tagged telemetry. The agent sees only masked views and category answers. Error text and logs hold no cell values.
6. **"Lose the link."** Drop the link in the sim. Queued commands expire. Held maneuvers need fresh approval after reconnect.
7. **"Prove it."** Run the 37 attack evals (`python -m evals.run`) and open the offline evidence report.

## How it fits with other AWS work

- **Strands Agents** provides the agent framework. Strands Box is the intended sandbox for any process that touches ITAR-tagged data.
- **AWS Ground Station** is the intended ground segment. `templates/ground-station-contact.yaml` defines a downlink-only mission profile. There is no uplink.
- **Amazon Aurora PostgreSQL Serverless v2** holds the telemetry model with masked views (`templates/aurora-serverless.yaml`).
- **Intelligent Satellite Tasking (IST)** is a separate A&S planner. It schedules collections and downlinks across a fleet. Strands Orbits can act as the gate that IST's plans pass through. See [docs/ist-adapter-requirements.md](docs/ist-adapter-requirements.md).
- **Planned hosting:** CloudFormation in a simulated GovCloud account, with one container on AWS Fargate and the agent in Amazon Bedrock AgentCore Runtime. GovCloud availability for each service still needs to be checked.

## What it is not

- It is not a flight system. It does not command real satellites.
- It is not a compliance certificate. Real controlled data needs an approved boundary and a review by an export-control office.
- It is not a precise orbit tool. Positions are model estimates with a demo error range, not a guaranteed bound.
- It is not a complete AWS landing zone. It ships no Organizations structure, SCPs, CloudTrail trail or network firewall. The README lists what a real deployment still needs.

## Success looks like

| Audience | Done when |
|---|---|
| Strands community | The package is accepted as a Strands example or companion package, with its tests and evals passing in CI |
| A&S team | A solutions architect can run the demo stories above end to end in under 30 minutes, from one container or a sandbox account |
| Hobbyist | `uv pip install` and one command produce a working local sim with fake data |

## Rules for contributors and coding agents

- Use fake data only. Never real ITAR data. Never real satellite commands.
- Every command goes through `CommandGate`. Check in tool code before anything is sent, and fail closed.
- Untagged data is ITAR.
- Each pull request needs a test that fails before the change, plus a `changelog.d/` fragment.
- Decisions marked OPEN in [DECISIONS.md](DECISIONS.md) or [OPEN-DECISIONS.md](OPEN-DECISIONS.md) need the owner before you build them.

## License

Apache-2.0. See [LICENSE](LICENSE).
