# Monitor a downlink

A monitor wakes up around one Ground Station contact, five minutes either side, and makes sure the data landed. If you
allowed it, it also starts the GeoNeMo pipeline. It is a few cron entries on your own computer. No cloud resource is created.

```
preflight   5 min before the contact starts    still scheduled? receiver running? (starts it if stopped)
capture     5 min after it ends                completed? did data land in the capture folder?
settle      20 min after it ends               late files in? start processing (only if you allowed it)
```

Each wake-up runs `strands-orbits monitor run`. It does two things:

1. **The deterministic check.** Always runs, needs no model, and writes its result to the ledger.
2. **An agent**, unless you used `--no-agent`. It gets the report and follows the
   [`monitor_downlink` skill](../src/strands_orbits/skills/monitor_downlink/SKILL.md): it looks deeper when something is off, and
   explains it. If the agent cannot start (no model access, no network) the report still stands.

## Install one

Use the contact id from the reservation.

```
strands-orbits monitor install --contact CONTACT-ID
strands-orbits monitor list
```

Settings it needs (it saves the ones it finds in your environment for the cron job, never tokens or keys):
`ORBITS_PIPELINE_BUCKET`, `ORBITS_PIPELINE_CAPTURE_PREFIX`, `ORBITS_GS_PIPELINE_STATE_MACHINE_ARN`,
`ORBITS_GS_RECEIVER_INSTANCE_ID`, `AWS_PROFILE`, `AWS_REGION`. See [mcp-servers.md](mcp-servers.md).

### Let it start processing

Starting processing costs money (SageMaker). By default the monitor only says "ready to process" and waits for you.
To let it start by itself for this one contact, approve it once when you install:

```
strands-orbits monitor install --contact CONTACT-ID --auto-process
```

It shows what it will do and waits for a code you type. The approval covers that contact only. Even then it never starts a
second run, and never starts one for a contact that did not complete or has no captured data.

## Look and remove

```
strands-orbits monitor list
strands-orbits monitor cancel --contact CONTACT-ID
strands-orbits monitor run --contact CONTACT-ID --phase capture --force --no-agent
```

`--force` runs a check now, at any time. The monitor removes its own cron entries after the last check.

## Install the skill in your own agent

```
strands-orbits skill list
strands-orbits skill install monitor_downlink --to ~/.kiro/skills
```

Any agent harness that reads `SKILL.md` folders can use it. With Kiro Crew you can also schedule the wake-ups with its own
cron tool at the same times instead of using your crontab.

## How it behaves

| Question | Answer |
|---|---|
| What if my computer is off? | cron does not run. The check does not happen. The ledger shows no entry. Use `--force` later |
| What is the time zone? | cron lines use this computer's local time. The run checks the real UTC time, so a yearly repeat of a date cannot misfire |
| Who sees the result? | stdout (cron mails it if `MAILTO` is set) and the ledger at `~/.local/state/strands-orbits/ledger.jsonl` |
| Can it reserve or cancel a contact? | No. It has no tasking tools |
| What if capture files are named by time? | They are. The check counts files written during the contact window plus ten minutes of slack, at least `ORBITS_PIPELINE_MIN_CAPTURE_BYTES` in total |
| What can the agent do? | read checks, `monitor_check`, `export_stac_item` and, only with your approval for that contact, `start_processing` |

## Limits

- Tested with fakes. It has not run against a real contact.
- The receiver's software can be down while the instance is running. The check sees instance state and captured bytes, not the software.
- A late file (after the settle check) is not seen. Run `monitor run --force` again, or check by hand.
