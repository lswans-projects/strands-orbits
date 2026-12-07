# Strands Orbits progress

## Cycle 1 — 2026-12-05

### Phase 0: scaffold and baseline

- Read `DECISIONS.md`, `evals/attack-evals.md`, and the aerospace review rules.
- Baseline before edits: no tests existed (`Ran 0 tests`, exit 5).
- Wrote `tests/test_package.py` before the package code and saw it fail with `ModuleNotFoundError`.
- Added Python 3.12 `src` layout, Hatch/uv packaging, Apache-2.0 license, CI, changelog fragment rules, README honesty limits, and `QUESTIONS.md`.
- `bsk==2.12.2` installed in a scratch Python 3.12 environment. `import bsk` fails, but `import Basilisk` works and `SimulationBaseClass.SimBaseClass()` ran. Scratch path: `/tmp/strands-orbits-bsk.38eZnt`.
- `uv pip install --dry-run -e ".[all,dev]"`: passed; all extras and the editable package resolve.
- `hatch run lint` and `hatch run test`: passed (2 tests).
- Local commit `43efd20`, no push.

### Phase 1: simulation interfaces and backends

- Ran the phase baseline first: 2 tests passed.
- Wrote phase 1 and F1-F4 tests first, then saw collection fail on the missing interface.
- Added `Simulation`, `Satellite`, `Policy`, `Observation`, `Action`, `TLE`, and a backend registry.
- Added sgp4 (`TEME`) and Skyfield (`GCRS`) backends. Skyfield uses built-in leap-second data and no network download.
- Added optional Basilisk point-mass backend behind `ORBITS_ENABLE_BASILISK`. It supports forward and backward propagation.
- Every position answer carries model name, TLE epoch, TLE age, frame, and a demo error range. Stale TLEs fail closed for both observe and plan.
- Added cross-model anomaly reports and elevation-masked pass search. Coarse steps are reported and refined so short passes are not dropped.
- SGP4-to-GCRS position and velocity match Skyfield exactly in the check script.
- F1-F4 acceptance tests pass. Full suite: 18 tests passed. `hatch run lint` passed (ruff, format, mypy).
- Independent Orekit comparison is pending: no JVM in this environment. Recorded in `QUESTIONS.md`; do not treat Skyfield agreement as independent truth.
- Local commit `039c904`, no push.

### Phase 2: feed hook and network boundary

- Ran the phase baseline first: 18 tests passed.
- Wrote A1-A5, B1-B5, and feed-store tests first. They failed on the missing feed interface.
- Added strict TLE and OMM parsing, including checksum, fixed-column, epoch, length, pattern, record-count, and byte limits.
- Added `SourceRegistry`, one `FeedFetcher` outbound path, no-redirect handling, private-address refusal, address pinning, and a TLS transport that connects to the pinned IP with the original Host and SNI.
- Feed text is data. A rejected feed returns no records and invokes no sink or tool.
- Added `ValidatedFeedStore`: the fetch path writes checked records, and the agent reads them without network access.
- Added a local egress drop log and an IMDSv2-only metadata client with `HttpTokens=required` metadata options.
- A1-A5 and B1-B5 pass in the local suite. B4/B5 are local checks, not proof of a deployed firewall, VPC flow logs, or instance metadata settings.
- Full suite: 31 tests passed. `hatch run lint` passed (ruff, format, mypy).

### Phase 3: Aurora schema skill

- Ran the phase baseline first: 31 tests passed.
- Wrote schema tests first. They failed on missing `pgserver`, then on the missing schema interface.
- Added `AuroraSchemaSkill`, `TableSpec`, `ColumnSpec`, `DataTag`, and `NameLinter`.
- Added SQL for roles, schemas, tables, DBA-only tag writes, masked views, and agent-only view access.
- Untagged inserts default to `ITAR`. ITAR rows and blocked or ITAR-tagged columns never reach the agent view. Derived tags fail closed to `ITAR`.
- Added embedded PostgreSQL tests for C1-C4 and C6. They pass against local PostgreSQL 16.
- The masking choice is config-flagged with `ORBITS_AURORA_MASKING=views`; unsupported native masking fails closed.
- No Aurora branch was created or tested. `docs/aurora-branch.md` gives Lucas the 24-hour auto-pause setting and test command.
- Full suite: 39 tests passed. `hatch run lint` passed (ruff, format, mypy).

### Phase 4: tool output filter

