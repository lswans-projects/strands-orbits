# Receiver networking: VPC endpoints by default

- The managed demod stack creates VPC endpoints for SSM (`ssm`, `ssmmessages`, `ec2messages`) and S3, so the receiver registers with SSM without an internet gateway path. `CreateVpcEndpoints=No` falls back to an Elastic IP.
- The receiver only keeps its default route on eth0. A boot script runs on every boot.
- The S3 recording uses its own digital IF antenna config, because Ground Station allows one edge per source config.
- `managed-demod deploy` uses the shell's `AWS_PROFILE` for the deploy and no longer saves the mission profile as `id|arn`.
- `managed-demod verify` waits for a stop in progress.
