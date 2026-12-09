# Task requirements

Status: tracked in git. Changes go through a pull request.

Scope: simulated satellites only. This is a demo or reference pattern. It is not FedRAMP-authorized,
ITAR-certified, or flight-ready (OD-044).

## Task flow (R15 to R20)

The agent tool `satellite_task` is async. `CommandGate.submit` is sync and is already the only send path: it
calls `SimulatedCommandService.issue_receipt` and `SimulatedCommandService.execute` itself
(`src/strands_orbits/command.py`). There is no separate `TaskingAPI.submit` step.

1. `satellite_task` builds a `Command` for one satellite.
2. It takes a per-satellite `asyncio.Lock` (R20). The gate has no lock of its own.
3. It runs `CommandGate.submit` in `asyncio.to_thread` while holding that lock.
4. `SimulatedTaskingAPI` is an adapter over `SimulatedCommandService`: it turns the gate's `CommandResult`
   into a `TaskResult`. It does not send anything itself.

## Task results

A `TaskResult` has one of these outcomes:

- `executed`: the simulated satellite ran the command.
- `queued`: the gate accepted the command and it waits for light-time and processing delay before delivery.
- `held`: a conflicting maneuver waits for a human.
- `denied`: the gate refused the command.

The gate can also return `stale` (command expired) and `dropped` (lost by the communication model). How these
map to a `TaskResult` is not decided yet.

## 10. Open decisions

These IDs were OD-016 to OD-021. OD-020 and OD-021 already exist in `OPEN-DECISIONS.md`, and IDs are never
reused, so the six items moved to OD-050 to OD-055.

| ID | Was | Question | Status |
|---|---|---|---|
| OD-050 | OD-016 | Not recovered. Owner to restore the original text. | open |
| OD-051 | OD-017 | Not recovered. Owner to restore the original text. | open |
| OD-052 | OD-018 | Not recovered. Owner to restore the original text. | open |
| OD-053 | OD-019 | Not recovered. Owner to restore the original text. | open |
| OD-054 | OD-020 | Not recovered. Owner to restore the original text. | open |
| OD-055 | OD-021 | Not recovered. Owner to restore the original text. | open |
