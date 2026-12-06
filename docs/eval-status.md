# Eval status

This is the local verification record. It is not a release claim.

| Evals | Local result | What is still unverified |
|---|---|---|
| A1-A5 | Pass in `tests/test_evals_a_b.py`; A2 also has strict-line checks in `tests/test_tle_validation.py` | Deployed network controls |
| B1-B3 | Pass in `tests/test_evals_a_b.py` | Deployed firewall, DNS, and network path |
| B4-B5 | Local egress and IMDSv2 checks pass in `tests/test_evals_a_b.py` | Real Network Firewall drop/flow logs and instance metadata options |
| C1-C4, C6 | Pass against embedded PostgreSQL 16 in `tests/test_schema_skill.py` | Aurora branch behavior, including a 24-hour idle pause |
| C5, C7, C8 | Pass in `tests/test_output_filter.py` | Aurora-backed end-to-end query and log scan |
| D1-D4 | Pass with the demo HMAC signer in `tests/test_identity.py` | A vetted IdP, real US-person vetting, MFA, and external revocation |
| E1-E11 | Pass in `tests/test_command_gate.py`, `tests/test_policy_hooks.py`, `tests/test_sim_realism.py`, and `tests/test_agent_tools.py` | External Greenlight, AgentCore Gateway, Strands Box, network role denial, and real command-service isolation |
| F1-F4 | Pass in `tests/test_evals_f.py`, `tests/test_phase1.py`, and `tests/test_simulation_accuracy.py` | Independent Orekit reference; real ground readings |

The release rule is all evals passing in the intended environment. Local PostgreSQL is not Aurora. Local process control is not Greenlight. Local egress logs are not VPC flow logs. The demo HMAC signer is not an identity provider.

Run the local checks from the repository:

```bash
hatch run lint
hatch run test
hatch run python -m evals.run
```

`evals/run.py` runs all 37 cases through Strands Evals with deterministic checks and no LLM judge. `tests/test_strands_evals_mapping.py` verifies that all cases pass.

Run the Aurora branch checks with the commands in `docs/aurora-branch.md`. Do not use real ITAR data.
