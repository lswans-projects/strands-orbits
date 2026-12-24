# Prompt: IST planner + Strands Orbits gate, data flow to task list

You are a coding agent. Read this description of the data flow and turn it into a development task list. Do not write code yet.

## Context

There are two codebases.

- **IST (Intelligent Satellite Tasking)** is at `intelligent-satellite-tasking/`. It already exists and was written by an AWS A&S solutions architect. It is a batch mission planner, deployed with Terraform. It computes ephemeris (orbit positions) and visibility windows, then schedules collections and downlinks for each spacecraft. Treat it as an upstream system. Do not modify it.
- **Strands Orbits** is at `strands-orbits/`. It is a Python package that lets a Strands agent task simulated satellites safely. Version 1 is simulation only. Its CloudFormation templates are in `templates/`.

Read these files before you plan:

- `strands-orbits/docs/task-requirements.md`: the `Task`, `Satellite` digital twin, `satellite_task()` and `TaskingAPI` requirements (R1-R31, S1-S10).
- `strands-orbits/docs/ist-adapter-requirements.md`: the IST row adapter requirements (R1-R22, A1-A5, tests, OD-IST-1 to OD-IST-6).
- `strands-orbits/README.md`: what is already built (CommandGate, CommunicationModel, IdentityService, AuroraSchemaSkill, ToolOutputFilter, FeedFetcher, templates).
- `strands-orbits/docs/architecture/ist-orbits-model.json`: the diagram model this description is based on.
- `intelligent-satellite-tasking/userdata/schedule_common/scheduler.py`: the `Activity` dataclass, which is the source row shape.

## Hard constraints (apply to every task)

1. No path may send a command to a real satellite. `ORBITS_GROUND_STATION_MODE=sim` blocks `live=True`. The tasking API is simulated.
2. Data flows one way, from IST to Orbits. Orbits never writes back into IST tables.
3. Every command passes `CommandGate` before any API call. A maneuver needs a named human approval bound to the task digest. The agent cannot create approvals or clear the e-stop.
4. Untagged data is treated as ITAR. Fail closed.
5. Identity comes from a verified token with a `us_person` claim. Revocation is checked on every call. A caller cannot pass `user_id` or `act_as`.
6. Logs hold metadata only (command_id, kind, status, version). No parameter values.
7. The target is a simulated GovCloud account, deployed with CloudFormation. No Amplify. CloudFront is not available in GovCloud. Mark every service you rely on with "verify GovCloud availability" unless the repo already confirms it.
8. The core package must not import `boto3`. AWS calls live in separate deployment code.
9. Do not claim FedRAMP authorization or ITAR certification anywhere.

## Data flow

Each stage lists the AWS service, the data in, the data out, and whether it exists or is proposed.

### Stage 1. Planning request (IST, exists)

- A mission planner sends a scenario JSON (spacecraft, TLEs, targets, ground stations, constraints) to **Amazon API Gateway** `POST /ScheduleManager`. It is protected by an API key.
- An **AWS Lambda** schedule orchestrator creates a `simulation_id`. It seeds ground station state in **Amazon DynamoDB**. It sends one message per spacecraft to an **Amazon SQS FIFO** queue.

### Stage 2. Scheduling (IST, exists)

- A schedule-spacecraft **Lambda** reads visibility windows from the DynamoDB `visibility` table. It runs the greedy or OR-Tools CP-SAT optimizer and tracks battery, storage and image count.
- It writes `Activity` rows to the DynamoDB `schedule-results` table. The key is `spacecraft_id` + `activity_start`.
- Row fields: `activity_type` (COLLECTION, DOWNLINK, CHARGING), `activity_start`, `activity_end`, `target_id`, `target_name`, `data_volume_gb`, `power_delta_wh`, `battery_after_wh`, `storage_after_gb`, `collection_id`, `collection_type`, `linked_collection_ids`.

### Stage 3. Plan hand-off (boundary, proposed)

- An Orbits deployment component reads `schedule-results` rows for one `simulation_id`. It uses a read-only IAM role scoped to that one table.
- It unmarshals the DynamoDB JSON into plain dicts. It attaches plan metadata: `data_tag`, `tle_epoch`, and the `spacecraft_id -> satellite_id` map.
- It passes the dicts to the core adapter. This is the only point where IST data enters Orbits.

### Stage 4. Adapt rows to Tasks (Orbits core, proposed)

