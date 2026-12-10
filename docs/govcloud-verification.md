# GovCloud service verification

Research date: 2026-12-09. Sources are official AWS documentation unless noted.
This is evidence for decision tasks. It is not a deployment claim, and nothing here has been tested in a GovCloud account.

Owner rulings, 2026-12-10 (see `DECISIONS.md`):

- D63: the target Region is `us-gov-west-1`, because AgentCore Runtime is not available in `us-gov-east-1`.
- D64: the Ground Station template stays commercial-only. No GovCloud Ground Station deployment is claimed.

## Service matrix

| Area | Finding | Source |
|---|---|---|
| DynamoDB | Available in both GovCloud Regions. Use a gateway VPC endpoint, not PrivateLink. Global tables with multi-Region strong consistency and console Export Table are unavailable. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-ddb.html and https://aws.amazon.com/about-aws/whats-new/2018/07/vpc-endpoints-for-amazon-dynamodb-now-available-in-aws-govcloud-/ |
| ECS on Fargate | Available in both Regions. EKS on Fargate is unavailable. FIPS 140-2 on Fargate was announced for GovCloud. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-fargate.html |
| ECR | Available in both Regions. Public registries, global auth tokens, and Public Gallery are unavailable. Pull-through cache stays within the partition. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-ecr.html |
| Aurora PostgreSQL Serverless v2 | Available in both Regions. Scale-to-zero auto-pause is unavailable. Use a minimum of 0.5 ACU and omit `SecondsUntilAutoPause`. Cross-Region replicas and cross-Region snapshot copy are unavailable. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-aurora.html and https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/Concepts.Aurora_Fea_Regions_DB-eng.Feature.ServerlessV2.html |
| Secrets Manager | Available in both Regions. Managed External Secrets are unavailable. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-asm.html |
| KMS | Available in both Regions. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-kms.html |
| EC2 and Systems Manager | Available in both Regions. Session Manager is not listed as unavailable. Change Manager and Incident Manager are unavailable. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-ec2.html and https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-ssm.html |
| VPC and Network Firewall | Available in both Regions. Network Firewall OpenSearch dashboard is unavailable. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-vpc.html and https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-nf.html |
| Cognito | User pools and identity pools are available in both Regions. FIPS-only endpoints. Custom user-pool domains, Pinpoint integration, Cognito Sync, and point-in-time recovery are unavailable. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-cog.html |
| Bedrock AgentCore Runtime | Available only in `us-gov-west-1`. Runtime Instances, Gateway, Identity, Memory, Observability, Evaluations, and Policy are listed. microVM V2 is unavailable. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-bedrock-agentcore.html and https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html |
| AgentCore VPC | Supported in `us-gov-west-1`. Public subnets give no internet access; use private subnets with a NAT route or required VPC endpoints. | https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html |
| Bedrock models | Broadest model set in `us-gov-west-1`. `us-gov-east-1` is mostly Geo cross-region. Verify the exact model, inference profile, and compliance scope before use. | https://docs.aws.amazon.com/bedrock/latest/userguide/models-region-compatibility.html and https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-bedrock.html |
| ALB | All load balancer types are available in both Regions. `authenticate-cognito` is unavailable. Generic `authenticate-oidc` is unconfirmed. | https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-elb.html |
| Ground Station | No `us-gov-west-1` or `us-gov-east-1` endpoint is listed. No GovCloud antenna or dataflow support is documented. | https://docs.aws.amazon.com/general/latest/gr/gs.html and https://docs.aws.amazon.com/ground-station/latest/ug/aws-ground-station-antenna-locations.html |
| CloudTrail and CloudWatch Logs | Both are available in both Regions. CloudWatch Logs is HTTPS-only; Live Tail and `logGroupNamePattern` are unavailable. Keep controlled data out of names and tags. | https://docs.aws.amazon.com/general/latest/gr/ct.html and https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-cwl.html |
| Upstream API Gateway, Lambda, SQS | Endpoints are documented in both Regions. API Gateway `execute-api` has no listed FIPS endpoint; SQS lists HTTP and HTTPS. | https://docs.aws.amazon.com/general/latest/gr/apigateway.html, https://docs.aws.amazon.com/general/latest/gr/lambda-service.html, and https://docs.aws.amazon.com/general/latest/gr/sqs-service.html |

## Open verification items

- Interface VPC endpoint service names (`ecr.api`, `ecr.dkr`, `ssm`, `ssmmessages`, `ec2messages`, `secretsmanager`, `kms`, `logs`) need a check in the target account:
  `aws ec2 describe-vpc-endpoint-services --region us-gov-west-1`.
- The S3 gateway endpoint is needed for private Fargate image pulls.
- Aurora engine minor versions, Fargate platform versions, and instance types need a target-account check.
- AgentCore PrivateLink endpoint service name and inbound Cognito JWT authorizer support need a target-account check.
- ALB generic OIDC with the Cognito FIPS issuer and the ALB route to token/user-info endpoints need a sandbox test.
- Bedrock model compliance scope needs a per-model review.

Content was rephrased from the cited AWS documentation for compliance with licensing restrictions.
