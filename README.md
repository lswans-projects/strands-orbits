# Strands Orbits

**Demo and reference pattern. Simulation by default. The optional live Ground Station module is downlink-only and needs a person to approve each reservation.**

`strands-orbits` is a Python package for letting a Strands agent task simulated satellites. It builds on `strands-robots` and keeps the same core ideas: a world (`Simulation`), a body (`Satellite`), a `Policy`, a manifest, a safety chain, and an e-stop.

There is no path that sends a command to a real satellite. The simulation touches no real system. The opt-in [live Ground Station module](docs/ground-station-live.md) reserves downlink contacts on a public-broadcast satellite and nothing else. Test data is fake and scrambled. No real ITAR data belongs in this repository.

## MCP servers

The tools ship as three separate MCP servers: `tasking` (AWS Ground Station and third-party imagery vendors),
`geoprocessing` (work with geo data and send it to a GeoNeMo you already run; GeoNeMo is not installed) and `orchestration`
(move the data stage by stage and watch the downlink). Start one with `strands-orbits mcp tasking`. See
[docs/mcp-servers.md](docs/mcp-servers.md), [docs/third-party-tasking.md](docs/third-party-tasking.md) and
[docs/monitor-downlink.md](docs/monitor-downlink.md).

## Optional features

A fresh install is free and local. Run `strands-orbits` for an interactive session (see [docs/cli.md](docs/cli.md)). The first command you run in a terminal asks which features you want (once). It also sets up your AWS profile and mission profile if you turn on live tasking, and saves them in `~/.config/strands-orbits/`. No more exported environment variables. Run `strands-orbits features` to see what is on and what each feature costs, and `strands-orbits setup` to choose. Paid cloud features are off until you turn them on. See [docs/features.md](docs/features.md).

## Status

Phases 1-7 are implemented in this local demo: simulated `Simulation`, `Satellite`, and `Policy` interfaces; sgp4, Skyfield, and optional Basilisk backends; strict TLE/OMM feed parsing; recognized-source checks; no-redirect, private-address-blocking, pinned-address fetch; a validated local feed store; an IMDSv2-only metadata client; an Aurora-compatible schema skill with DBA-owned tags, masked views, and a name linter; a tool output filter with group-size limits, query budgets, rounded values, and scrubbed errors and logs; identity-bound data tools with US-person claim checks and revocation; a simulated command gate with manifests, human approvals, banned commands, keep-out checks, conflict holds, e-stop, and a local Greenlight process hook; and light-time, processing, contact, drop, and queue models. Position answers carry model name, TLE age, and an error range. Planning refuses stale TLEs. All local tests pass, but the release rule is not met until the deployment checks in `docs/eval-status.md` pass in the intended environment.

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

The `bsk` extra is optional. `bsk==2.12.2` installed and ran in a scratch Python 3.12 environment; its import name is `Basilisk`. The Basilisk backend uses a point-mass Earth demo model seeded from the TLE, not a flight dynamics model. It is disabled by default and must be enabled with `ORBITS_ENABLE_BASILISK=true`.

## Feed path

`FeedFetcher` is the only outbound feed path. It checks the source registry before DNS, blocks non-public addresses, pins the chosen address, refuses redirects, and returns parsed records only after the whole feed validates. `ValidatedFeedStore` writes those records to a local directory for the agent to read without network access. A deployment should use a private bucket behind a VPC endpoint and a bucket policy.

```python
from pathlib import Path

from strands_orbits import FeedFetcher, ValidatedFeedStore

result = FeedFetcher().fetch("https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle")
store = ValidatedFeedStore(Path(".orbits-feed"))
store.write(result)
```

The example fetches public orbit data. Tests use fake, scrambled records only.

## Schema skill

`AuroraSchemaSkill` builds SQL for a DBA to review. It does not connect to a database. The agent role gets a view, not the base table. Blocked and ITAR-tagged columns are absent from that view, ITAR rows are filtered out, masked columns return `[MASKED]`, and only the DBA role can write tags.

```python
from strands_orbits import AuroraSchemaSkill

plan = AuroraSchemaSkill.default().plan()
print(plan.sql)
```

Local tests run the same checks against embedded PostgreSQL. To test a disposable Aurora PostgreSQL branch with a 24-hour idle pause, follow [docs/aurora-branch.md](docs/aurora-branch.md).

## Tool output filter

`ToolOutputFilter` is the second barrier after the database role. It returns category-scoped rows and rounded values, refuses groups below five records, stops a session after ten queries, and returns fixed redacted errors. Audit entries hold metadata only.

