# Greenlight guard: set up (optional)

This is optional and costs money while deployed. Skip it and strands-orbits works as before: a person types a
one-time code on the terminal before any reservation.

**Greenlight is fail-closed.** If you turn it on, `strands-orbits setup` also needs a Gateway URL and a grants table.
It calls `GetGateway` and refuses unless the Gateway is `READY`, has a policy engine, and that engine is in
`ENFORCE` mode. If any of that is missing, setup turns off both Greenlight and live Ground Station tasking rather
than run a downlink without the guard. It returns 2 in scripted setup. Run setup again after you finish the
Gateway. The same check runs when a session starts, so changing the engine back to `LOG_ONLY` blocks the guard.

With the guard on, the agent has no direct way to reserve. Its reserve call goes to an AgentCore Gateway. A policy
engine, written with AWS Greenlight, checks it. Then a Lambda that alone holds `groundstation:ReserveContact`
books the contact, but only for a window you approved.

```
agent --plan--> (local, read only)
agent --authorize--> you type the code --> grant written with YOUR credentials
agent --check / reserve--> Gateway (policy engine) --> Lambda --> uses the grant once --> Ground Station
```

Nothing in the Python package deploys any of this. You run each command yourself. Every command below is plain AWS CLI.
Replace the words in CAPITALS with your own values. The commands use `--region us-east-2`; keep one Region throughout.

## Before you start

- AWS Greenlight needs preview access and one of its Regions. `us-east-2` is on the list.
- Two AWS profiles. The AGENT profile runs strands-orbits. The APPROVER profile is yours and only writes grants. They can be two roles in one account.
- A Greenlight preview account is a test or development account first. Do not point it at production.

## 1. Turn the feature on

```
strands-orbits setup --enable greenlight --yes
```

This writes a choice file and nothing else. Until step 8, the agent refuses to start with a clear message.

## 2. Build and upload the Lambda zip

```
strands-orbits greenlight package --out orbits-gateway-tools.zip
strands-orbits greenlight create-bucket --bucket YOUR-BUCKET --profile APPROVER-PROFILE --region us-east-2
aws s3 cp orbits-gateway-tools.zip s3://YOUR-BUCKET/orbits-gateway-tools.zip --profile APPROVER-PROFILE --region us-east-2
```

`create-bucket` needs a globally unique bucket name. It creates the bucket in `APPROVER-PROFILE`'s account
with public access blocked, SSE-S3 encryption, versioning and bucket-owner-enforced ownership. It reuses the
bucket if that profile already owns it. It does not upload the zip.

## 3. Find the satellite ARN

```
aws groundstation list-satellites --profile APPROVER-PROFILE --region us-east-2
```

Use the ARN whose `noradSatelliteID` is 43013.

## 4. Deploy the grants table, Lambda, roles and policies

```
aws cloudformation deploy --stack-name strands-orbits-greenlight --template-file templates/greenlight-gateway.yaml --capabilities CAPABILITY_IAM --parameter-overrides MissionProfileArn=YOUR-MISSION-PROFILE-ARN SatelliteArn=YOUR-SATELLITE-ARN CodeBucket=YOUR-BUCKET --profile APPROVER-PROFILE --region us-east-2
aws cloudformation describe-stacks --stack-name strands-orbits-greenlight --query "Stacks[0].Outputs" --profile APPROVER-PROFILE --region us-east-2
```

To let the Lambda start and stop a receiver, add `ReceiverInstanceId=i-...` and `SchedulerRoleArn=...` (the output of
`templates/ground-station-tasking.yaml`) to `--parameter-overrides`.

Attach the two policies from the outputs:

- `AgentPolicyArn` goes on the AGENT profile's role. It can plan and call the Gateway. It is explicitly denied reserve, cancel and writing grants.
- `ApproverPolicyArn` goes on the APPROVER profile's role. It can only write grants.

## 5. Create the policy engine and the Gateway

```
aws bedrock-agentcore-control create-policy-engine --name orbits_contacts --profile APPROVER-PROFILE --region us-east-2
```

Copy `policyEngineArn` from the answer, and `GatewayRoleArn` from step 4.

```
aws bedrock-agentcore-control create-gateway --name orbits-contacts --role-arn YOUR-GATEWAY-ROLE-ARN --protocol-type MCP --authorizer-type AWS_IAM --policy-engine-configuration arn=YOUR-POLICY-ENGINE-ARN,mode=LOG_ONLY --profile APPROVER-PROFILE --region us-east-2
```