- Ran the phase baseline first: 39 tests passed.
- Wrote C5, C7, and C8 tests first. They failed on the missing output-filter interface.
- Added `ToolOutputFilter` with category-scoped rows, rounded values, minimum group size, and a per-session query budget.
- Added fixed redacted errors, metadata-only audit entries, and a logging filter that removes blocked names, values, and tracebacks.
- C5, C7, and C8 pass in the local suite.
- Full suite: 44 tests passed. `hatch run lint` passed (ruff, format, mypy).

### Phase 5: identity

- Ran the phase baseline first: 44 tests passed.
- Wrote D1-D4 tests first. They failed on the missing identity interface.
- Added HMAC demo tokens, an identity verifier, a revocation store, and identity-bound data tools.
- Every data-tool call checks the US-person claim and revocation. Expired, malformed, and revoked tokens are denied.
- The tool uses only the token subject. A caller-supplied `user_id` cannot replace it, and `act_as` for another user is denied.
- `ORBITS_REVOCATION_MAX_SECONDS` defaults to 60 seconds. Local revocation is checked on every call.
- Full suite: 48 tests passed. `hatch run lint` passed (ruff, format, mypy).

### Phase 6: command gate

- Ran the phase baseline first: 48 tests passed.
- Wrote E1-E11 tests first. They failed on the missing command-gate interface.
- Added per-satellite manifests, parameter checks, human approvals, command IDs, expiry, conflict holds, and a simulated command service that requires a gate receipt.
- Added the always-banned list, local keep-out volumes, power and payload checks, link-loss approval invalidation, and named-human e-stop clearance.
- Added a local Greenlight process hook that kills an owned process and logs `AGENT ACTION TERMINATED` plus observable decisions.
- Direct service access is denied. No real-satellite command path exists.
- Full suite: 61 tests passed. `hatch run lint` passed (ruff, format, mypy).

### Phase 7: sim realism

- Ran the phase baseline first: 61 tests passed.
- Wrote sim realism tests first. They failed on the missing communication model.
- Added light-time, processing delay, seeded drops, contact windows, delivery queues, and queue expiry.
- Unverified contact windows are not used. Queued commands expire at their expiry time.
- `Simulation.step()` delivers due commands through the registered command service.
- Full suite: 68 tests passed. `hatch run lint` passed (ruff, format, mypy).
- Added `docs/eval-status.md` mapping every eval to local evidence and remaining deployment checks.
- Hardened the output filter: rows tagged `ITAR` and untagged rows are refused.
- Full suite after phase 7 hardening: 68 tests passed.

### Cycle 5: Strands Evals mapping

- Ran the baseline first: 68 tests passed and lint passed.
- Read the Strands Evals quickstart, SDK, and evaluator docs.
- Added `evals/strands_adapter.py`, mapping all 37 attack cases to deterministic `Equals` checks.
- Added `evals/run.py` and `tests/test_strands_evals_mapping.py`.
- Added the optional `evals` extra with `strands-agents-evals`.
- Full suite: 70 tests passed. `hatch run lint` passed (ruff, format, mypy).

### Cycle 1: local evidence report and Playwright

- Ran the baseline first: 70 tests, lint, and all 37 evals passed.
- Wrote report tests first. They failed on the missing `strands_orbits.demo` module.
- Added a deterministic `python -m strands_orbits.demo` report with fake TLE, SGP4/Skyfield estimates, feed rejection checks, and command-gate evidence.
- Added a self-contained local HTML report. It makes no network requests and uses fake Greenlight process objects.
- Added four Playwright checks for overview limits, feed evidence, policy outcomes, keyboard access, and narrow screens.
- Playwright found a test locator ambiguity between `approved_maneuver` and `unapproved_maneuver`. The locator is anchored and all browser checks pass.
- Full suite: 73 tests passed. `hatch run lint` passed. `npx playwright test`: 4 passed.

### Cycle 2: data, simulator, and policy validation

- Wrote TLE validation tests first. They exposed acceptance of out-of-range and non-numeric orbital elements.
- Added strict TLE element checks and calendar-aware epoch validation. Common-year day 366 is now rejected; leap-year day 366 is accepted.
- Added equivalent TLE/OMM propagation checks and independent numerical checks for frame conversion, Basilisk invariants, dense pass scans, and geometric light time.
- Added TEME to ITRS conversion through GCRS. The new frame test failed before that fix.
- Wrote policy bypass tests first. `safe_mode(enabled=False)`, `set_mode(mode="nominal")` during safe mode, and `irreversible="true"` all reached execution before the fix.
- Added parameter type checks and safe-mode exit denial. Banned commands still deny before send and Greenlight still runs.
- Extended the evidence report and Playwright checks with TLE range and safe-mode bypass cases.
- Full suite: 90 tests and 19 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 4 passed.