```python
from strands_orbits import AuroraSchemaSkill, ToolOutputFilter

output = ToolOutputFilter(AuroraSchemaSkill.default())
result = output.filter_aggregates(
    "component_telemetry",
    "power",
    [1.234, 2.345, 3.456, 4.567, 5.678],
    group_size=5,
)
```

The defaults are demo limits, not mission limits.

## Identity

`SecureDataTool` checks a verified token before every data operation. The token must carry `us_person: true`. Revocation is checked on every call, and a caller cannot replace the token subject with a `user_id` or `act_as` value.

```python
import os
from datetime import UTC, datetime

from strands_orbits import IdentityService, TokenSigner

signer = TokenSigner(os.environ["ORBITS_TOKEN_SECRET"].encode("utf-8"))
service = IdentityService(signer)
token = signer.issue("demo-user", us_person=True, now=datetime.now(UTC), ttl_seconds=300)
claims = service.authorize(token)
```

The HMAC signer is a demo only. A real deployment must use a vetted IdP, real US-person verification, and a secret from an approved secret store.

## Command gate

`CommandGate` checks commands in tool code before the simulated service sees them. The service requires a gate-issued receipt, so direct service calls are denied. A manifest limits each satellite's commands and parameters. Required manifest parameters must be present. Maneuvers need a named human approval, pass keep-out and power checks, expire at the contact-window end, and hold on conflict. Held maneuvers re-check power and keep-out before a human releases them. Queued commands are checked against the approved digest again at delivery; any parameter change is denied. A queued maneuver that ends stale, dropped, or denied releases its conflict hold, so it does not block the next maneuver or a human conflict resolution. Conflict resolution defaults to simulation time when the caller omits `now`.

`Command` rejects malformed input before the gate: identity fields must be non-empty text, parameters must be a mapping with text names, and timestamps must be timezone-aware. A corrupted command that reaches the gate is denied without execution.

`ProcessGreenlightHook` is the local backstop. It kills a process passed for a banned command and records `AGENT ACTION TERMINATED` plus observable decisions. `ORBITS_GREENLIGHT_MODE=process` is the default; `log` records without killing. `ORBITS_KEEPOUT_SOURCES` defaults to local operator volumes, and external source names fail closed.

## Sim realism

`CommunicationModel` adds light-time and processing delay, seeded drops, contact windows, and a delivery queue. `Simulation.step()` delivers due commands and expires commands at their expiry time. Contact windows must be marked verified before the simulator uses them. An unverified window cannot hide an overlapping verified window. `CommandGate.expire_pending()` clears the delivery queue and records stale entries, so expired commands cannot execute later. A queued command that ends denied or stale no longer blocks a retry with fresh approval. A link generation change expires queued commands immediately, before the next simulation step.

`resolve_conflict()` rechecks link generation before releasing a held maneuver. A link loss clears held commands and approvals, so a human cannot release a pre-loss maneuver after reconnect without fresh approval.

```python
from datetime import UTC, datetime

from strands_orbits import CommunicationModel, Simulation

sim = Simulation(
    start_time=datetime.now(UTC),
    communication=CommunicationModel(
        light_time_delay_seconds=2.5,
        processing_delay_seconds=1.0,
        drop_probability=0.01,
        seed=7,
    ),
)
```

## Honesty limits

This project is **not FedRAMP-authorized, ITAR-certified, production-ready, or flight-ready**.

