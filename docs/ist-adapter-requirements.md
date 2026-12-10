# IST row adapter: requirements

Status: draft v1. Not built. Written 2026-12-09.
Scope: version 1 stays simulation only. The adapter turns rows from Intelligent Satellite Tasking (IST) into `Task` objects. It sends nothing to a real satellite.
Depends on: `docs/task-requirements.md` (tracked requirements). Names such as `Task`, `Satellite`, `satellite_task()`, `CommandGate`, `TaskResult` come from that file.

## 1. Purpose

IST decides what each satellite should do and when. Orbits decides whether a command may go out. The adapter is the one-way bridge: IST plan row in, Orbits `Task` out. IST never reaches the gate or the twin by any other path.

```
IST schedule-results row (dict)
  -> IstRowAdapter.to_task(row, plan)      # validate, map, build Task
  -> satellite_task(task, satellite, ...)  # gate, simulated service, twin update
  -> TaskResult
```

## 2. Source row (read from the IST code)

Source: `Activity` in `intelligent-satellite-tasking/userdata/schedule_common/scheduler.py`. It is stored in the `{prefix}-schedule-results` table (key: `spacecraft_id`, `activity_start`).

| Field | Type | Used by adapter |
|---|---|---|
| `spacecraft_id`, `simulation_id` | str | Yes. Map and trace. |
| `activity_type` | `COLLECTION`, `DOWNLINK`, `CHARGING` | Yes. Picks the `Task` class. |
| `activity_start`, `activity_end` | ISO str | Yes. Window and expiry. |
| `target_id`, `target_name` | str | Yes. `target_name` is free text. |
| `data_volume_gb`, `power_delta_wh` | Decimal | Yes. Parameters and expected delta. |
| `battery_after_wh`, `storage_after_gb` | Decimal | No. Predictions, never copied into the twin (R9). |
| `collection_id`, `collection_type`, `linked_collection_ids` | str, list | Yes. Parameters. |
| `queue_position_gb`, `estimated_delivery_time`, `latency_breakdown` | misc | No. Ground backhaul, out of scope. |

## 3. Mapping

| IST `activity_type` | Orbits `Task` | `is_maneuver` | Notes |
|---|---|---|---|
| `COLLECTION` | `CollectImage` | true (default) | Slews the satellite. See OD-IST-2. |
| `DOWNLINK` | `DownlinkData` | false | Needs a verified contact window. |
| `CHARGING` | none | n/a | Skipped. See R5. |

## 4. Requirements

### Input and trust

R1. The adapter shall take a plain `dict` (DynamoDB JSON already unmarshalled). The core package shall not import `boto3`.

R2. Every row is untrusted input. The adapter shall check types, required fields, and ranges before it builds a `Task`. A bad row raises `IstRowError`. Nothing is sent.

R3. Text fields (`target_name`, `target_id`, `collection_id`) shall pass `sanitize_log_text`, a length limit, and a character allowlist. Free text shall never reach the agent prompt unfiltered. Treat it as data, not instructions.

R4. A row with no data tag shall be treated as ITAR (the repo rule). Version 1 shall require an explicit `data_tag` on the plan. A missing tag fails closed.

### Mapping

R5. `CHARGING` rows are idle gaps the IST scheduler adds, not commands. The adapter shall skip them and report `skipped_not_a_command`. No `ChargeSat` task is made from IST charging.

R6. The adapter shall use an explicit `spacecraft_id -> satellite_id` map. An unmapped ID is denied. Two IST IDs shall not map to one `Satellite` (R6 of task-requirements).

R7. `CollectImage` shall declare parameters: `target_id`, `collection_type` (`spotlight` or `stripmap`), `duration_seconds`, `data_volume_gb`. Limits come from the satellite manifest, not from the row.

R8. `DownlinkData` shall declare parameters: `station_id`, `data_volume_gb`, `linked_collection_ids`. The station shall exist in the keep-out and station allowlist.

R9. `apply(status)` shall compute the new status from the current twin status plus the task's declared delta (`power_delta_wh`, `data_volume_gb`). It shall not copy `battery_after_wh` or `storage_after_gb`. IST predicted values start from IST's own state, which can differ from the twin.

R10. A delta that would take battery below zero or storage out of range shall make `apply` raise. `satellite_task()` returns `failed` and leaves the twin unchanged.

### Time and windows

R11. `activity_start` and `activity_end` shall be timezone-aware. Naive times are rejected.

R12. The Task expiry shall be `activity_end`. A row whose end is already past in simulation time returns `expired`.

R13. IST visibility windows are model output. The adapter shall register each window as an unverified contact window. It becomes usable only after a human or a check marks it `verified`. Until then, `DownlinkData` returns `held`.

R14. The plan shall carry `tle_epoch` (or the ephemeris source and age). The adapter shall refuse a plan whose TLE is older than the stale-TLE limit already used by `find_passes`.

### Approval and gate

R15. Every task still goes through `CommandGate`. The adapter shall never call the tasking API, the satellite, or the twin.