### Cycle 3: approval and link-generation binding

- Wrote an approval substitution test first. A same-ID command with different content executed before the fix.
- Bound human approvals to the full command digest. Substituted commands are now denied.
- Wrote direct receipt and link-generation tests first. Direct receipt issuance and cross-link replay reached execution before the fix.
- Required a gate-only token for receipt issuance, bound receipts to link generation, and added replay protection.
- Queued commands now expire their approval path after a link generation change. Delivery is denied with `fresh approval required`.
- Added communication evidence and a fifth Playwright check for queued delivery and link-loss invalidation.
- Full suite: 94 tests and 19 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 5 passed.

### Cycle 4: output-filter and token hardening

- Wrote output-filter tests first. A caller-supplied group size could exceed the actual rows, and unknown columns were silently ignored.
- Enforced actual row count against group size and refused unknown requested columns.
- Wrote a masking test first. Raw `masked_serial` values reached the caller when rows bypassed the database view.
- Masked columns are now masked again in the tool layer, preserving the database view behavior.
- Wrote a non-ASCII token test first. It leaked `UnicodeEncodeError`; token verification now returns `TokenInvalid`.
- Full suite: 98 tests and 19 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 5 passed.

### Cycle 5: native CloudFormation templates

- Wrote template tests first. They failed because the templates and cfn-lint setup were missing.
- Added `templates/aurora-serverless.yaml` with private subnets, security-group-only ingress, KMS encryption, managed Secrets Manager password, TLS enforcement, IAM database authentication, deletion protection, and a 24-hour auto-pause.
- Added `templates/ground-station-contact.yaml` with a tracking config, antenna downlink config, private dataflow endpoint group, and downlink-only mission profile. It has no uplink or command path.
- Added cfn-lint to the dev extra and structural tests for both templates. cfn-lint passes, and both templates are included in the wheel.
- Verified `hatch build`; the wheel contains `strands_orbits/templates/`.
- Added a dependency so the dataflow endpoint config is created after its endpoint group.
- Added a no-JavaScript Playwright check. The report now shows all sections and hides unusable navigation when scripting is disabled.
- Full suite: 100 tests and 19 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 6: configuration and log scrubbing

- Wrote a case-insensitive scrubbing test first. Uppercase blocked names survived log scrubbing.
- Made blocked-name and blocked-value scrubbing case-insensitive.
- Wrote Ground Station mode tests first. `ORBITS_GROUND_STATION_MODE` was documented but not implemented.
- Added `ground_station_mode` to `OrbitsConfig`. Only `sim` is accepted; other values fail closed.
- Full suite: 103 tests and 19 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 7: Strands agent tools

- Wrote agent-tool tests first. `Simulation.tool`, `Satellite.tool`, and `CommandGate.tool` were missing.
- Added lazy Strands tool properties using the installed Strands decorator.
- Simulation and satellite tools expose only describe, observe, plan, and pass search. They expose no command action.
- The gate tool submits through the existing command gate. It accepts human-signed approval JSON but exposes no approval, clearance, or direct-service action.
- Added `HumanApproval.as_dict()` and a strict `from_mapping()` for signed approval transport.
- Added direct tool calls and Strands `stream` invocation tests.
- Namespaced tool names with `orbits_` to avoid collisions with `strands-robots` tools.
- Added an offline agent-registration test using a dummy model. All three tools register with unique names.
- Full suite: 110 tests and 19 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 8: template address validation

- Wrote a template test first. The private endpoint pattern accepted `192.168.1.256`.
- Tightened the Ground Station endpoint address pattern to RFC1918 addresses with valid octets.
- Full suite: 111 tests and 19 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 9: command structure validation

- Wrote malformed-command tests first. `parameters=None`, non-mapping parameters, non-text parameter names, naive timestamps, and empty identity fields were accepted before the fix.
- Added strict `Command` validation. Parameters are copied into a mapping, names must be non-empty text, and timestamps must be timezone-aware and normalized to UTC.
- Added a gate-level structural denial for corrupted command objects. A digest or mapping failure returns `denied` without execution instead of leaking an exception.
- Full suite: 116 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 10: held-command link generation

- Wrote a regression test first. A maneuver held for conflict could execute after link loss and reconnect when `resolve_conflict()` ran before the next `submit()`.
- `resolve_conflict()` now syncs link generation first. The link change clears held commands and approvals, so the resolution is denied.
- Added the regression to the E6 attack-eval mapping.
- Full suite: 117 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 11: delivery queue expiry

