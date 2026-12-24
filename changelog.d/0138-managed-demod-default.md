# EC2 managed demodulation is a default deployment

- `strands-orbits setup` now deploys the EC2 managed demod receiver by default. Use
  `--no-deploy-managed-demod` to skip it, or `strands-orbits managed-demod deploy` to run it on its own.
- The managed demod template is generic: VPC, subnet, bucket, and instance type are parameters. It creates the
  receiver, mission profile, dataflow endpoint, and start/stop automation.
- Agent replies are now action-only by default: tool call, confirmation, permission question, or next action.
