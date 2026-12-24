# Live Ground Station tasking

> **Confirmed data destination.** Every reservation needs one: an existing S3 recording bucket
> (`aws-groundstation-*` with a delivery role), or a running, SSM-online EC2 receiver. S3 alone is enough.
> Otherwise the tasker and the Greenlight Lambda refuse the contact and nothing is reserved.

Plan a real AWS Ground Station downlink of NOAA-20 / JPSS-1 (VIIRS direct broadcast) over a region, reserve it after you approve, and follow it to a GeoNeMo record and GeoTIFF layer.

This is opt-in and separate from the simulation. It is not FedRAMP-authorized, ITAR-certified, or production-ready. It uses public-broadcast data only.

## What it can and cannot do

| It can | It cannot |
|---|---|
| Read AWS Ground Station windows (`ListContacts`, status AVAILABLE) for one station and one satellite | Command or uplink to any satellite |
| Estimate which windows should see a region (SGP4 plus a nominal swath) | Promise coverage, clear sky, or data quality |
| Reserve one downlink contact after you type a one-time code on the terminal | Reserve without that code. The model cannot answer the prompt |
| Start and stop the receiver around the contact (EventBridge Scheduler) | Touch any other instance |
| Cancel contacts that carry its own tags | Cancel anyone else's contacts |
| Report the contact, receiver, pipeline run and GeoNeMo record | Demodulate in this package. The managed demod receiver does that |

## Safety checks, in code

- Mission profile must be the configured ARN and every config must be a reviewed downlink or delivery type. Any `uplink` config, or an unknown type, is refused.
- Only NORAD 43013 is allowed. The orbit record must be for that satellite.
- A contact is at most `ORBITS_GS_MAX_CONTACT_SECONDS` (default 900), at most `ORBITS_GS_MAX_PENDING` (default 3) can be pending in AWS, and it must start more than 2 minutes out.
- The approval text states the station, time, length, estimated coverage, that AWS bills per contact minute, the receiver it will start, and whether it will enable the pipeline rule. The code you type is derived from the whole request.
- If scheduling the receiver fails after a reservation, the reservation is cancelled.
- Reservations carry the tags `orbits-request` and `orbits-approved-by`. The IAM policy in `templates/ground-station-tasking.yaml` only allows reserving with those tags and cancelling contacts that have them. IAM cannot scope `ReserveContact` to a mission profile or satellite, so the tool does.

## Set up

1. Run `strands-orbits setup`. EC2 managed demodulation is on by default, so setup deploys the receiver,
   mission profile, and dataflow endpoint, then saves the mission profile ARN. Use
   `--no-deploy-managed-demod` to skip this and use your own stacks.
2. Deploy the permissions:

   ```bash
   aws cloudformation deploy --stack-name strands-orbits-gs-tasking \
     --template-file templates/ground-station-tasking.yaml --capabilities CAPABILITY_IAM \
     --parameter-overrides MissionProfileArn=<arn> ReceiverInstanceId=<i-...> \
       PipelineRuleName=<rule> PipelineStateMachineName=<name>
   ```

   Attach the `OperatorPolicyArn` output to the person or role that runs the chat. The template attaches nothing.
3. Set the environment:

   | Variable | Meaning |
   |---|---|
   | `ORBITS_GS_LIVE=true` | Turn the module on. Default off |
   | `ORBITS_GS_MISSION_PROFILE_ARN` | Required |
   | `ORBITS_GS_REGION`, `ORBITS_GS_STATION` | Default `us-east-2`, `Ohio 1` |
   | `ORBITS_GS_RECEIVER_INSTANCE_ID`, `ORBITS_GS_SCHEDULER_ROLE_ARN` | Set together. Enables receiver start and stop |
   | `ORBITS_GS_PIPELINE_RULE`, `ORBITS_GS_PIPELINE_STATE_MACHINE_ARN` | Optional. Enable the rule on request, and read runs |
   | `ORBITS_GS_GEONEMO_URL`, `ORBITS_GS_GEONEMO_TOKEN` | Optional. A loopback GeoNeMo API (an SSM port forward) for `status` |
   | `ORBITS_GS_GEONEMO_MCP_URL` | Optional. Gives the chat every GeoNeMo MCP tool, plus skills |
   | `ORBITS_MODEL_ID` | Optional Bedrock model id for the chat |

4. Run `orbits-chat`.

## The flow

