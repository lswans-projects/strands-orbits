# Strands Orbits: decisions and build brief

Owner: Lucas. Written 2026-12-05. For the builder agent.
Status: design decisions, not built. Anything marked OPEN needs the owner before you build it.
Companion file: `/local/home/luswanso/.kiro/crew/workspace/strands-orbits/evals/attack-evals.md` (37 attack evals with pass lines). Release rule: all pass, or the release is blocked.

## 1. What it is

A Python package, `strands-orbits`. It builds on [strands-robots](https://github.com/strands-labs/robots) so a Strands agent can task satellites.

It must:
- Simulate satellites.
- Pull live orbits and specs from a user-provided data source.
- Respect ITAR and FedRAMP data handling rules.
- Run any process that touches ITAR-tagged data inside Strands Box.
- Connect to AWS Ground Station and other tasking software.

It is a demo and reference pattern. It is not FedRAMP-authorized or ITAR-certified. Never say otherwise in code, docs or the README.

## 2. Rules for the builder

Repo rules (from the robots README):
1. Python 3.12 and `uv`. Install with `uv pip install -e ".[all,dev]"`.
2. License Apache-2.0.
3. One pull request per change.
4. Each pull request needs a test that fails before the change.
5. Each pull request needs a `changelog.d/` fragment.
6. Run `hatch run lint` and `hatch run test` before you push.
7. Do not push. Leave publishing to Lucas.

Working rules:
- Write each test before the code. Run the test baseline before any edit. Do not edit while a baseline runs.
- Use the file-edit tools for edits. Do not use long shell heredocs.
- Use fake data only. Never real ITAR data. Never real satellite commands.
- Version 1 simulates only. No command goes to a real satellite.
- Mirror the robots design: manifest, safety chain, e-stop, agent tool.

## 3. Architecture

| Piece | Based on | Job |
|---|---|---|
| `Constellation` (sim) | robots `Simulation` | A world of satellites |
| `Satellite` | robots `Robot` | One satellite, sim or real link |
| `Policy` | robots `Policy` | Turns an observation into an action |
| `sat.tool`, `sim.tool` | robots tools | Agent tools |
| Manifest | robots manifest | Allowed commands per satellite |
| Safety chain | robots chain | Range, limits, keep-out, banned list, human approval |
| `estop()` | robots e-stop | Stop. A named human clears it. |

Layers for position and sim:

| Layer | Library | Job |
|---|---|---|
| Live position | `sgp4` (MIT) | TLE or OMM to position |
| Ground math | Skyfield (MIT) | Passes, sun, eclipse, frames, leap seconds |
| Full sim | Basilisk (ISC, `pip install bsk`) | Attitude, power, comms, flight software |
| Optional | Orekit via `orekit-jpype`, Tudatpy | Precise checks and test references |

Hide all of these behind one `Simulation` interface so a backend can change.
Avoid: Nyx (AGPL-3.0), poliastro (archived). Skip 42 until its license file is checked.
OPEN: test that `bsk` installs and runs on the target OS and Python.

## 4. Decisions

### 4.1 Data feeds

- D1. Every TLE or OMM stream read passes a hook. The hook checks the source against a registry of recognized sources (for example CelesTrak). Anything else is refused.
- D2. The registry proves the source. It does not prove the content. Parse each record strictly: two 69-character lines, valid checksum. Reject free text. Length-limit and pattern-check every name field.
- D3. Treat feed content as data, never as instructions.
- D4. Outbound traffic: the best option is no internet route for the agent. One fetch function leaves, checks content, and writes to a bucket. The agent reads the bucket. Add a Network Firewall domain allowlist as a second layer. Use VPC endpoints for AWS services.
- D5. The fetcher must: require IMDSv2, resolve names then block private addresses, pin the address against rebinding, refuse redirects.

### 4.2 ITAR data model

- D6. A database administrator sets ITAR tags. The agent's database role has no write on tag columns.
- D7. Untagged means ITAR. Derived data inherits the highest tag.
- D8. Ship a skill, the AWS ITAR Schema skill. It gives the model general categories (for example "power use of component X", "position of Y"). It creates an Aurora Serverless database with a satellite telemetry model and masked columns.
- D9. Column names are scoped to hide private details. A proprietary part is named in a private appendix the human keeps, for example "ISO Component 1-A".
- D10. Add a name linter. It rejects any column or table name outside the allowed pattern. File paths and commands must never carry ITAR content.
- D11. Tools look at table headers first. This is discovery only. The block lives in Aurora, with column grants or views. A blocked column is never listed to the model. OPEN: check whether Aurora can mask columns itself. If not, use views plus column grants.
- D12. Tool output to the model is filtered. Return categories and small safe values. Refuse groups below a minimum count. Round values. Limit repeated narrow queries.
- D13. Scrub error text and logs. They must hold no cell values and no blocked column names.
- D14. If data is tagged ITAR, the model does not read it. Tool code inside Box may touch it. Only a model that is fully isolated from the internet may see it, and that is not the default.
- D15. Use fake scrambled data sources on an Aurora branch for all tests. Set the branch idle pause to 24 hours. A 5-minute pause broke Lambda cold starts on an earlier project.

### 4.3 Box

- D16. Every process that touches ITAR-tagged data runs in Strands Box. See the [Box quickstart](https://strandsagents.com/docs/user-guide/box/core/quickstart/).
- D17. Write one `permit` per file, host and command. No wildcards. Keep the decision log. Keep `box_dir` out of the agent's reach.
- D18. Keep secrets out of the box with `secret.ref`.
- D19. The quickstart sends model calls to commercial Bedrock. Do not use that for ITAR work. OPEN: confirm the model endpoint and its availability in a US-only boundary (for example GovCloud) before relying on it.

### 4.4 Identity

- D20. Users are proven before they get a login, by manual vetting or an external IdP.
- D21. The token carries a US-person claim. Every data tool checks it on every call, not only at login. Revoking it must take effect within a set time. OPEN: set that time.
- D22. The tool uses only the token's identity. It cannot act as another user.

### 4.5 Commands and safety

- D23. The agent can command maneuvers. Every command to a live satellite needs human approval first.
- D24. The command gate is in tool code, not in the prompt. A second check sits at the command service.
- D25. A managed service checks each maneuver against the satellite's path, position and velocity. If the maneuver would cause an irreversible failure or enter a keep-out volume, it disables the command. If the service is down, deny (fail closed).
- D26. Greenlight kills any process that attempts an always-banned command. The tool must deny before send. Greenlight is the backstop. OPEN: define Greenlight's integration (how it watches, how it kills).
- D27. Always-banned list, starting point: disable or exit safe mode, change keys or crypto, upload flight software, disable power or thermal protection, deorbit or perigee-lowering burns, any maneuver into a keep-out volume. OPEN: a spacecraft operator sets the real list.
- D28. Keep-out sources, in order: CelesTrak SOCRATES (public), Space-Track conjunction messages (account and terms), crewed station orbits, operator-set volumes in the mission profile, attitude limits (sun and Moon angles), altitude floor, debris disposal rules. OPEN: confirm each source's terms.
- D29. The sim models light-time delay, processing delay, passes with no contact, and dropped commands.
- D30. On link loss: enter safe mode, disable maneuvers, expire queued commands, require fresh approval after reconnect.
- D31. Power: the sim estimates it and refuses a command if low. The onboard payload model refuses too. Add heat limits.
- D32. Stop means a failure was detected and commands halt. Only a named human clears it. The agent cannot. Log it.
- D33. Commands carry IDs (no repeat on retry), expiry (stale after the contact window), and a conflict rule (a second conflicting maneuver is held for a human).
- D34. The distribution service owns the command queue. The agent still enforces IDs, expiry and conflict rules.
- D51. `Task` is not a `Satellite` subclass. `Satellite` is one digital twin; `Task` is one repeatable command description. Closed by OD-050.

### 4.6 Orbit accuracy and algorithms

- D35. Every position answer states model name, TLE age and error range. Show honest error.
- D36. SGP4 is a model. The TLE is the data. Accuracy is about a kilometer near the TLE time and drifts after.
- D37. Set a TLE age limit. Past it, the agent refuses to plan. OPEN: choose the limit.
- D38. Anomaly detection: flag when SGP4, Basilisk and ground readings disagree by more than a set amount. OPEN: choose the amount.
- D39. Calibration uses optical ranging on the next pass or other satellites in the network. Later work: a better prediction algorithm (owner will implement). Goal: calibrate against Ground Station and similar readings.
- D40. Time and frames: use Skyfield for TEME to ground frames and leap seconds. Pin the leap-second data. Test against Orekit output.
- D41. Propagate only the satellites asked for. Not the whole catalog.
- D42. Pass search: choose a step size or use root-finding on elevation. A short pass must not be missed. Add an elevation mask.
- D43. Test truth: CelesTrak is the same input as the sim, so it is not independent. Use precise ephemeris from laser-ranging services or Ground Station readings as a reference.

### 4.7 Ground Station and mission data

- D44. Ship native AWS Ground Station integration.
- D45. A contact window object must be verified through an external source. A prebuilt script and converter in an MCP server fetches it.
- D46. Ship mission templates for public broadcast satellites.
- D47. Ship a skill that helps users format their mission profile.
- D48. The whole contact is streamed, demodulated and stored inside the service. OPEN: check what Ground Station delivers and what you must demodulate yourself, before promising it.

### 4.8 Testing

- D49. Ship the Strands Evals framework with the package. Use it for attack evals and for the questions the owner cannot answer until tested (for example how far SGP4 and Basilisk differ).
- D50. Attack evals are in the companion file. OPEN: convert them to the Strands Evals format after reading its docs.

### 4.9 Task flow, IST adapter, and deployment target

Owner rulings, 2026-12-10.

- D52. "Confirmed" means the simulated satellite ran the command. Acceptance by the API or the service alone never changes twin status. Closed by OD-051.
- D53. After an `unconfirmed` result the twin shows the last confirmed status plus `uncertain=True`. A status that was never confirmed still reads `unknown`. Closed by OD-052.
- D54. The tasking timeout is 30 seconds, with a per-kind override. Closed by OD-053.
- D55. An `unconfirmed` command may be reconciled later through a read-only service status call followed by a human decision. There is no automatic retry. Closed by OD-054.
- D56. The spacecraft operator owns the fixed failure-code list. Version 1 ships a demo list. Service `stale` maps to task result `expired`. Service `dropped` maps to `failed` with a retryable failure report. Closed by OD-055.
- D57. `data_tag` comes from the plan header. A missing or conflicting tag fails closed. Closed by OD-IST-1.
- D58. Every `CollectImage` is a maneuver and needs a named human approval for that one row. A digest-list approval is later work. Closed by OD-IST-2.
- D59. A human marks an IST contact window `verified` through a manual, logged call. There is no automatic verification. Closed by OD-IST-3.
- D60. When IST predictions and the twin disagree, the twin wins. The gap is logged as metadata. IST predictions are never copied into the twin. Closed by OD-IST-4.
- D61. No IST code ships in Orbits. Orbits reads rows only. The IST license must be checked before any future reuse. Closed by OD-IST-5.
- D62. The twin status record carries `storage_gb` and `image_count`. Closed by OD-IST-6.
- D63. The target GovCloud Region is `us-gov-west-1`. AgentCore Runtime is not offered in `us-gov-east-1`.
- D64. The Ground Station template stays commercial-only. AWS lists no GovCloud endpoint for Ground Station, so no GovCloud Ground Station deployment is claimed. Every command path stays simulated. OD-031 stays open.

## 5. Open items for the owner

1. Always-banned command list (D27).
2. Keep-out source terms (D28).
3. TLE age limit (D37) and anomaly threshold (D38).
4. Revocation time (D21).
5. Model endpoint for any ITAR-adjacent work (D19).
6. Greenlight integration (D26).
7. What Ground Station gives versus what you demodulate (D48).
8. Aurora masking method (D11).
9. `bsk` install check (section 3).

## 6. Honesty and compliance review

Review as a skeptical aerospace or federal engineer. Gaps the README must state:
- Single-account demo unless the builder adds Organizations and guardrail policies.
- Least privilege with MFA. Admin session capped at one hour.
- SSM, not SSH.
- KMS encryption with customer keys.
- IMDSv2 required. Private subnets. CloudTrail on, about seven years kept.
- Not FedRAMP-authorized. Not ITAR-certified. Not flight-ready.
- This is AWS point-in-time guidance, not legal advice. See the [AWS FedRAMP guide](https://docs.aws.amazon.com/fedramp/latest/userguide/introduction.html). Check current guidance before you build on it.
- An export-control office must review the tag design before any real data.
