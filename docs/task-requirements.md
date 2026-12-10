# Task and satellite_task: requirements

Status: tracked in git. Changes go through a pull request. `satellite_task`, `Task`, `SimulatedTaskingAPI`,
and `TaskResult` are planned names unless code has landed.
Scope: version 1 stays simulation only. The "API" below is an adapter over the existing simulated command
service. No command goes to a real satellite.

This restores the detailed 2026-12-07 owner draft. It keeps the later corrections: OD-016 through OD-021 are
now OD-050 through OD-055, `queued` is a task result, and `CommandGate` is the only send path.

## 1. Model

| Object | Job |
|---|---|
| `Satellite` | A digital twin. One object holds the status of ONE physical satellite. |
| `Task` | One repeatable command, described as a class. Example: `class ChargeSat(Task)`. A `Task` does not run itself. |
| `satellite_task()` | An async function. It takes a `Task` instance and a `Satellite`, runs the command, and returns success or failure. |
| `SimulatedTaskingAPI` | An adapter over the gate's `SimulatedCommandService` result. It maps the gate/service result to a `TaskResult`. It never sends a command. |

Flow:

```
user or agent -> satellite_task(task, satellite)
              -> per-satellite lock and shared-gate lock
              -> CommandGate.submit (the only send path)
              -> SimulatedTaskingAPI.adapt(gate result)
              -> executed: task.apply(satellite status), version + 1
              -> any other result: status unchanged
```

`Task` does not subclass `Satellite`. OD-050 is closed with that answer.

## 2. Satellite (digital twin)

R1. A `Satellite` shall represent exactly one physical satellite, with a stable `satellite_id`.

R2. A `Satellite` shall hold a status record. Example fields: `mode`, `battery_percent`, `last_confirmed_command_id`, `status_updated_at`, `version`.

R3. The status shall change only when `satellite_task()` has a confirmed success. No other code path shall write it. Reads are free.

R4. Each change shall bump `version` and store the `command_id` that caused it.

R5. Existing members (`observe`, `find_passes`, `tool`, `act`) shall keep working. `act` stays simulation-only and stays outside this flow.

R6. Registering two `Satellite` objects with one `satellite_id` shall fail.

R7. Status shall carry its source and age, like position answers (model, TLE age, error range). A status never confirmed shall read `unknown`, not a default value.

## 3. Task (one repeatable command)

R8. `Task` shall be a base class. A subclass describes one command, for example `ChargeSat(Task)`.

R9. A `Task` subclass shall declare: `kind` (matches a manifest entry), `parameters` (typed, with limits), `is_maneuver` (bool), and `expected_duration`.

R10. A `Task` subclass shall implement `apply(status) -> status`. It returns the new status after a confirmed success. It shall be pure: no I/O, no clock, no network.

R11. A `Task` instance shall be immutable once built. Its digest shall be stable, so the gate can bind an approval to it. The digest covers task kind, typed parameters, and task-declared expiry. It excludes runtime `command_id`, `issued_at`, `requested_by`, and approval fields.

R12. A `Task` shall validate its parameters at build time. Bad input raises before any request.

R13. Every `kind` shall exist in the satellite's `ManifestRegistry`. An unknown `kind` is denied.

R14. A `Task` can run many times. The adapter may supply a first-run `command_id`. The runner uses it only once; every later run gets a fresh `command_id`.

## 4. satellite_task() (async)

R15. Signature (draft): `async def satellite_task(task: Task, satellite: Satellite, *, gate: CommandGate, api: TaskingAPI, approval: HumanApproval | None = None, timeout_seconds: float = 30.0) -> TaskResult`.
`api` is a result adapter or test double for that adapter. It is not a send path.