- Wrote a regression test first. `CommandGate.expire_pending()` logged queue expiry but left commands in the simulated delivery queue.
- Added service-level queue expiry. Removed commands are recorded stale and cannot execute on later simulation steps.
- Full suite: 118 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 12: tool name uniqueness

- Wrote a regression test first. Two long satellite names sharing the first 53 characters produced one truncated Strands tool name.
- Added a stable hash suffix when a tool name exceeds 64 characters. Distinct long names now stay distinct.
- Full suite: 119 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 13: contact window precedence

- Wrote a regression test first. An unverified window listed before a verified overlapping window denied contact.
- Contact lookup now considers only verified windows. Unverified windows cannot hide a verified contact.
- Full suite: 120 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 14: midpoint-only pass closure

- Wrote a synthetic elevation test first. A pass above the mask only at a midpoint sample opened but never closed.
- The pass search now finds the second crossing and returns the complete short pass.
- Full suite: 121 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 15: queued command integrity

- Wrote a regression test first. A queued maneuver's parameters could change after approval and execute at delivery.
- Stored the approved digest with each queued command. Delivery now denies any changed content before execution.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 122 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 16: simulation-time command defaults

- Wrote a regression test first. The gate tool used wall-clock time when timestamps were omitted, breaking approval digests in historical simulations.
- The gate tool now defaults command issue and expiry times to simulation time when a simulation clock is available.
- Full suite: 123 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 17: queued retry lifecycle

- Wrote a regression test first. A link-lost queued command stayed `queued` in gate state and blocked retries with fresh approval.
- Sync terminal delivery outcomes back into gate state. Denied or stale queued commands can be retried with the same command ID.
- Clear held results on link changes and explicit queue expiry.
- Added the retry regression to the E6 attack-eval mapping.
- Full suite: 124 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 18: conflict release after terminal delivery

- Wrote a regression test first. A queued maneuver that expired during delivery kept its conflict hold and blocked the next maneuver.
- Terminal delivery outcomes now release conflict holds for stale, dropped, denied, and no-contact commands.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 125 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 19: conflict resolution sync

- Wrote a regression test first. A held maneuver stayed held after the earlier queued maneuver expired because `resolve_conflict()` did not sync delivery outcomes.
- `resolve_conflict()` now syncs terminal delivery state before checking conflicts.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 126 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 20: immediate link-loss queue expiry

- Wrote a regression test first. After link loss, the old queued command still blocked a retry until the next simulation step.
- `_sync_link()` now expires the service queue when it first sees a new link generation.
- Added the regression to the E6 attack-eval mapping.
- Full suite: 127 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 21: simulation-time conflict resolution

- Wrote a regression test first. `resolve_conflict()` used wall-clock time when `now` was omitted, so historical replays denied valid approvals.
- `resolve_conflict()` now defaults to simulation time when a simulation clock is available.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 128 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 22: token codec hardening

- Wrote a regression test first. An unpaired surrogate in a token leaked `UnicodeEncodeError` from the identity cache key.
- `IdentityService.authorize()` now returns `TokenInvalid` for unencodable token text.
- Full suite: 129 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 23: store timestamp validation

- Wrote a regression test first. A non-text `fetched_at` value leaked `TypeError` while reading a stored feed.
- `ValidatedFeedStore.read()` now raises `ValueError` for malformed timestamps.
- Full suite: 130 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 24: malformed egress URL logging

- Wrote a regression test first. A malformed URL raised a parser error before the egress flow log.
- `EgressGuard.send()` now drops malformed URLs and records a flow-log entry.
- Added the regression to the B4 attack-eval mapping.
- Full suite: 131 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 25: IMDS token codec hardening

- Wrote a regression test first. A non-UTF-8 IMDSv2 token response leaked `UnicodeDecodeError`.
- `IMDSv2Client.get_token()` now raises `IMDSv2Required` for malformed token bytes.
- Added the regression to the B5 attack-eval mapping.
- Full suite: 132 tests and 22 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 26: source path traversal rejection

- Wrote a regression test first. Registered path prefixes allowed `..`, percent-encoded dot segments, and backslashes.
- `SourceSpec.match()` now rejects dot segments, backslashes, and control characters after URL decoding.
- Added the regression to the A4 attack-eval mapping.
- Full suite: 133 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 27: ITAR endpoint configuration