```text
you ask  ->  plan (real windows, estimated coverage)  ->  you pick one  ->  reserve
         ->  YOU type the code on the terminal        ->  ReserveContact + receiver schedules
         ->  receiver starts  ->  contact  ->  contact COMPLETED
         ->  EventBridge rule starts the processing pipeline (if enabled)
         ->  products in S3  ->  GeoNeMo catalog record + GeoTIFF layer
         ->  status shows each step
```

## Limits and what is not verified

- A real reservation followed by a full contact and pipeline run has not been run by the agent. Planning was run against a real account (read-only).
- Coverage is a model estimate. The swath half-width is a nominal 1,500 km. Direct broadcast only sees what the satellite looks at while it is in view of the station, so regions far from the station never qualify.
- The orbit record can be up to about 96 hours old at the far end of a 72 hour plan; the candidate shows the age and the error range.
- The receiver image must start its receiving service on boot. That was not verified here.
- AWS bills per contact minute and for the receiver instance. Check current pricing before approving.
- The `status` lookups are best effort. One failing lookup is reported and does not hide the others.

## One-line launch director

```
pip install -e .
strands-orbits init-director agent.py
strands-orbits chat --launch-director agent.py --msg "reserve the best Ohio pass tomorrow"
```

- `agent.py` is trusted code. Read it before you run it. It may define `SYSTEM_PROMPT_EXTRA`, `tools(ctx)` or `TOOLS`, and `build(ctx)`. It cannot replace `orbits_ground_station`.
- "Best pass" is the first `plan` candidate: highest estimated coverage, then closest approach.
- You still type the approval code on the terminal before any reservation.
- Ask for geospatial analysis in the prompt. GeoNeMo, not strands-orbits, is the place for buffers, joins and raster math. The example below is for a GeoNeMo agent that has the right tool or skill:
  > After the pass is registered, create a 1 km Euclidean buffer around the main highways in it, using OpenStreetMap data with ODbL attribution, and add it to the map.
- `strands-orbits plan --region=-84.9,38.4,-80.5,42.0` lists windows with no model and no reservation.

## More than one ground station

JPSS-1 sends its imagery live. A contact sees the area around the station, so the station decides what the picture shows.

```
export ORBITS_GS_EXTRA_STATIONS="Oregon 1,Stockholm 1"
strands-orbits plan --region=-125,42,-120,47 --hours 36
```

- `plan` asks every listed station (the primary `ORBITS_GS_STATION` first, up to 6) and ranks all windows together by estimated coverage. Each candidate names its station.
- One station that cannot be queried is skipped and listed as `stations_not_queried`. If none can be queried, `plan` fails.
- The pending-contact cap counts all stations together.
- Reserving at a station other than the primary shows a warning in the approval box. It uses the same mission profile and satellite as before.
- The mission profile must be able to deliver data from each station. Your receiver and dataflow endpoint sit in one Region. Check AWS Ground Station cross-Region data delivery before you reserve at a station in another Region. Nothing here checks it for you, and a wrong delivery path wastes a paid pass.
- With the Greenlight guard on, pass the same list to the Lambda with the `AdditionalGroundStations` template parameter. A grant covers one station and one window.
- List the stations your satellite can use with `aws groundstation list-satellites`.

## Saved AWS setup

`strands-orbits setup` saves the AWS profile, Region, mission profile, receiver and scheduler role in
`~/.config/strands-orbits/aws.toml` (mode 0600). No credentials are saved. Shell variables still win.
Live tasking is blocked until that profile works and the mission profile is set. See
[features.md](features.md) and `strands-orbits skill show setup`.

## Receiver networking and recordings

The EC2 receiver reaches SSM and S3 through VPC endpoints by default (`CreateVpcEndpoints=Yes`). This works in
private subnets, in accounts that turn on VPC Block Public Access, and in GovCloud. It costs about $22 a month for
the three interface endpoints. Set `CreateVpcEndpoints=No` only if the subnet has working internet access. The stack
then adds an Elastic IP (about $3.65 a month) instead.

Before any contact is reserved, run `AWS_PROFILE=<admin profile> strands-orbits managed-demod verify`. It starts the
receiver, waits for SSM, checks the capture service, stops the receiver, and records a 24-hour proof that Greenlight
requires.

The S3 recording on the mission profile stores raw digital IF samples (UDP 4991). It is an archive. The pipeline
decapsulates demodulated frames from the EC2 receiver (UDP 50000), so it cannot process the S3 recording without a
demodulator.