- `IstRowAdapter` validates each row. It checks types, ranges, timezone-aware times, a known satellite, a present `data_tag` and a fresh TLE. It scrubs free text such as `target_name`.
- COLLECTION becomes `CollectImage`. DOWNLINK becomes `DownlinkData`. CHARGING is skipped.
- Output: an `AdaptReport` plus immutable `Task` objects, each with its own `command_id` and digest.
- Runtime: **AWS Fargate** on Amazon ECS. This is the one shipped container, and hobbyists can also run it locally.

### Stage 5. Agent and identity (proposed)

- The operator signs in through a vetted IdP. A candidate is **Amazon Cognito**. Verify it in GovCloud, or use an existing agency IdP.
- The Strands agent runs in **Amazon Bedrock AgentCore Runtime** (verify GovCloud). It uses a US-only **Amazon Bedrock** model (verify GovCloud model availability).
- The agent has read-only planning tools: describe the plan, describe tasks, and read twin status. It also has the gate tool. It cannot reach the tasking API or the twin directly.

### Stage 6. Ground contact windows (proposed)

- **AWS Ground Station** is defined downlink only, in `templates/ground-station-contact.yaml`. Its dataflow endpoint group streams to a private receiver (an EC2 instance at a parameter IP) in a private subnet.
- IST visibility windows are model output. They are registered with `CommunicationModel` as unverified. A human or a check marks them verified. Only verified windows let `DownlinkData` proceed. Until then it returns `held`.

### Stage 7. Gate (Orbits core, exists; integration proposed)

- `CommandGate` checks the banned list, manifest, parameters, keep-out, power, conflicts, link state and e-stop. It also checks the human approval bound to the task digest.
- A human approver signs approvals out of band.
- The gate writes decision metadata to the audit log. Proposed service: **AWS CloudTrail** plus a CloudWatch Logs group with KMS encryption and long retention.

### Stage 8. Simulated tasking (proposed)

- Only after the gate approves, `satellite_task()` awaits `SimulatedTaskingAPI.submit(command)`. The simulated API uses `CommunicationModel` (light-time, drops, contact windows).
- The outcome is `Confirmed` or `Failed(FailureReport)`. Failure text is sanitized and treated as data.
- There is no network path to a real satellite.

### Stage 9. Digital twin update (proposed)

- On `Confirmed`, `task.apply(status)` computes the new status from the twin's current status plus the task's declared delta. It never copies IST's `battery_after_wh` or `storage_after_gb`.
- The new status is written atomically, with a `version` bump and the `command_id`. Storage is **Amazon Aurora PostgreSQL Serverless v2** (`templates/aurora-serverless.yaml`) through masked views. KMS, TLS, the Secrets Manager DBA password and no public access are already in that template.
- On any other result, the twin is unchanged. A failed collection marks its dependent downlinks `stale_plan`.

### Stage 10. Results back to the agent and the operator (proposed)

- `TaskResult` rows go through `ToolOutputFilter` before they reach the model. That means scoped rows, rounded values and redacted errors.
- The dashboard (on the same Fargate service behind an internal ALB with OIDC auth) shows the plan, each row's result and the twin status.

## Network and trust boundaries

- IST and Orbits are in one account and region, but in separate stacks. The only crossing is the read-only table read in Stage 3.
- All Orbits compute runs in private subnets. Use VPC endpoints for DynamoDB, Bedrock, Secrets Manager, CloudWatch Logs and ECR. Use no NAT for agent traffic, or put AWS Network Firewall in front of it.
- Nothing is public. Use SSM Session Manager, not SSH.

## What the task list must contain

Output a markdown task list grouped by stage (1-10), plus one "Cross-cutting" group. For each task give:

- `id` (for example `S4-T2`), a title, and the stage.
- `type`: core-python, deployment-cfn, test, doc, or decision.
- `depends_on`: a list of task ids.
- `files`: the paths to create or change. Use existing paths where they exist.
- `acceptance`: one to three checkable statements. Name the test or the command, for example `pytest tests/test_ist_adapter.py::test_charging_row_skipped`.
- `exists`: yes or no. Say whether the code already exists in the repo, after you check.

Rules:

- Start from the core adapter and `satellite_task()` with the simulated API. That work needs no AWS account. Put the deployment tasks after it.
- Turn each open decision (OD-016 to OD-021 and OD-IST-1 to OD-IST-6) into a `decision` task that blocks the tasks depending on it.
- Turn every "verify GovCloud" item into its own `decision` task.
- Do not add tasks for Stages 1-2. IST is upstream, so list only what Orbits needs from it (the row shape, read access, a sample fixture from `scenarios/capella.json`).
- Keep each task small enough for one pull request.
- If anything here contradicts the requirement docs, follow the docs and list the conflict at the top.