- Wrote a regression test first. `ORBITS_ITAR_MODEL_ENDPOINT` was documented but silently ignored.
- `OrbitsConfig.from_env()` now raises `ConfigError` when the endpoint flag is set.
- Full suite: 134 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 28: ASCII TLE enforcement

- Wrote a regression test first. TLE lines with Arabic-Indic digits passed checksum and numeric parsing.
- `TLE` now rejects any non-ASCII character in the two element lines.
- Added the regression to the A2 attack-eval mapping.
- Full suite: 135 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 29: TLE control character rejection

- Wrote a regression test first. A tab in a TLE element line passed direct `TLE` construction.
- `TLE` now rejects control characters as well as non-ASCII text.
- Added the regression to the A2 attack-eval mapping.
- Full suite: 136 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 30: sanitized tool name collisions

- Wrote a regression test first. Satellite names `FAKE 1` and `FAKE_1` sanitized to one Strands tool name.
- Sanitized names now receive a stable hash suffix, matching the existing long-name protection.
- Full suite: 137 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 31: duplicate schema table rejection

- Wrote a regression test first. `AuroraSchemaSkill` accepted two tables with the same name.
- The skill now rejects duplicate table names before emitting SQL.
- Added the regression to the C6 attack-eval mapping.
- Full suite: 138 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 32: ragged tool row refusal

- Wrote a regression test first. Rows missing a visible column leaked `KeyError` during output construction.
- `ToolOutputFilter.filter_rows()` now refuses ragged rows with `BlockedColumnError`.
- Added the regression to the C5 attack-eval mapping.
- Full suite: 139 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 33: agent and DBA role separation

- Wrote a regression test first. The schema skill accepted identical agent and DBA roles, which would let the agent own base tables.
- `AuroraSchemaSkill` now rejects matching agent and DBA roles.
- Added the regression to the C2 attack-eval mapping.
- Full suite: 140 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 34: e-stop describe state

- Wrote a regression test first. The gate tool's describe action ignored a simulation-level e-stop.
- Describe now reports the gate-level or simulation-level e-stop state.
- Added the regression to the E11 attack-eval mapping.
- Full suite: 141 tests and 25 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 35: OMM epoch range

- Wrote a regression test first. OMM years 1950 and 2060 converted to different TLE years because TLE stores two-digit years.
- `OMMRecord` now rejects epochs outside 1957-2056 and naive datetimes.
- Full suite: 142 tests and 27 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 36: direct OMM record validation

- Wrote a regression test first. Direct `OMMRecord` construction accepted invalid eccentricity, classification, mean motion, and catalog ID values.
- `OMMRecord.__post_init__()` now validates classification, numeric ranges, and integer fields.
- Full suite: 143 tests and 31 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 37: direct OMM name validation

- Extended the direct-construction regression test to invalid object names and identifiers.
- `OMMRecord.__post_init__()` now applies the same public-name and object-ID rules as the JSON parser.
- Full suite: 143 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 38: IMDS path traversal rejection

- Wrote a regression test first. Encoded `..` segments passed the metadata path check.
- `IMDSv2Client.get()` now decodes and rejects traversal, backslashes, and control characters.
- Added the regression to the B5 attack-eval mapping.
- Full suite: 144 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 39: IMDS token control characters

- Wrote a regression test first. IMDSv2 tokens with CRLF were accepted for header use.
- Token issuance and metadata reads now reject control characters.
- Added the regression to the B5 attack-eval mapping.
- Full suite: 145 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 40: store timestamp awareness

- Wrote a regression test first. `ValidatedFeedStore.write()` accepted a naive `fetched_at` and interpreted it in local time.
- Writes now reject naive timestamps, matching the read-side requirement.
- Full suite: 146 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 41: store timestamp type validation

- Wrote a regression test first. A string `fetched_at` leaked `AttributeError` during store writes.
- `ValidatedFeedStore.write()` now raises `ValueError` for non-datetime and naive timestamps.
- Full suite: 147 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 42: store source host validation

- Wrote a regression test first. `ValidatedFeedStore.write()` stored files with invalid source hosts that the reader would reject.
- Writes now validate the source host before writing.
- Full suite: 148 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 43: Greenlight kill failure handling

- Wrote a regression test first. A process object whose `kill()` raised aborted the banned-command denial path.
- `ProcessGreenlightHook` now contains kill failures, and the gate still returns `denied` with zero executions.
- Added the regression to the E2 attack-eval mapping.
- Full suite: 149 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 44: port zero handling

