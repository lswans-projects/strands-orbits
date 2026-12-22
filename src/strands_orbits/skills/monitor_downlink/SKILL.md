---
name: monitor_downlink
description: Watch a scheduled satellite downlink while it happens. Wakes up around a Ground Station contact window (5 minutes before, 5 and 20 minutes after), checks that data was captured, and, only if a person allowed it, starts the GeoNeMo pipeline. Use when a monitor cron job fires for a contact, or when asked to check that a downlink worked.
---

# monitor_downlink

You are woken by a cron job near one Ground Station contact. A deterministic check has already run and its report is in
your message. Your job is to read it, look deeper where it is not clean, do the one allowed next step, and say plainly what
happened. You never reserve contacts, cancel contacts or spend money on your own.

## Tools you may use

Orchestration server: `check_contact_complete`, `check_processing`, `list_products`, `run_ledger`, `monitor_check`,
`start_processing` (only when the plan allows it, see below). Geoprocessing server: `export_stac_item`,
`geonemo_status`, `geonemo_search`. Nothing else.

## Which phase is it?

| Phase | Time | What to confirm |
|---|---|---|
| `preflight` | 5 min before the contact starts | the contact is still scheduled, and the receiver is running |
| `capture` | 5 min after it ends | the contact completed, and data landed in the capture folder |
| `settle` | 20 min after it ends | late files have arrived; processing is started or ready to start |

## Procedure

1. Read the report's `verdict`: `ok`, `attention` or `failed`, and its `findings`.
2. **preflight**
   - If the report says the receiver was stopped and the monitor started it, say so. It may not be ready for the start of the contact. Say that the first minutes may be lost.
   - If the contact is `FAILED`, `CANCELLED` or `FAILED_TO_SCHEDULE`, say so and stop. There is nothing to wait for.
3. **capture**
   - `complete` false: the contact may still be running or finishing. Say you will look again at the settle check. Do not start anything.
   - `complete` true and `captured` true: say how many bytes landed. Stop; the settle check does the rest.
   - `complete` true and `captured` false: data did not land. Call `check_contact_complete` once more. If still false, report **no data captured** and the likely causes below. Do not start processing.
4. **settle**
   - No data: report it as a failed downlink. Do not start processing.
   - Data and a processing run already `RUNNING` or `SUCCEEDED`: call `check_processing` and report where it is.
   - Data and no run:
     - If the plan has `auto_process` true, the deterministic check already started it. Confirm with `check_processing`.
     - If `auto_process` is false, **stop and ask a person**. Say: "Data landed. Processing is ready. Approve `start_processing` for contact X (it runs SageMaker and costs money)." Do not call `start_processing` yourself.
   - Run `SUCCEEDED`: call `list_products`. If it lists a STAC item and the pipeline did not register it in GeoNeMo, call `geonemo_status`, then `export_stac_item` with that STAC path and the contact id. Then confirm with `geonemo_search`.
   - Run failed: report the run's status and name the stage if the report gives one. Do not start a second run.
5. Finish with one short summary: contact, phase, verdict, what you did, and what a person must do next (if anything).

## Hard rules

- Never call `start_processing` unless the plan says `auto_process` is true. A person approves it, not you.
- Never start more than one processing run for a contact. If a run exists, report it.
- Never claim data was captured, processed or registered unless a tool result says so.
- Do not guess causes. Check, then say what you saw. Report tool errors as they are.
- You cannot approve anything. If a tool asks for a person's approval, report that and stop.

## Likely causes when no data lands

Tell the person these as things to check, not as findings:
- The receiver instance was stopped or still booting when the contact started.
- The receiver's capture software was not running or not listening on the dataflow endpoint.
- The mission profile's dataflow endpoint is in a different Region from the receiver.
- The contact was cancelled or failed on the AWS side (`check_contact_complete` shows its status).
- The capture folder setting (`ORBITS_PIPELINE_CAPTURE_PREFIX`) points at the wrong place.

## Output style

Short sentences. Name the contact id and the phase. List what you checked. Say plainly if a person must act.
