# Native CloudFormation templates

These are demo/reference templates. The agent does not deploy them, and no template contains real data, credentials, or a satellite command path.

## Validate locally

```bash
hatch run test tests/test_templates.py
cfn-lint templates/aurora-serverless.yaml templates/ground-station-contact.yaml
```

`tests/test_templates.py` runs cfn-lint and checks the private-network, encryption, auto-pause, and downlink-only boundaries. It never calls AWS.

## Aurora Serverless v2

`aurora-serverless.yaml` creates an Aurora PostgreSQL Serverless v2 cluster with:

- A private DB subnet group and security-group-only ingress.
- A customer-managed KMS key with rotation and managed Secrets Manager password.
- TLS enforcement, IAM database authentication, encrypted storage, and deletion protection.
- `MinCapacity: 0`, `MaxCapacity: 1`, and `SecondsUntilAutoPause: 86400`.

Supply private subnet IDs, a VPC ID, and a client security group. Set `EngineVersion` and `ParameterGroupFamily` to a supported pair. Review backup, deletion, and log-retention settings for the target account. The 24-hour pause is for disposable branch testing, not a production recommendation.

## Ground Station downlink

`ground-station-contact.yaml` creates a tracking config, an antenna downlink config, a private dataflow endpoint group, a dataflow endpoint config, and a downlink-only mission profile.

Supply private endpoint subnets, security groups, a Ground Station role ARN, and an authorized frequency plan. The default frequency values are examples from public AWS documentation, not a mission assignment. This template does not demodulate, decode, record, uplink, or command a satellite. It does not prove contact availability or link closure.