- Wrote a regression test first. `parsed.port or default` turned an explicit port `0` into port 443.
- Fetch and egress paths now preserve port `0` so the registry rejects it.
- Added the regression to the B4 attack-eval mapping.
- Full suite: 150 tests and 33 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 45: path parameter traversal

- Extended the source-path regression test with `..;` and encoded path parameters.
- `SourceSpec.match()` now rejects dot segments before a semicolon path parameter.
- Full suite: 150 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 46: TLE satellite number validation

- Wrote a regression test first. Non-numeric catalog numbers passed TLE construction when checksums were valid.
- `TLE` now requires numeric satellite numbers in both element lines.
- Added the regression to the A2 attack-eval mapping.
- Full suite: 151 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 47: TLE classification validation

- Wrote a regression test first. TLE classification codes other than `U`, `C`, or `S` passed construction.
- `TLE` now validates the classification field.
- Added the regression to the A2 attack-eval mapping.
- Full suite: 152 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 48: delivery-time simulation errors

- Wrote a regression test first. A missing satellite during queued delivery raised `KeyError` and left the command in gate state.
- `_deliver()` now records a denial for unexpected simulation errors.
- Added the regression to the E6 attack-eval mapping.
- Full suite: 153 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 49: stale pass-search refusal

- Wrote a regression test first. `find_passes()` bypassed the stale-TLE refusal used by `plan()`.
- `Simulation.find_passes()` now checks TLE age at both window endpoints.
- Added the regression to the F1 attack-eval mapping.
- Full suite: 154 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 50: stale cross-check refusal

- Wrote a regression test first. Public `cross_check()` propagated a stale TLE without the age refusal used by `observe()` and `plan()`.
- `cross_check()` now checks TLE age before comparing backends.
- Added the regression to the F1 attack-eval mapping.
- Full suite: 155 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 51: non-finite backend states

- Wrote a regression test first. A backend returning NaN position data produced a valid-looking estimate.
- `observe()` and `cross_check()` now raise `PropagationError` for non-finite backend states.
- Added the regression to the F2 attack-eval mapping.
- Full suite: 156 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 52: non-finite pass-search states

- Extended the non-finite backend regression to `find_passes()`.
- Pass search and crossing refinement now reject non-finite states with `PropagationError`.
- Updated the synthetic pass-search backend to return finite states.
- Full suite: 156 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 53: eval status references

- Updated `docs/eval-status.md` to name the test modules covering each eval group.
- Kept the external deployment and identity gaps explicit.
- Full suite: 156 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 54: required command parameters

- Wrote a regression test first. `set_mode` with no parameters executed as a no-op.
- Added required-parameter declarations and denial for missing fields.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 157 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 55: malformed approval objects

- Wrote a regression test first. A dict passed as an approval leaked `AttributeError` from the approval verifier.
- `ApprovalAuthority.verify()` now rejects non-`HumanApproval` objects.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 158 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 56: future-dated approvals

- Wrote a regression test first. An approval issued one hour in the future was accepted at the current simulation time.
- `ApprovalAuthority.verify()` now requires `approved_at <= now < expires_at`.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 159 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 57: held-command retry after approval expiry

- Wrote a regression test first. A held command stayed `held` after its approval expired and could not be retried.
- `resolve_conflict()` now clears stale held state and only records terminal outcomes that should block retries.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 160 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 58: conflict-resolution service errors

- Wrote a regression test first. A communication failure during `resolve_conflict()` leaked an exception.
- `resolve_conflict()` now returns `denied` and releases the conflict hold on service errors.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 161 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 59: held-maneuver safety recheck

- Wrote a regression test first. A held maneuver executed after power dropped below the payload limit.
- `resolve_conflict()` now re-runs keep-out and power checks before execution.
- Refactored the shared safety check used by `submit()` and `resolve_conflict()`.
- Added the regression to the E10 attack-eval mapping.
- Full suite: 162 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 60: power telemetry failures

- Wrote a regression test first. A power-model exception leaked from the shared maneuver safety check.
- Safety checks now deny when power or payload telemetry is unavailable.
- Added the regression to the E10 attack-eval mapping.
- Full suite: 163 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 62: submit service errors

- Wrote a regression test first. A communication failure during `submit()` leaked an exception.
- `submit()` now returns `denied` when the command service raises unexpectedly.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 164 tests and 35 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 63: huge numeric parameters

- Wrote a regression test first. A huge integer parameter raised `OverflowError` during gate validation.
- `submit()` now denies oversized maneuver values as invalid parameters.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 165 tests and 37 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 64: oversized OMM numbers