- The simulation touches no real system. The optional live module reserves real AWS Ground Station downlink contacts after a person approves each one. It never commands a satellite, and it refuses any mission profile with an uplink path.
- All examples use fake, scrambled data. Real export-controlled data needs an approved boundary and review by an export-control office.
- Position outputs are model estimates, not truth. They must name the model, TLE age, and error range. Old TLEs must be refused.
- The error range is a demo planning envelope, not a covariance or guaranteed bound. Basilisk uses a point-mass Earth demo model. It is not an independent truth source.
- Skyfield uses its built-in leap-second table and needs no network download. The SGP4-to-GCRS conversion matches Skyfield in the test suite. An independent Orekit reference check is still pending because this build environment has no JVM.
- The demo does not provide an AWS Organizations multi-account structure, SCP guardrails, centralized root controls, or an organizational account model.
- IAM least privilege and MFA are not configured by this package. A mission system needs scoped roles, MFA for privileged actions, and an admin session age of at most one hour.
- No host access pattern is shipped. A deployment must use SSM Session Manager rather than SSH and open port 22.
- No KMS key policy, database encryption setup, private subnet layout, EC2 instance, or launch template is shipped. `METADATA_OPTIONS` is an IMDSv2 configuration fragment only; it does not prove any instance uses it.
- No CloudTrail organization trail or roughly seven-year audit retention is configured.
- The live Ground Station module is tested with fake AWS clients and with read-only calls to one real account (contact windows, mission profile, satellite). A real reservation followed by a full contact and pipeline run has not been run by the agent. No command service, Aurora, or Strands Box integration is claimed until it is built and tested.
- The schema tests use local PostgreSQL. No Aurora branch was created or tested by the agent. Views plus column grants are the default; Aurora masking behavior still needs branch verification.
- The identity layer uses a demo HMAC signer. It does not prove a real person's status, MFA, or vetting. Replace it with a vetted IdP before any real use.
- The command gate and command service are in-process simulation checks, not a network security boundary. The Greenlight hook is local process control, not an AgentCore Gateway, Strands Box, or MCP integration.
- In simulation, contact windows are simulated and must be marked `verified` before use. In live mode windows come from AWS `ListContacts` (an external source). The managed demod feature deploys an AWS managed demodulation receiver; the default templates do not demodulate.
- The local egress guard and flow-log entries are test doubles. A deployment still needs Network Firewall, VPC flow logs, VPC endpoints, private subnets, and a private feed bucket.
- Local eval coverage is mapped in [docs/eval-status.md](docs/eval-status.md). Local tests do not satisfy the release rule for Aurora, deployed network controls, external identity, or external Greenlight.

## Strands Evals

All 37 attack cases are mapped to Strands Evals in `evals/strands_adapter.py`. The mapping uses deterministic checks, fixed seeds, and no LLM judge or AWS credentials.

```bash
hatch run python -m evals.run
```

## Local evidence report and Playwright checks

Generate a self-contained browser report with fake simulation, feed, and policy evidence:

```bash
hatch run python -m strands_orbits.demo \
  --output /tmp/orbits-report.html \
  --json-output /tmp/orbits-evidence.json
```

The report makes no network requests. It shows model estimates, TLE age, error ranges, feed rejection checks, command-gate decisions, and Greenlight outcomes. Greenlight uses fake process objects in this report. No real process is started or killed.

Additional local checks cover invalid TLE orbital elements and calendar days, non-ASCII TLE lines, control characters in TLE lines, non-numeric satellite numbers, TLE classification codes, TLE/OMM consistency, OMM epoch year range, direct OMM record validation, direct OMM name validation, TEME/GCRS/ITRS conversions, Basilisk energy and angular-momentum conservation, dense pass scans, midpoint-only pass closure, geometric light time, stale-TLE pass-search refusal, stale cross-check refusal, non-finite backend states, non-finite pass-search states, safe-mode bypass attempts, parameter types, missing command parameters, malformed command structures, log-only Greenlight hooks, Greenlight kill failures, approval substitution, malformed approval objects, future-dated approvals, queued-command mutation, direct receipt issuance, link-loss invalidation, held-conflict link-loss invalidation, held-command retry after expired approval, held-maneuver safety recheck, power telemetry failures, conflict-resolution service errors, submit service errors, delivery-queue expiry, queued retry after link loss, immediate queue expiry on link loss, conflict release after stale delivery, conflict resolution after terminal delivery, simulation-time conflict resolution, delivery-time simulation errors, verified contact-window precedence, unique tool naming, sanitized name collisions, simulation-time command defaults, sim-level e-stop reporting, actual row-count enforcement, unknown-column refusal, duplicate schema tables, agent/DBA role separation, ragged tool rows, masked-column handling, case-insensitive log scrubbing, malformed token handling, unencodable token handling, malformed store timestamps, naive store timestamps, non-datetime store timestamps, invalid store source hosts, malformed egress URLs, port-zero handling, malformed IMDS token responses, IMDS path traversal, IMDS token control characters, source-path traversal, path-parameter traversal, ITAR endpoint configuration, and fail-closed Ground Station mode configuration. Additional checks cover banned commands with reused IDs, live banned commands, oversized command parameters, deep parameter nesting, cyclic parameter objects, parameter iteration failures, unstringable parameters, command-log control characters, parameter-value control characters, flow-log control characters, e-stop log injection, oversized OMM numbers, non-text TLE lines, non-finite output-filter values, JSON-safe timestamp output, aggregate group-size enforcement, oversized safety geometry, safe-mode command state, safe-mode rechecks during conflict resolution, missing-manifest conflict resolution, conflict decision type checks, boolean approval TTLs, malformed-command approval verification, e-stop link-state restoration, link loss during e-stop, link restore during e-stop, e-stop queue expiry, no-simulation held-command cleanup, queued communication failures, service communication failures, link availability type checks, out-of-range token TTLs, boolean token TTLs, strict feed-store versions, integer IMDS token TTLs, bounded pass-search sampling, double-encoded path traversal, and schema view-name collisions.

