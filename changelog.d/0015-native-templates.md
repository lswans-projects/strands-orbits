# Native CloudFormation template validation

- Added an Aurora PostgreSQL Serverless v2 template with private networking, KMS encryption, managed secrets, TLS enforcement, and a 24-hour auto-pause.
- Added a Ground Station downlink-only mission template with a private dataflow endpoint and no uplink path.
- Added local cfn-lint and structural tests for both templates. No AWS deployment is performed.