- Wrote regression tests first. Huge OMM integers raised `OverflowError` during direct validation.
- `OMMRecord` now raises `TLEError` for oversized numbers.
- Added the regressions to the A3 attack-eval mapping.
- Full suite: 167 tests and 40 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 65: output-filter numeric values

- Wrote a regression test first. Aggregates leaked `OverflowError` on oversized numbers.
- Rows returned non-finite numbers that are invalid in strict JSON.
- Aggregates and rows now refuse non-finite and oversized values with `BlockedColumnError`.
- Added the regression to the C5 attack-eval mapping.
- Full suite: 168 tests and 48 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 66: banned command policy order

- Wrote a regression test first. A reused command ID skipped the banned-command check.
- Greenlight did not run for that banned attempt.
- Live, banned, and e-stop checks now run before duplicate detection.
- Added the regression to the E2 attack-eval mapping.
- Full suite: 169 tests and 48 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 67: held-maneuver safe-mode recheck

- Wrote a regression test first. A held maneuver executed while safe mode was active.
- `resolve_conflict()` now denies maneuvers while the link or safe-mode state disables them.
- Added the regression to the E10 attack-eval mapping.
- Full suite: 170 tests and 48 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 68: e-stop link-state restoration

- Wrote regression tests first. Clearing an inactive e-stop restored a lost link.
- Clearing after a real e-stop also discarded a link loss that predated it.
- `Simulation` now restores the link and safe-mode state saved before the e-stop.
- Added the regressions to the E11 attack-eval mapping.
- Full suite: 172 tests and 48 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 69: e-stop held-command cleanup

- Wrote a regression test first. A no-simulation e-stop left a held command stuck.
- Clearing the e-stop did not remove the held result.
- `estop()` now clears held results and digests through the shared cleanup path.
- Added the regression to the E11 attack-eval mapping.
- Full suite: 173 tests and 48 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 70: token TTL range

- Wrote a regression test first. Huge token TTLs leaked datetime overflow errors.
- Token issuance now rejects expiries outside the datetime range.
- Verification returns `TokenInvalid` for out-of-range token timestamps.
- Added the regression to the D3 attack-eval mapping.
- Full suite: 174 tests and 50 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 71: store version type

- Wrote a regression test first. The feed store accepted `true` and `1.0` as version one.
- Store reads now require the integer `1`.
- Full suite: 175 tests and 53 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 72: IMDS token TTL type

- Wrote a regression test first. IMDSv2 token TTL accepted booleans and floats.
- The TTL now must be an integer before any transport call.
- Added the regression to the B5 attack-eval mapping.
- Full suite: 176 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 73: deep parameter nesting

- Wrote a regression test first. Deep parameter nesting crashed the banned-command scan.
- The scan is now iterative, so the gate returns a denial.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 177 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 74: pass-search sample limit

- Wrote a regression test first. Tiny pass-search steps could allocate unbounded samples.
- Pass search now refuses windows above `max_samples` before allocation.
- The default cap is 100,000 samples. Callers can set another positive limit.
- Added the regression to the F4 attack-eval mapping.
- Full suite: 178 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 75: safe-mode command state

- Extended the safe-mode entry test first. The command executed without changing simulation state.
- The command service now engages safe mode for safe-mode entry commands and aliases.
- The service never leaves safe mode.
- Added the regression to the E2 attack-eval mapping.
- Full suite: 178 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 76: cyclic parameter objects

- Wrote a regression test first. A cyclic sequence looped the banned-command scan.
- The scan now skips containers it has already visited.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 179 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 77: safety geometry range

- Wrote a regression test first. Oversized safety geometry leaked `OverflowError`.
- Safety checks now deny oversized targets and reject oversized keep-out volumes.
- Added the regression to the E4 attack-eval mapping.
- Full suite: 180 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 78: parameter iteration errors

- Wrote a regression test first. A custom parameter sequence leaked `RuntimeError`.
- The gate now denies when the banned-parameter scan cannot inspect a parameter.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 181 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 79: e-stop queue expiry

- Wrote a regression test first. E-stop left queued commands in the delivery queue.
- E-stop now expires the service queue immediately.
- Added the regression to the E11 attack-eval mapping.
- Full suite: 182 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 80: queued communication errors

- Wrote a regression test first. A broken communication model leaked from queued delivery.
- `_deliver()` now records a denial when contact checks fail.
- Added the regression to the E6 attack-eval mapping.
- Full suite: 183 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 81: schema view-name collisions