Run the browser checks for report navigation, policy outcomes, keyboard access, and narrow screens:

```bash
npm install
npx playwright install chromium
npm run test:ui
```

These checks open local files only. They do not test a deployed service or prove simulator accuracy against independent truth. The report remains readable with JavaScript disabled.

## Strands agent tools

`Simulation.tool`, `Satellite.tool`, and `CommandGate.tool` expose simulation-only Strands tools. Simulation and satellite tools only describe, observe, plan, and find passes. They do not expose an action verb. The gate tool submits commands through the same approval, safety, and link checks as the Python API. Its describe action reports both gate-level and simulation-level e-stop state. Tool names use an `orbits_` prefix so they do not collide with `strands-robots` tools. Long names and names changed by sanitization receive a stable hash suffix, so truncation or character replacement cannot make two tool names identical. When a command omits timestamps, the gate tool uses simulation time so historical replays keep coherent expiries.

```python
from strands_orbits import CommandGate, ManifestRegistry, Simulation

sim = Simulation()
gate = CommandGate(ManifestRegistry.with_default("FAKE-1"), sim=sim)
tools = [sim.tool, gate.tool]
```

A maneuver returns `denied` without a human-signed approval. A human can create an approval with `gate.approvals.approve(...)`, serialize it with `approval.as_dict()`, and pass it to the gate tool as `approval_json`. The approval is bound to the full command content. The tool does not expose approval creation, e-stop clearance, or direct service access.

## Live Ground Station tasking (opt-in)

`strands_orbits.groundstation` plans and reserves real AWS Ground Station downlink contacts for NOAA-20 / JPSS-1 (VIIRS direct broadcast). It is separate from the simulation and off unless `ORBITS_GS_LIVE=true`. `ORBITS_GROUND_STATION_MODE` stays `sim`; the simulation config still refuses `live`.

```bash
ORBITS_GS_LIVE=true ORBITS_GS_MISSION_PROFILE_ARN=arn:aws:groundstation:... orbits-chat
# or, with your own launch-director file (see docs/ground-station-live.md):
strands-orbits chat --launch-director agent.py --msg "reserve the best Ohio pass tomorrow ..."
```

You: "downlink a VIIRS pass over Ohio and southern Michigan tomorrow." The agent plans real windows with an estimated region coverage, shows candidates, and reserves one only after you type a one-time code on the terminal. The model cannot answer that prompt. Setup, limits, and the end-to-end flow are in [docs/ground-station-live.md](docs/ground-station-live.md).

## Native CloudFormation templates

`templates/aurora-serverless.yaml` defines a private, encrypted Aurora PostgreSQL Serverless v2 cluster with a managed Secrets Manager password, TLS enforcement, and a 24-hour auto-pause. `templates/ground-station-contact.yaml` defines a downlink-only Ground Station mission profile with a private dataflow endpoint. Both are linted locally with cfn-lint. They are not deployed by the agent; `templates/managed-demod.yaml` is deployed by setup when the managed demod feature is on.

```bash
hatch run test tests/test_templates.py
cfn-lint templates/aurora-serverless.yaml templates/ground-station-contact.yaml templates/ground-station-tasking.yaml
```

See [templates/README.md](templates/README.md) for parameters and limits. `templates/ground-station-contact.yaml` does not demodulate, decode, record, uplink, or command a satellite. `templates/managed-demod.yaml` deploys the EC2 managed demod receiver and its mission profile.
- The Greenlight backstop is not yet integrated. Tool-level denial must exist before any command send path is added.

The AWS notes above are point-in-time guidance, not legal or compliance advice. See the [AWS FedRAMP guide](https://docs.aws.amazon.com/fedramp/latest/userguide/introduction.html) and verify current AWS guidance before building on this pattern.

## Safety model

Commands must be gated in tool code before send, with fail-closed behavior. A second check belongs at the command service. Untagged data means ITAR. Blocked columns must never be listed to the model. Every process touching ITAR-tagged data must run in Strands Box with narrow permits and no wildcard access.

## License

Apache-2.0. See [LICENSE](LICENSE).