Start in `LOG_ONLY`. Wait until the Gateway status is `READY`:

```
aws bedrock-agentcore-control list-gateways --query "items[].[name,gatewayId,status,gatewayUrl]" --output text --profile APPROVER-PROFILE --region us-east-2
```

## 6. Add the tools as a Gateway target

```
strands-orbits greenlight target-config --lambda-arn YOUR-TOOL-FUNCTION-ARN > orbits-target.json
aws bedrock-agentcore-control create-gateway-target --gateway-identifier YOUR-GATEWAY-ID --name contacts --target-configuration file://orbits-target.json --credential-provider-configurations credentialProviderType=GATEWAY_IAM_ROLE --profile APPROVER-PROFILE --region us-east-2
```

The target name must stay `contacts`. The tool names the agent sees are `contacts___check_authorization`,
`contacts___reserve_contact` and `contacts___cancel_contact`.

## 7. Write the policies with Greenlight (you, in Kiro)

Greenlight runs as a power in Kiro CLI v3, on your own sign-in. Follow
[Setting up AWS Greenlight for Agents](https://docs.aws.amazon.com/greenlight/latest/userguide/setting-up.html), then:

1. Make a project folder and copy in `docs/greenlight/contact-procedure.md`. It is the source Greenlight learns the rules from.
2. In that folder, start `kiro-cli chat --v3` and say `govern my agent`. Choose **AgentCore Gateway** and the `orbits-contacts` Gateway.
3. Settle the clarifications. For the grant, choose **Don't trust the agent**: the Lambda checks the grant itself.
4. Read every drafted policy and the **Not enforceable** list. Type `approve`.
5. Type `enforce it in log only`. Run a few agent tasks (step 8). Ask `what would it have denied?`
6. When the denials match the procedure, type `promote`.

Do not start Kiro with `--trust-all-tools`: it would run Greenlight's approve and apply steps without asking.
Greenlight's coding agent sends your documents and recorded tool calls to its model provider. Keep account IDs and role ARNs out of them.

## 8. Point strands-orbits at the Gateway

Run the agent as the AGENT profile. Grants are written as the APPROVER profile.

```
export AWS_PROFILE=AGENT-PROFILE
export ORBITS_APPROVER_PROFILE=APPROVER-PROFILE
export ORBITS_GATEWAY_URL=YOUR-GATEWAY-URL
export ORBITS_GRANTS_TABLE=YOUR-GRANTS-TABLE
strands-orbits chat --msg "reserve the best Ohio pass tomorrow"
```

The agent sends the header `x-amzn-bedrock-agentcore-policy-session-id` with every Gateway call. Each task gets a new
session id, so a rule about earlier calls never carries over from one task to the next.

If `ORBITS_GREENLIGHT` is on but the Gateway URL or the table is missing, the agent refuses to start. It never falls
back to a direct reserve.

## Turn it off and clean up

```
strands-orbits setup --disable greenlight --yes
aws bedrock-agentcore-control delete-gateway-target --gateway-identifier YOUR-GATEWAY-ID --target-id YOUR-TARGET-ID --profile APPROVER-PROFILE --region us-east-2
aws bedrock-agentcore-control delete-gateway --gateway-identifier YOUR-GATEWAY-ID --profile APPROVER-PROFILE --region us-east-2
aws bedrock-agentcore-control delete-policy-engine --policy-engine-id YOUR-POLICY-ENGINE-ID --profile APPROVER-PROFILE --region us-east-2
aws cloudformation delete-stack --stack-name strands-orbits-greenlight --profile APPROVER-PROFILE --region us-east-2
```

Delete the policies before the engine, and the target before the Gateway. Greenlight leaves a CloudWatch dashboard and,
if you asked for one, a results bucket; see its
[clean-up page](https://docs.aws.amazon.com/greenlight/latest/userguide/clean-up.html).

## What was not tested

This was built against the AWS CLI shapes and the Greenlight docs. It has not been run against a live Gateway.
Check these on first use:

- The tool-name format the Lambda receives (`bedrockAgentCoreToolName`, `contacts___reserve_contact`).
- SigV4 signing with the service name `bedrock-agentcore` for an `AWS_IAM` Gateway, and the IAM action `bedrock-agentcore:InvokeGateway`.
- Whether Greenlight reports the "check before reserve" rule as enforceable on your Gateway.
- The local agent and the approver run on one computer. Greenlight and the grant table stop the model's tool calls, not code that you run yourself.