- Wrote a regression test first. A table name could collide with a generated agent view.
- Schema planning now rejects view-name collisions.
- Added the regression to the C6 attack-eval mapping.
- Full suite: 184 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 82: boolean token TTL

- Wrote a regression test first. A boolean token TTL was accepted as one second.
- Token issuance now rejects booleans.
- Added the regression to the D3 attack-eval mapping.
- Full suite: 185 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 83: link loss during e-stop

- Wrote a regression test first. Link loss during e-stop was lost on clearance.
- `set_link_available()` now updates the saved e-stop state.
- Added the regression to the E11 attack-eval mapping.
- Full suite: 186 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 84: link restore during e-stop

- Wrote a regression test first. Link restore during e-stop left stale safe-mode state.
- Saved e-stop state now follows link changes in both directions.
- Added the regression to the E11 attack-eval mapping.
- Full suite: 187 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 85: missing-manifest conflict resolution

- Wrote a regression test first. A held command leaked `ManifestError` after registry changes.
- `resolve_conflict()` now denies when the manifest is unavailable.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 188 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 86: JSON-safe timestamp output

- Wrote a regression test first. Visible timestamp rows broke strict JSON output.
- The output filter now returns timestamps as ISO-8601 strings.
- Added the regression to the C5 attack-eval mapping.
- Full suite: 189 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 87: unstringable parameters

- Wrote a regression test first. A custom parameter object leaked a string-conversion error.
- Command digest failures now become gate denials.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 190 tests and 55 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 88: command control characters

- Wrote a regression test first. Command identity fields accepted control characters.
- Command validation now rejects control characters in identity fields and parameter names.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 191 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 89: flow-log control characters

- Wrote a regression test first. Egress method text reached flow logs with control characters.
- Flow-log method and host fields are now sanitized.
- Added the regression to the B4 attack-eval mapping.
- Full suite: 192 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 90: e-stop log injection

- Wrote a regression test first. E-stop reasons reached logs with control characters.
- Decision and safety logs now sanitize reasons, actors, and human names.
- Added the regression to the E11 attack-eval mapping.
- Full suite: 193 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 91: live banned command ordering

- Wrote a regression test first. A live banned command skipped Greenlight.
- The always-banned check now runs before the live-command refusal.
- Added the regression to the E2 attack-eval mapping.
- Full suite: 194 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 92: parameter-value control characters

- Wrote a regression test first. Parameter values accepted control characters.
- Command validation now rejects control characters in nested parameter values.
- The banned-parameter scan shares the same iterative string walker.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 195 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 93: non-text TLE lines

- Wrote a regression test first. Non-text TLE lines leaked `TypeError`.
- `TLE` now raises `TLEError` for non-string element lines.
- Added the regression to the A2 attack-eval mapping.
- Full suite: 197 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 94: aggregate group-size enforcement

- Wrote a regression test first. Aggregates accepted one value with a claimed group of five.
- The aggregate value count must now match the claimed group size.
- Added the regression to the C5 attack-eval mapping.
- Full suite: 198 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 95: link availability type

- Wrote a regression test first. A truthy string changed link state.
- `set_link_available()` now requires a boolean.
- Added the regression to the E6 attack-eval mapping.
- Full suite: 199 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 96: conflict decision type

- Wrote a regression test first. A truthy string approved a held maneuver.
- `resolve_conflict()` now requires a boolean `approve` value.
- Added the regression to the E9 attack-eval mapping.
- Full suite: 200 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 97: service communication errors

- Wrote a regression test first. The command service leaked communication-state errors.
- Contact, drop, and delay failures now return a service denial.
- Added the regression to the E6 attack-eval mapping.
- Full suite: 201 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 99: boolean approval TTL

- Wrote a regression test first. A boolean approval TTL was accepted as one second.
- Human-approval issuance now rejects booleans.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 202 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 101: malformed-command approval verification

- Wrote a regression test first. Approval verification leaked a malformed-command error.
- Verification now returns false for malformed commands.
- Added the regression to the E1 attack-eval mapping.
- Full suite: 203 tests and 58 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Cycle 102: double-encoded path traversal

- Extended the path-traversal test first. Double-encoded `..` segments passed.
- Registry paths now decode repeatedly before the dot-segment check.
- Extended the A4 attack-eval regression.
- Full suite: 203 tests and 59 subtests passed. `hatch run lint` passed. All 37 evals passed. Playwright: 6 passed.

### Next

- Continue user-flow and policy review for command semantics and mission profiles.
- Deployment checks remain for Aurora, network controls, a real IdP, and external Greenlight.