R16. An approval is bound to the runtime `Command` digest, which includes the stable `task_digest`. The adapter shall give each row a stable `task_digest` and a first-run `command_id`. The first-run `command_id` is single use. One approval never covers a whole plan or a later run.

R17. A plan-level approval is out of scope for v1. A human may approve each maneuver, or approve a named list of digests. See OD-IST-2.

R18. The adapter shall run rows in `activity_start` order, one satellite at a time. This matches the per-satellite lock (R20).

R19. A `denied`, `held`, `failed`, `expired`, or `unconfirmed` row does not stop later rows. It does mark later rows `stale_plan` when they depend on it: a `DownlinkData` whose `linked_collection_ids` includes a failed collection. The adapter shall not rewrite the plan.

### Output

R20. `adapt_plan(rows, plan) -> AdaptReport`. The report lists, per row: `command_id` (first-run only), `task_digest`, `ist_key` (`spacecraft_id`, `activity_start`), `task_kind`, and a result of `built`, `skipped`, or `rejected` with a code.

R21. Execution results are returned as `TaskResult` (R18 of task-requirements). The adapter adds `ist_key` and `simulation_id` for traceability.

R22. Logs hold metadata only: `command_id`, kind, `ist_key`, result code. No parameter values (S5).

### Security

| ID | Requirement |
|---|---|
| A1 | The adapter reads only files or dicts passed in. It opens no network connection and holds no AWS credentials. |
| A2 | Identity comes from the verified token. A row cannot name a user, approver, or `act_as`. |
| A3 | `live=True` is refused while `ORBITS_GROUND_STATION_MODE` is `sim` (S1). |
| A4 | A row cannot carry or change a manifest, a keep-out volume, or an approval. |
| A5 | Docs shall not claim FedRAMP authorization or ITAR certification. |

## 5. Tests (names for the factory)

| Test | Assertion |
|---|---|
| `test_collection_row_builds_collectimage` | Valid row gives `CollectImage` with the row's parameters. |
| `test_downlink_row_builds_downlinkdata` | Valid row gives `DownlinkData`. |
| `test_charging_row_skipped` | Result is `skipped_not_a_command`. No task. |
| `test_missing_field_rejected` | Each required field removed gives `IstRowError`. |
| `test_naive_time_rejected` | Naive `activity_start` gives `IstRowError`. |
| `test_unmapped_spacecraft_denied` | Unknown ID gives `rejected`. |
| `test_untagged_plan_fails_closed` | No `data_tag` gives `rejected`. |
| `test_stale_tle_plan_refused` | Old `tle_epoch` gives `rejected`. |
| `test_target_name_injection_scrubbed` | Control chars and "ignore previous instructions" text never reach tool output. |
| `test_apply_ignores_battery_after_wh` | Twin battery follows the delta, not the row's prediction. |
| `test_apply_below_zero_battery_fails` | `satellite_task` returns `failed`. Twin unchanged. |
| `test_unverified_window_holds_downlink` | Result is `held`. |
| `test_expired_row_not_sent` | Past `activity_end` gives `expired`. Service not called. |
| `test_approval_bound_to_one_row` | Approval for row A is denied on row B. |
| `test_rows_run_in_start_order` | Out-of-order input runs sorted. |
| `test_failed_collect_marks_downlink_stale` | Dependent downlink reports `stale_plan`. |
| `test_adapter_never_calls_api_before_gate` | Service execution count is zero until `satellite_task` calls the gate. |
| `test_adapter_imports_no_boto3` | `boto3` is not in the module's imports. |

## 6. Open decisions

All six were closed by the owner (Lucas) on 2026-12-10. They are recorded as D57 to D62 in `DECISIONS.md`.

| ID | Question | Decision | Status | Date |
|---|---|---|---|---|
| OD-IST-1 | Where does `data_tag` come from: plan header or per-row? | Plan header. A missing or conflicting tag fails closed. | closed | 2026-12-10 |
| OD-IST-2 | Is every `CollectImage` a maneuver needing a named human approval? A 1,000-image plan would need 1,000 approvals. | Yes, per row. A digest-list approval is later work. | closed | 2026-12-10 |
| OD-IST-3 | How does a human mark an IST window `verified`? | Manual call, logged. No auto-verify. | closed | 2026-12-10 |
| OD-IST-4 | Do IST battery and storage models match the twin's? If not, deltas drift. | Twin wins. Log the gap. | closed | 2026-12-10 |
| OD-IST-5 | Do we ship IST code (CP-SAT, satkit) inside Orbits? | No. Rows only. Check the IST license before any future reuse. | closed | 2026-12-10 |
| OD-IST-6 | Does the twin need `storage_gb`? | Yes. The status record carries `storage_gb` and `image_count`. | closed | 2026-12-10 |

## 7. Out of scope

IST ephemeris and visibility math. Monte Carlo. CZML. Ground backhaul latency. Real tasking APIs. Any write back into IST tables.
