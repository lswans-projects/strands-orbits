# Open decisions

Tracks open or unanswered engineering and design questions for Strands Orbits.
Settled decisions live in `DECISIONS.md` (D1 to D64). Move an item there when it is closed.

## How to use this file

- One row per question. Never reuse an ID.
- Status: `open`, `blocked` (needs an outside answer), `defaulted` (the builder chose a default, owner has not confirmed), `closed`.
- When an item closes: fill in Decision and Date, set status to `closed`, add or update the D-number in `DECISIONS.md`.
- A builder must not guess an `open` item. It writes its best default in the Default column, builds behind a config flag, and sets the status to `defaulted`.
- Owner is who must answer. Lucas unless noted.

## Safety and commands

| ID | Question | Why it matters | Default if unanswered | Owner | Status | Decision | Date |
|---|---|---|---|---|---|---|---|
| OD-001 | What is the final always-banned command list? | Greenlight and the tool gate both enforce it. | Starting list in D27, plus deny anything not in the manifest. | Spacecraft operator | open | | |
| OD-002 | How does Greenlight watch and kill a process? | D26 depends on it. Unknown trigger, kill method, and where it runs. | Tool denies before send. Greenlight is stubbed with a test double. | Lucas | open | | |
| OD-003 | Which keep-out sources are used, and what are their terms? | Space-Track needs an account and has terms. NORAD publishes no orbit no-fly zones that I know of. | CelesTrak SOCRATES, operator-set volumes, altitude floor, attitude limits. | Lucas | open | | |
| OD-004 | What does the managed maneuver-check service run on, and who owns it? | D25 needs it. Fail-closed when down. | Local check module with the same interface. | Lucas | open | | |
| OD-005 | How are conflicting commands from two users resolved? | D33 holds the second for a human. Is that enough for a shared tenant? | Hold for a human. | Lucas | open | | |
| OD-006 | What is the approval step for live satellites: who approves, how, and how long does an approval last? | Needed to define command expiry. | One named human per command. Approval expires with the contact window. | Lucas | open | | |
| OD-007 | What does "stop" mean for a satellite that cannot hold a pose? | Robots hold their pose. A satellite does not. | Stop all queued commands and disable maneuvers. Only a named human clears it. | Spacecraft operator | open | | |
| OD-008 | Where do thermal limits come from? | D31 adds heat limits but names no source. | Per-satellite values in the mission profile. | Lucas | open | | |

## Orbit accuracy and algorithms

| ID | Question | Why it matters | Default if unanswered | Owner | Status | Decision | Date |
|---|---|---|---|---|---|---|---|
| OD-010 | What is the maximum TLE age before the agent refuses to plan? | D37. SGP4 error grows with age. | 3 days. | Lucas | open | | |
| OD-011 | At what difference do SGP4, Basilisk, and a ground reading raise an anomaly flag? | D38. | Set by a Strands Evals run (D49), not guessed. | Lucas | open | | |
| OD-012 | What step size or root-finding method does pass search use, and what elevation mask? | A short pass can be missed. Not yet answered. | Root-finding on elevation, 5 degree mask. | Lucas | open | | |
| OD-013 | Which independent reference orbit do tests compare against? | CelesTrak is the same input as the sim, so it is not independent truth. | Precise ephemeris from laser-ranging services, or Ground Station readings. | Lucas | open | | |
| OD-014 | When does the better position-prediction algorithm arrive? | Owner plans to write it later (D39). Interface must leave room. | Plug-in point on `Satellite`. | Lucas | open | | |
| OD-015 | Does the sim propagate only requested satellites or keep a cached set? | D41 says only requested. Cost at large scale is not measured. | Only requested. | Builder | defaulted | | |

## Data, security, and compliance