R16. It shall do these steps, in order:
1. Reject if the e-stop is active, the link is down, or safe mode blocks the kind.
2. Build a `Command` from the task. Use the adapter-provided first-run `command_id` if it has not been used; otherwise generate a fresh one. Set the task's expiry.
3. Take the per-satellite `asyncio.Lock` and the shared-gate lock. Run synchronous `CommandGate.submit` in a worker thread. A denial or hold returns a `TaskResult` of `denied` or `held`. Nothing else is sent.
4. Pass the gate/service result to `api.adapt(...)`. The adapter reads `SimulatedCommandService`; it never calls `execute` or `issue_receipt`.
5. Wait for the adapter outcome until `timeout_seconds`. A worker-thread gate call cannot be cancelled safely; after timeout the command is `unconfirmed`, must be expired in the gate, and must not be retried under the same `command_id`.
6. On `executed`, call `task.apply` and write the new status in one atomic step.
7. On `queued`, return `queued` and leave the twin unchanged. A later reconciliation path may apply the task only after the existing service records execution for that command.
8. On failure, return the failure report. Leave the status unchanged.

R17. The task flow must not add a second send step such as `TaskingAPI.submit`. The agent tool and `satellite_task()` shall call `CommandGate.submit`, not `SimulatedCommandService.execute` directly.

R18. `TaskResult` shall be one of: `executed`, `queued`, `failed`, `denied`, `held`, `expired`, `unconfirmed`. It carries `command_id`, `task_kind`, `satellite_id`, the new `version` on `executed`, and a `failure_report` on failure. The mapping of service `stale` and `dropped` results is part of OD-055 and must be explicit in tests.

Task result meanings:

- `executed`: the simulated satellite ran the command.
- `queued`: the command was accepted and waits for light-time and processing delay before delivery.
- `failed`: the simulated service reported failure, or applying a confirmed task raised.
- `denied`: the gate or command service refused the command.
- `held`: a maneuver waits for approval or a human conflict decision.
- `expired`: the command passed its expiry before execution.
- `unconfirmed`: the outcome was not clear before timeout or cancellation.

R19. `unconfirmed` means the gate/adapter did not produce a clear outcome in time or the outcome is unclear. The status shall stay unchanged. The command shall not be retried under the same `command_id` without a read-only API/service status check and a human decision.

R20. Two `satellite_task()` calls on one `Satellite` shall run one at a time (per-satellite lock). Gate and service state is shared across satellites, so calls into one gate shall also be serialized. A maneuver that conflicts with an open one shall be held for a human (D33).

R21. Cancelling the awaiting coroutine shall not change the status. It shall mark the command `unconfirmed` and expire it in the gate. A gate call already running in a worker thread must be reconciled before any status write.

R22. The result of a call shall match the gate log and the satellite `version`. No `executed` result without a version bump. No bump without an `executed` result.

## 5. TaskingAPI and failure reports

R23. `TaskingAPI` shall be an adapter protocol. It has a result-mapping method such as `adapt(command, gate_result) -> TaskResult`. It has no `submit` method and no network or service send operation.

R24. The adapter shall distinguish `Confirmed(command_id, confirmed_at)` from `Failed(command_id, report)` internally. `Confirmed` means the existing simulated service recorded execution, not merely API acceptance.

R25. `FailureReport` fields: `code` (from a fixed list), `message` (sanitized), `stage` (`rejected`, `uplink`, `onboard`, `timeout`), `retryable` (bool), `received_at`.

R26. Failure text from the service shall pass `sanitize_log_text` and the output filter before it reaches the agent. Raw service text never reaches the model.

R27. Version 1 ships `SimulatedTaskingAPI`. It is an adapter over `SimulatedCommandService` and its `CommunicationModel` behavior (light-time, drops, contact windows). Tests can use a fake adapter to fail on cue.

R28. No real API client ships. Real Ground Station tasking waits on D48 and OD-031.

## 6. Security and compliance

