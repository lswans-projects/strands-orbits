# Greenlight and AgentCore Gateway for contact reservations (design)

Status: built and unit tested; not run against a live Gateway. AWS Greenlight is in preview. To deploy, follow
[greenlight-setup.md](greenlight-setup.md). The rules Greenlight learns from are in
[greenlight/contact-procedure.md](greenlight/contact-procedure.md).

## Goal

Block the agent from reserving a Ground Station contact until a person has authorized it.
The block must sit outside the agent, so the agent cannot change or skip it.

## Why a Gateway is needed

Today the agent calls `boto3` from `groundstation.py`. Greenlight only checks calls that go
through an AgentCore Gateway (or run in a Strands Box). Calls made another way are not seen.

## Parts

| Part | Job |
|---|---|
| Agent (strands-orbits) | Plans passes. Calls tools only through the Gateway. No Ground Station write rights. |
| AgentCore Gateway | Single path for tool calls. Has a policy engine attached. |
| Lambda target `orbits-tools` | Holds `groundstation:ReserveContact` and `CancelContact`. Runs the checks below. |
| Greenlight policies (Dogwood) | Deny `reserve_contact` unless `check_authorization` returned true earlier in the same session. |
| Terminal approver (person) | Types the code. Writes a signed grant that the agent cannot write. |
| CloudWatch alarm | Fires on any denied `reserve_contact`. |

## Tools behind the Gateway

| Tool | Reads or writes | Notes |
|---|---|---|
| `plan_contacts` | read | `ListContacts`, coverage estimate |
| `check_authorization` | read | Returns `authorized: true` only if a live grant matches the candidate |
| `reserve_contact` | write | Needs a grant. Re-checks it inside the Lambda |
| `cancel_contact` | write | Always allowed for contacts this system made |

## Flow

1. The agent calls `plan_contacts`.
2. The person approves on the terminal. The CLI writes a grant (contact window, NORAD, profile, expiry, human id). It uses a role the agent does not have.
3. The agent calls `check_authorization`. The Lambda looks up the grant.
4. The agent calls `reserve_contact`. The Gateway policy engine asks: did `check_authorization` return true earlier in this session? If not, deny.
5. The Lambda checks the grant again, then reserves.

## What Greenlight enforces, and what the Lambda enforces

Greenlight cannot confirm a fact that no tool returns. A rule can also trust a value the agent supplies.
So the work is split.

| Rule | Where |
|---|---|
| `reserve_contact` only after `check_authorization` true, same session | Greenlight policy |
| NORAD id is 43013 | Greenlight policy (argument rule) and Lambda |
| Mission profile is the one downlink-only profile | Greenlight policy and Lambda |
| Contact length at most the existing cap | Greenlight policy and Lambda |
| Grant exists, matches this window, not expired, not used | Lambda only |
| Pending contact limit | Lambda only |

The Lambda stays the real check. Greenlight is the outside wall and the audit record.

## IAM

- Agent role: Gateway invoke only. Explicit deny on `groundstation:ReserveContact`.
- Lambda role: `ReserveContact`, `CancelContact`, read on grants, EventBridge Scheduler for the receiver.
- Grant writer: the person's terminal credentials only.

## Rollout

1. Check that the Greenlight power installs in Kiro (preview access).
2. Deploy the Gateway, Lambda and tools. Keep the terminal code on during rollout.
3. Attach a policy engine. Let Greenlight draft rules from this file and recorded `plan` and `reserve` traces.
4. Review each drafted rule. Run the engine in log-only mode. Compare denials to intent.
5. Switch to enforce. Add the deny alarm.
6. Remove the agent's direct `boto3` path to Ground Station.

## Known limits

- Greenlight is preview. Regions include `us-east-2`.
- The coding agent that runs Greenlight sends your documents and recorded tool calls to its model provider. Do not include account ids or role ARNs in sources you give it.
- Rules about a fact no tool returns are reported as not enforceable. `check_authorization` exists to give them one.
- The Gateway only sees calls routed through it. IAM must make that the only path.

## Opt-in principle

Greenlight is an optional feature, off by default (`strands-orbits features`). A plain install never
creates a cloud resource. The deploy scripts are separate commands the user runs on purpose, each
documented with its cost and a matching teardown. Nothing in the package calls a deploy for the user.