| ID | Question | Why it matters | Default if unanswered | Owner | Status | Decision | Date |
|---|---|---|---|---|---|---|---|
| OD-020 | Can Aurora mask columns itself, or do we use views and column grants? | D11. | Views plus column grants. | Lucas | open | | |
| OD-021 | Which model endpoint is used for any ITAR-adjacent work, and is it available in a US-only boundary? | D19. Box quickstart uses commercial Bedrock. | No model sees ITAR data (D14). | Lucas | open | | |
| OD-022 | How fast must a revoked login take effect? | D21. | Next call. | Lucas | open | | |
| OD-023 | What minimum group size and rounding does the tool output filter use? | D12. Too small leaks. Too large is useless. | Group of 10. Round to 2 significant figures. | Lucas | open | | |
| OD-024 | Who reviews the tag design before real data is used? | An export-control office must. Not named. | No real data until reviewed. | Lucas | blocked | | |
| OD-025 | What is the exact allowed name pattern for columns and tables? | D10 linter needs a rule. | `^[a-z][a-z0-9_]{1,40}$` plus a banned-word list. | Lucas | open | | |
| OD-026 | How is the feed source registry stored and who edits it? | D1. | A signed file in the repo. Changes need review. | Lucas | open | | |
| OD-027 | What is the exact IdP and where does the US-person claim come from? | D20, D21. | Mock IdP in tests. | Lucas | open | | |

## Integration and build

| ID | Question | Why it matters | Default if unanswered | Owner | Status | Decision | Date |
|---|---|---|---|---|---|---|---|
| OD-030 | Does `bsk` install and run on the target OS and Python? | Basilisk is the full sim. Not tested. | sgp4 and Skyfield only until proven. | Builder | open | | |
| OD-031 | What does AWS Ground Station deliver, and what must the service demodulate itself? | D48. Do not promise until checked. | Mock the contact stream in tests. | Lucas | open | | |
| OD-032 | Where does the contact-window verifier MCP server run, and which external source does it use? | D45. | Local MCP server with a mock source. | Lucas | open | | |
| OD-033 | What is the Strands Evals API, and how do the attack evals map to it? | D50. Not read yet. | Keep evals framework-neutral until mapped. | Builder | open | | |
| OD-034 | Does Strands Labs accept a new repo, or does this live elsewhere? | No written rule found. Ask in a discussion or Discord. | Own repo, Apache-2.0. | Lucas | open | | |
| OD-035 | Which Box version and Linux target does the sample use? | Box has macOS and Linux builds. Release assets can be missing. | Linux x86-64, latest release with checksum. | Builder | open | | |
| OD-036 | Is the 42 simulator license usable? | GitHub shows none. | Not used. | Lucas | open | | |
| OD-037 | Aurora branch idle pause for tests. | A 5-minute pause broke cold starts on an earlier project. | 24 hours. | Builder | defaulted | | |

## Compliance gaps the README must state

Not decisions, but each needs a named owner before release.

| ID | Gap | Status |
|---|---|---|
| OD-040 | Single account. No Organizations or guardrail policies. | open |
| OD-041 | Least privilege with MFA and a one-hour admin session cap. | open |
| OD-042 | SSM instead of SSH. KMS customer keys. IMDSv2. Private subnets. | open |
| OD-043 | CloudTrail on, about seven years kept. | open |
| OD-044 | Wording check: demo or reference pattern only. Not FedRAMP-authorized, ITAR-certified, or flight-ready. | open |

## Task requirements

OD-050 to OD-055 are tracked in `docs/task-requirements.md` under "Open decisions". All six are closed (D51 to D56). Do not reuse these IDs here.

## IST adapter

OD-IST-1 to OD-IST-6 are tracked in `docs/ist-adapter-requirements.md` section 6. All six are closed (D57 to D62).

## Closed

- 2026-12-10, Lucas: OD-050 to OD-055 (D51 to D56) and OD-IST-1 to OD-IST-6 (D57 to D62). The target Region (D63) and Ground Station scope (D64) were ruled the same day. OD-021, OD-027, and OD-031 stay open.

Last reviewed: 2026-12-10.