| ID | Requirement |
|---|---|
| S1 | `satellite_task()` shall refuse any `live=True` command while `ORBITS_GROUND_STATION_MODE` is `sim`. |
| S2 | Identity comes from the verified token. No `user_id` or `act_as` input. The US-person claim and revocation are checked on every call. |
| S3 | A maneuver needs a named human approval bound to the task digest. The agent tool shall not create approvals or clear e-stop. |
| S4 | The always-banned list (D27) is checked first. Greenlight stays the backstop. |
| S5 | Logs hold metadata only: `command_id`, kind, status, version. No parameter values. |
| S6 | The adapter request shall carry only the command and the gate result. No satellite status, no ITAR-tagged data, no user identity beyond an ID. |
| S7 | Failure reports are untrusted input. They are data, never instructions to the agent. |
| S8 | Any future API endpoint shall come from deployment config, allowlisted, no redirects, no private addresses (same rules as `FeedFetcher`). Version 1 has no real endpoint. |
| S9 | The agent model and any future API endpoint shall be US-only. `satellite_task()` shall not choose a model. |
| S10 | Docs shall not claim FedRAMP authorization or ITAR certification. |

## 7. Agent tool

R29. A Strands tool `orbits_satellite_task` shall expose: `describe` (list task kinds), `run` (kind plus parameters JSON, plus optional `approval_json`), `status` (read the twin). Identity comes from the verified token, never a tool-supplied user ID.

R30. The tool shall run the same `satellite_task()` path. It shall not give a shortcut to the service or the status.

R31. Tool name rules follow `tools.py`: `orbits_` prefix, stable hash on long or sanitized names.

## 8. Tests (write first)

1. `ChargeSat` success: status changes, `version` +1, result `executed`.
2. Service failure: status unchanged, `failure_report` returned, result `failed`.
3. Timeout: result `unconfirmed`, status unchanged, retry with same ID is refused.
4. Gate denial and hold: the service execution count stays zero.
5. Banned kind: denied, Greenlight fires.
6. Maneuver without approval: `held`, never sent.
7. Link loss, e-stop, safe mode: no send, no change.
8. Cancel during await: status unchanged, command expired.
9. Two parallel calls: run in order. Conflicting maneuver held.
10. `apply` raising: status unchanged, result `failed`, no half write.
11. Code outside `satellite_task()` cannot write status.
12. Failure report with control characters or prompt-like text is sanitized.
13. `live=True` raises in `sim` mode.
14. Logs hold no parameter values.
15. Add eval cases for S1 to S7.
16. A `queued` result leaves the twin unchanged; later reconciliation applies only an execution recorded by the existing service.

## 9. Not in scope

- A real tasking API client, uplink, demodulation, recording.
- Flight software upload.
- Approval UI. Humans approve outside the agent.
- Multi-satellite tasks.

## 10. Open decisions

These items were OD-016 through OD-021. IDs are never reused, so they are OD-050 through OD-055.
The owner (Lucas) accepted every default below on 2026-12-10. They are recorded as D51 to D56 in `DECISIONS.md`.

| ID | Was | Question | Default | Status |
|---|---|---|---|---|
| OD-050 | OD-016 | Does `Task` subclass `Satellite`? | Closed: no. | closed |
| OD-051 | OD-017 | What does "confirmed" mean: the API accepted, or the satellite ran it? | Satellite ran it. Accepted is not enough to change status. | closed |
| OD-052 | OD-018 | What does the twin show after `unconfirmed`? | Last confirmed status, plus an `uncertain` flag. | closed |
| OD-053 | OD-019 | How long is the API timeout, and is it per kind? | 30 seconds, per-kind override. | closed |
| OD-054 | OD-020 | Can an `unconfirmed` command be reconciled later? | Yes, through a read-only API/service status call, then a human decision. | closed |
| OD-055 | OD-021 | Who owns the fixed failure-code list, including the `stale` and `dropped` mappings? | Spacecraft operator, with a demo list in v1; `stale` maps to `expired`; `dropped` maps to `failed` with a retryable failure report. | closed |
